# QQ分身守护进程 - 自动拉起崩溃的依赖
# 用法: powershell -NoProfile -ExecutionPolicy Bypass -File watchdog.ps1（在本目录下运行，随项目整体搬迁无需改）
# 每30秒检查一次，**只拉 .qq_lane_state.json 里 active 的那一条线**
# v5 (2026-10-17) QQ链路双入口 S4/S5：改「按 state 单线看护」——
#   · state=napcat → 只守 NapCat + qq_bridge_napcat.py（大号）
#   · state=bot    → 只守 qqbot\qq_bridge_v2.py（小号/官方通道），⛔ 不碰 NapCat / QQ.exe
#   · state 为空或文件不存在 → **一条都不拉**（⛔ 不许猜默认值拉起某一条）
#   原因：老逻辑会把整链拉起 ⇒ 你停了大号，30 秒后它自己又给拉回来，双入口互斥等于失效。
# v4 (2026-09-26): 收窄职责 —— 不再守护 api_brain 与 手机端服务（8778）。
#   原因：brain 由管理端/窗口管，手机端由面板开关管；watchdog 抢拉会让"关掉"的开关30秒后失效。
# v2 (2026-09-06): bridge/brain 改按进程命令行判断(端口判断会被 NapCat LISTENING 假阳性); 新增 brain 守护
# v3 (2026-09-17): 新增 web_chat_server.py(手机端 8778) 守护

# 根目录从脚本自身位置推：向上找标记文件 api_brain\brain.py（⛔ 别数层级，目录深度会变）
$Root = $PSScriptRoot
while ($Root -and -not (Test-Path (Join-Path $Root 'api_brain\brain.py'))) {
    $Parent = Split-Path -Parent $Root
    if (-not $Parent -or $Parent -eq $Root) { break }
    $Root = $Parent
}
$NapCatDir = "$Root\NapCat"
$BrainDir  = "$Root\api_brain"
$CompanionDir = "$Root\companion-ui"
# 开源解耦 W4：实例 QQ 号不再入库。优先读 brain_config.json 的 qq.napcat_account；读不到用占位值。
$QQAccount = "10000"
try {
  $Cfg = Get-Content -Raw "$Root\api_brain\brain_config.json" | ConvertFrom-Json
  if ($Cfg.qq.napcat_account) { $QQAccount = [string]$Cfg.qq.napcat_account }
} catch {}
$PythonW   = "$Root\python311\pythonw.exe"
if (-not (Test-Path $PythonW)) { $PythonW = "$Root\.venv\Scripts\pythonw.exe" }

# ---- 双入口（2026-10-17 S4/S5）----
$LaneFile     = "$NapCatDir\.qq_lane_state.json"                    # 启停器写的机器状态；人只读不写
$NapcatBridge = "$NapCatDir\qq_bridge_napcat.py"                    # 大号：NapCat / OneBot WS
$BotBridge    = "$CompanionDir\runtime\qqbot\qq_bridge_v2.py"   # 小号：官方 QQ Bot API v2

# 按命令行匹配 pythonw 进程(区分 bridge / brain，不会误伤 admin_tool 等)
function Test-PyProc([string]$match) {
    try {
        $procs = Get-CimInstance Win32_Process -Filter "name='pythonw.exe'" -ErrorAction Stop
        return [bool]($procs | Where-Object { $_.CommandLine -like "*$match*" })
    } catch {
        return $false
    }
}

# NapCat 是否已登录 = 3002(OneBot WS) 是否在听。NapCat **登录成功后才**监听 3002。
# ⚠️ 未登录就把 bridge 拉起来会造出「灯绿但链路是死的」：面板显示已连接、窗口为此让位
#    (不接管主动消息) ⇒ 她的话静默丢。实测出现过 bridge 活着却 1h47m 连不上 3002。
#    2026-10-10：只认「3002 在听」才拉 bridge；没登录就跳过本 tick（不影响 NapCat/QQ 的拉起）。
function Test-NapLogged {
    $c = $null
    try {
        $c = New-Object Net.Sockets.TcpClient
        $t = $c.ConnectAsync("127.0.0.1", 3002)
        if ($t.Wait(800) -and $c.Connected) { return $true }
        return $false
    } catch {
        return $false
    } finally {
        if ($c) { $c.Close() }
    }
}

# 读互斥状态：只认 'napcat' / 'bot'；文件缺失、坏 JSON、active=null 一律当「没有 active」⇒ 一条都不拉
function Get-LaneState {
    try {
        if (-not (Test-Path $LaneFile)) { return $null }
        $o = Get-Content -Raw -Path $LaneFile -Encoding UTF8 | ConvertFrom-Json
        if ($null -eq $o) { return $null }
        # 归一化：PowerShell 的 -eq 不看大小写（'Napcat' 也认），统一转小写再返回，
        # 让下游 $lane -eq 'napcat' / 'bot' 的判据拿到的是规范值。
        $a = ([string]$o.active).Trim().ToLowerInvariant()
        if ($a -eq 'napcat' -or $a -eq 'bot') { return $a }
        return $null
    } catch {
        return $null
    }
}

