# -*- coding: utf-8 -*-
"""只重置「初始化 + 运行数据」，绝不碰任何源码 / 规则 / 示例文件。

做的事：
  1. 停掉仍在运行的、属于这个副本的 python 进程（脑 / 界面 / 模拟聊天等）；
  2. 把将被碰到的数据先打一个备份 zip 放到副本旁边（可反悔）；
  3. 删掉测试或运行产生的实例数据（配置、设定、人格、记忆、聊天记录、日志、NapCat 运行文件…）；
  4. 把 world.json / time_anchors.json / providers 恢复成未初始化基准（优先从干净快照取，没有则用内置默认）。

不动：setup*.py、setup.html、api_brain 里的代码与 rules、companion-ui 里的界面代码、
      人格示例、_example.json、*_example.json、providers/_template.json、.venv 等。

用法：双击 重置数据.bat，或 .venv\\Scripts\\python.exe 重置数据.py [--yes]
"""
import json
import os
import shutil
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
API = ROOT / "api_brain"
CUI = ROOT / "companion-ui"
YES = "--yes" in sys.argv

KNOWN_PROVIDERS = {
    "ark", "custom", "dashscope", "deepseek", "kimi", "lmstudio", "ollama",
    "openai", "openrouter", "siliconflow", "zhipu",
}
LOCAL_DUMMY_KEYS = {"lmstudio": "lm-studio", "ollama": "ollama"}

WORLD_DEFAULT = {
    "mode": "two",
    "worlds": {"near": "这边", "far": "那边", "gate": "门"},
    "carriers": {
        "online": {"label": "线上", "rule": "世界与载体.md#世界申明（通用）,线上线",
                   "visible": False, "time_jump": False, "media": True},
        "sim_face": {"label": "这边 · 在场", "rule": "世界与载体.md#世界申明（通用）,面对面",
                     "visible": True, "time_jump": True, "media": False},
        "sim_phone": {"label": "这边 · 异地", "rule": "世界与载体.md#世界申明（通用）,手机",
                      "visible": False, "time_jump": True, "media": True},
    },
    "overrides": {"sim_face": "变体 A", "sim_phone": "变体 B", "online_leave": "变体 C"},
}
TIME_ANCHORS_DEFAULT = {
    "说明": ("时间线锚点（不变量，由初始化引导填写）。代码据此算值，每轮替换注入文本里的 "
           "{{年龄}}/{{年级}}/{{在一起}}/{{他的年级}}。改完不必重启 brain（按 mtime 重读）。"
           "null = 未填，对应变量不注入。"),
    "我": {"birth": None, "enroll_year": None},
    "他": {"birth": None, "enroll_year": None},
    "在一起": None,
}


def log(msg=""):
    print(msg, flush=True)


# ---------------- 1. 停掉属于本副本的运行进程 ----------------
def stop_related():
    ps = r'''
$root = '%s'
$selfPid = %d
$parentPid = %d
$hit = @()
Get-CimInstance Win32_Process | Where-Object {
  $_.ProcessId -ne $selfPid -and $_.ProcessId -ne $parentPid -and
  $_.Name -match '^(python|pythonw)' -and $_.CommandLine -and
  ($_.CommandLine.Contains($root)) -and ($_.CommandLine -notmatch '重置数据')
} | ForEach-Object {
  $hit += ($_.ProcessId.ToString() + ' ' + $_.Name)
  try { Stop-Process -Id $_.ProcessId -Force -ErrorAction Stop } catch {}
}
$hit -join '; '
''' % (str(ROOT).replace("'", "''"), os.getpid(), os.getppid())
    try:
        r = subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                           capture_output=True, text=True, timeout=25)
        hit = (r.stdout or "").strip()
        if hit:
            log(f"已停止运行中的副本进程：{hit}")
            time.sleep(0.6)
        else:
            log("没有发现运行中的副本进程。")
    except Exception as e:
        log(f"（跳过停进程检查：{e}）")


# ---------------- 2. 收集要重置的数据范围 ----------------
def runtime_targets():
    """返回 (要删除/重建的目录列表, 要删除的文件列表, 要清空的目录列表)。全部是数据，不含代码。"""
    dirs_to_rm = [
        API / "memories",
        ROOT / "NapCat",
    ]
    files_to_rm = [
        API / "brain_config.json",
        API / "instance_lexicon.json",
        API / ".brain_status.json",
        CUI / ".sim_session.json",
        CUI / ".sim_window.json",
        CUI / "sim_web.log",
    ]
    files_to_rm += list(API.glob("brain.log*"))
    dirs_to_clear = [CUI / "人格", CUI / "记忆", CUI / "他", CUI / "聊天记录"]
    return dirs_to_rm, files_to_rm, dirs_to_clear


def extra_files():
    out = []
    pdir = API / "personas"
    if pdir.is_dir():
        out += [p for p in pdir.iterdir() if p.name != "_example.json"]
    vdir = API / "providers"
    if vdir.is_dir():
        out += [p for p in vdir.iterdir()
                if p.name != "_template.json" and p.name not in {f"{k}.json" for k in KNOWN_PROVIDERS}]
    adir = CUI / "ui" / "avatar"
    if adir.is_dir():
        out += [p for p in adir.iterdir() if p.is_file() and not p.name.startswith("default_avatar")]
    return out


def snapshot_backup():
    stamp = time.strftime("%Y%m%d_%H%M%S")
    zpath = ROOT.parent / f"Everstay_重置前数据备份_{stamp}.zip"
    dirs_to_rm, files_to_rm, dirs_to_clear = runtime_targets()
    added = 0
    with zipfile.ZipFile(zpath, "w", zipfile.ZIP_DEFLATED) as z:
        def add_file(fp):
            nonlocal added
            if fp.exists() and fp.is_file():
                z.write(fp, fp.relative_to(ROOT).as_posix())
                added += 1
        def add_dir(dp):
            if dp.is_dir():
                for f in dp.rglob("*"):
                    if f.is_file():
                        add_file(f)
        for d in dirs_to_rm:
            add_dir(d)
        for f in files_to_rm:
            add_file(f)
        for d in dirs_to_clear:
            add_dir(d)
        for p in extra_files():
            if p.is_dir():
                add_dir(p)
            else:
                add_file(p)
    if added == 0:
        try:
            zpath.unlink()
        except Exception:
            pass
        return None, 0
    return zpath, added


# ---------------- 3. 删除实例数据 ----------------
def remove_runtime():
    dirs_to_rm, files_to_rm, dirs_to_clear = runtime_targets()
    removed = []
    for d in dirs_to_rm:
        if d.exists():
            shutil.rmtree(d, ignore_errors=False)
            removed.append(d.relative_to(ROOT).as_posix() + "/")
    for f in files_to_rm:
        if f.exists() and f.is_file():
            f.unlink()
            removed.append(f.relative_to(ROOT).as_posix())
    for d in dirs_to_clear:
        if d.is_dir():
            for p in list(d.iterdir()):
                if p.is_dir():
                    shutil.rmtree(p)
                else:
                    p.unlink()
                removed.append(p.relative_to(ROOT).as_posix())
    for p in extra_files():
        if p.is_dir():
            shutil.rmtree(p)
        elif p.exists():
            p.unlink()
        removed.append(p.relative_to(ROOT).as_posix())
    for d in dirs_to_clear:
        d.mkdir(parents=True, exist_ok=True)
    return removed


# ---------------- 4. 恢复未初始化基准 ----------------
def find_clean_snapshot():
    zips = sorted(list(ROOT.parent.glob("Everstay_初始化前快照_*.zip")) + list(ROOT.parent.glob("AI伴侣-开源版_初始化前快照_*.zip")))
    return zips[-1] if zips else None