# watchdog 是隐藏窗口跑的（watchdog_hidden.vbs），stdout 全丢 ⇒ 必须落盘，否则排障无据
$LogFile = "$PSScriptRoot\watchdog.log"
function Log([string]$msg) {
    $line = "[$(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')] $msg"
    Write-Host $line
    try { Add-Content -Path $LogFile -Value $line -Encoding UTF8 } catch {}
}

$napWaitNoted = $false   # 「未登录所以不拉 bridge」只提示一次，防 30s 刷屏
$qqOffNoted   = $false   # 「QQ 客户端不在」只提示一次（⛔ 不自动拉起），防 30s 刷屏
$stateNoted   = $false   # 「state 为空，不拉任何线」只提示一次
$botNoted     = $false   # 「小号桥缺失」只提示一次

Log "[Watchdog] QQ分身守护启动 v5(按 state 单线看护) $(Get-Date -Format 'yyyy-MM-dd HH:mm:ss')"

while ($true) {
    try {
        $lane = Get-LaneState

        # 0. state 闸门：⛔ 没有 active 就一条都不拉，绝不猜默认值
        if ($null -eq $lane) {
            if (-not $stateNoted) {
                $stateNoted = $true
                Log "state 无 active（$LaneFile）⇒ 不拉任何线。起链路请用 start_napcat_chain.py / start_bot_chain.py。"
            }
            Start-Sleep -Seconds 30
            continue
        }
        $stateNoted = $false

        if ($lane -eq 'napcat') {
            # 1. 检查 NapCat
            if (-not (Get-Process NapCatWinBootMain -ErrorAction SilentlyContinue)) {
                Log "NapCat 未运行，拉起..."
                Start-Process cmd -ArgumentList "/c","launcher-user.bat $QQAccount" -WorkingDirectory $NapCatDir
                Start-Sleep -Seconds 15
            }

            # 2. 检查大号 Bridge(按命令行, 端口判断会被 NapCat 自身 LISTENING 假阳性)
            #    ⚠️ 只在 NapCat 已登录(3002 在听)时才拉 —— 见 Test-NapLogged 注释。
            #    逃生门：真要强拉就用 start_napcat_chain.py（不受此限）或面板「启动 QQ 链路」。
            if (-not (Test-PyProc "qq_bridge_napcat.py")) {
                if (Test-NapLogged) {
                    $napWaitNoted = $false
                    Log "大号 Bridge 未运行，拉起..."
                    Start-Process $PythonW -ArgumentList $NapcatBridge -WorkingDirectory $NapCatDir
                    Start-Sleep -Seconds 5
                } elseif (-not $napWaitNoted) {
                    $napWaitNoted = $true
                    Log "大号 Bridge 不拉：NapCat 未登录(3002 未监听)，等扫码；此刻窗口接管主动消息投递。"
                }
            } else {
                $napWaitNoted = $false
            }

            # 5. QQ 客户端：⛔ 不自动拉起（2026-10-16 移除原「QQ.exe -q 自动重登」）
            #    原因：自动重登 = 用**已被风控标记的形态**反复建立会话 ⇒ 把「踢下线」推向
            #    「限制登录 / 冻结」。且该动作冗余 —— 客户端本来就被上面「拉 NapCat」那条路
            #    连带带起（launcher-user.bat → NapCatWinBootMain 启动并注入 QQ.exe，路径从注册表读）。
            #    只保留「发现」：不在就提示一次、不动手（窄缝场景：QQ.exe 死而 NapCatWinBootMain 还活）。
            if (-not (Get-Process QQ -ErrorAction SilentlyContinue)) {
                if (-not $qqOffNoted) {
                    $qqOffNoted = $true
                    Log "QQ 客户端不在（不自动拉起：自动重登会撞风控）。需要时请手动开一次，或走面板「启动 QQ 链路」。"
                }
            } else {
                $qqOffNoted = $false
            }
        }
        elseif ($lane -eq 'bot') {
            # 小号线：只守官方桥。⛔ 不碰 NapCat / QQ.exe（它们属另一条线，起来就抢 3002）
            if (-not (Test-PyProc "qq_bridge_v2.py")) {
                if (Test-Path $BotBridge) {
                    Log "小号 Bridge 未运行，拉起..."
                    Start-Process $PythonW -ArgumentList $BotBridge -WorkingDirectory (Split-Path -Parent $BotBridge)
                    Start-Sleep -Seconds 5
                } elseif (-not $botNoted) {
                    $botNoted = $true
                    Log "小号 Bridge 缺失：找不到 $BotBridge"
                }
            } else {
                $botNoted = $false
            }
        }

        # 3/4. (v4 移除) api_brain 守护 / 手机端服务 守护 —— 交给管理端/面板开关，见文件头说明
    } catch {
        Log "异常: $_"
    }

    Start-Sleep -Seconds 30
}