def restore_baseline():
    z = find_clean_snapshot()
    restored = []
    if z:
        try:
            with zipfile.ZipFile(z) as zf:
                names = zf.namelist()
                for n in names:
                    if n == "api_brain/world.json" or n == "api_brain/time_anchors.json" \
                            or (n.startswith("api_brain/providers/") and n.endswith(".json")
                                and "/" not in n[len("api_brain/providers/"):]):
                        (ROOT / n).write_bytes(zf.read(n))
                        restored.append(n)
            if restored:
                log(f"基准文件已从干净快照恢复：{z.name}")
        except Exception as e:
            log(f"（从快照恢复基准失败，改用内置默认：{e}）")
            restored = []
    if not restored:
        (API / "world.json").write_text(json.dumps(WORLD_DEFAULT, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        (API / "time_anchors.json").write_text(json.dumps(TIME_ANCHORS_DEFAULT, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
        pdir = API / "providers"
        if pdir.is_dir():
            for p in pdir.glob("*.json"):
                if p.name == "_template.json":
                    continue
                try:
                    j = json.loads(p.read_text(encoding="utf-8"))
                except Exception:
                    continue
                name = j.get("name") or p.stem
                if name == "custom":
                    j["base_url"], j["api_key"], j["model"] = "", "", ""
                elif name in LOCAL_DUMMY_KEYS:
                    j["api_key"] = LOCAL_DUMMY_KEYS[name]
                else:
                    j["api_key"] = ""
                p.write_text(json.dumps(j, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        log("基准文件已按内置默认恢复。")
    # 2026-12-27：旧快照里的 world.json 没有 mode 字段 —— 补成 "two"（默认两界），与当前 schema 对齐
    try:
        wp = API / "world.json"
        wj = json.loads(wp.read_text(encoding="utf-8"))
        if isinstance(wj, dict) and "mode" not in wj:
            wj = dict({"mode": "two"}, **wj)
            wp.write_text(json.dumps(wj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    except Exception:
        pass
    # 确保空目录在（和干净快照一致）
    for d in (CUI / "人格", CUI / "记忆", CUI / "他", CUI / "聊天记录"):
        d.mkdir(parents=True, exist_ok=True)


def main():
    if not (ROOT / "setup.py").exists() or not API.is_dir():
        log("这个脚本要放在 Everstay 项目根目录里运行。")
        sys.exit(1)
    log("=" * 56)
    log("重置初始化 / 运行数据（只动数据，绝不动任何代码文件）")
    log(f"项目目录：{ROOT}")
    log("=" * 56)
    log("将删除：brain_config.json、instance_lexicon.json、真实角色 persona 与 人格/（设定.md / 生活锚点.md / 生活素材.md / 头像）、")
    log("        记忆/、他/、聊天记录/、api_brain/memories/、日志、NapCat 运行文件、自定义 provider；")
    log("将恢复：world.json（这边/那边/门）、time_anchors.json（全空）、providers 无 Key 基准。")
    log("不动：所有 .py / .pyw / .html / 规则 / 示例文件 / .venv（你改过的源码全部保留）。")
    log("")
    if not YES:
        try:
            ans = input("确认重置？输入 y 回车继续，其他任意键取消：").strip().lower()
        except (EOFError, KeyboardInterrupt):
            ans = ""
        if ans not in ("y", "yes"):
            log("已取消，什么都没动。")
            return
    stop_related()
    log("")
    try:
        zpath, n = snapshot_backup()
        if zpath:
            log(f"已备份 {n} 个数据文件 → {zpath.name}（放在副本旁边，可反悔）")
        else:
            log("没有需要备份的旧数据（当前看起来已是干净状态）。")
        removed = remove_runtime()
        restore_baseline()
    except PermissionError as e:
        log(f"\n[失败] 有文件被占用：{e}\n请先手动关掉副本窗口（或双击 停止.bat）再运行本脚本。已做的改动可对照上面的备份 zip。")
        sys.exit(2)
    if removed:
        log(f"已删除 {len(removed)} 项运行时数据：")
        for x in removed[:40]:
            log("  - " + x)
        if len(removed) > 40:
            log(f"  … 等共 {len(removed)} 项")
    else:
        log("没有发现测试 / 运行残留数据。")
    # 校验
    ok = (not (API / "brain_config.json").exists()
          and not (API / "instance_lexicon.json").exists()
          and sorted(p.name for p in (API / "personas").iterdir()) == ["_example.json"]
          and not any((CUI / "人格").iterdir())
          and not any((CUI / "记忆").iterdir())
          and not any((CUI / "他").iterdir()))
    log("")
    log("✔ 已回到未初始化状态。" if ok else "⚠ 重置完成，但有残留项，请检查上面输出。")
    log("现在双击 初始化.bat / 启动.bat 就会重新走初始化引导。代码一行没动。")


if __name__ == "__main__":
    main()