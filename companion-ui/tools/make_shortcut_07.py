# -*- coding: utf-8 -*-
"""建/更新桌面快捷方式：07“断点”图标 + 与窗口同 AUMID。

指向 companion-ui\\autostart.py（开机自启同一个入口：brain 没起顺手拉起，再开窗口，无黑框）。

为什么两件事都要做：
  - IconLocation = assets\\app.ico —— 桌面/固定到任务栏后按的文件图标归它
  - 快捷方式上的 AppUserModel.ID 必须 = AICompanion.SimChat，与 sim_chat_web.pyw 里
    SetCurrentProcessExplicitAppUserModelID() 的字面量**一模一样**。两处不一致，
    运行中的窗口就不跟固定按钮合并，任务栏裂成两个（一个是 07，一个是 pythonw 的蓝蛇）。

跑法（在仓库根）：
    python311\\python.exe companion-ui\\tools\\make_shortcut_07.py [--dry]
幂等：已存在就地更新，不会攒出「角色 (2)」。--dry 只打印将写入的值。
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

MID = Path(__file__).resolve().parent.parent
ROOT = MID.parent
PYW = ROOT / "python311" / "pythonw.exe"
ENTRY = MID / "autostart.py"
ICO = MID / "assets" / "app.ico"

NAME = "示例角色"
AUMID = os.environ.get("AC_APP_USER_MODEL_ID") or "AICompanion.SimChat"  # ⚠️ 与 sim_chat_web.pyw 里那句保持一致（可用 AC_APP_USER_MODEL_ID 覆盖）
DESC = "一键起 brain + 对话窗"

# 第一步：常规 .lnk 字段（WScript.Shell 能写的）
PS_LNK = r'''
$ErrorActionPreference = 'Stop'
$lnk = %LNK%
$s = (New-Object -ComObject WScript.Shell).CreateShortcut($lnk)
$s.TargetPath         = %TARGET%
$s.Arguments          = %ARGS%
$s.WorkingDirectory   = %WORKDIR%
$s.IconLocation       = %ICON%
$s.Description        = %DESC%
$s.Save()
Write-Output ("SAVED=" + (Test-Path $lnk))
'''

# 第二步：WScript.Shell 写不了的 AppUserModel.ID，走 Shell 属性存储
PS_AUMID = r'''
$ErrorActionPreference = 'Stop'
Add-Type -TypeDefinition @'
using System;
using System.Runtime.InteropServices;
public static class LnkAumid {
  [StructLayout(LayoutKind.Sequential)]
  struct PKEY { public uint pid; public Guid fmtid; }
  [StructLayout(LayoutKind.Sequential)]
  struct PV { public ushort vt; public ushort r1; public ushort r2; public ushort r3; public IntPtr p; }
  [ComImport, Guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf91"),
   InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
  interface IPropertyStore {
    int GetCount(out uint c);
    int GetAt(uint i, out PKEY k);
    int GetValue(ref PKEY k, out PV v);
    int SetValue(ref PKEY k, ref PV v);
    int Commit();
    int GetCapabilities(out uint c);
  }
  [DllImport("shell32.dll", CharSet=CharSet.Unicode, PreserveSig=false)]
  static extern void SHGetPropertyStoreFromParsingName(string p, IntPtr pb, int f, ref Guid iid, out IPropertyStore s);
  public static int Set(string path, string aumid) {
    Guid iid = new Guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf91");
    IPropertyStore st;
    try { SHGetPropertyStoreFromParsingName(path, IntPtr.Zero, 0, ref iid, out st); }
    catch (Exception) { return -1; }
    PKEY k = new PKEY();
    k.fmtid = new Guid("9F4C2855-9F74-4B0D-A0D0-E07D68D57E8A");
    k.pid   = 5;                       // PKEY_AppUserModel_ID
    PV v = new PV(); v.vt = 31;        // VT_LPWSTR
    v.p = Marshal.StringToCoTaskMemUni(aumid);
    int hr = st.SetValue(ref k, ref v);
    if (hr != 0) return hr;
    return st.Commit();
  }
  public static string Get(string path) {
    Guid iid = new Guid("886d8eeb-8cf2-4446-8d02-cdba1dbdcf91");
    IPropertyStore st;
    try { SHGetPropertyStoreFromParsingName(path, IntPtr.Zero, 0, ref iid, out st); }
    catch (Exception) { return "(ERR)"; }
    PKEY k = new PKEY();
    k.fmtid = new Guid("9F4C2855-9F74-4B0D-A0D0-E07D68D57E8A");
    k.pid   = 5;
    PV v;
    if (st.GetValue(ref k, out v) != 0) return "(NONE)";
    return v.vt == 31 ? Marshal.PtrToStringUni(v.p) : ("vt=" + v.vt);
  }
}
'@
$lnk = %LNK%
$hr = [LnkAumid]::Set($lnk, %AUMID%)
Write-Output ("AUMID_HR=" + $hr)
Write-Output ("AUMID_NOW=" + [LnkAumid]::Get($lnk))
'''


def ps_quote(s: str) -> str:
    # PowerShell 单引号串里，单引号要写成两个
    return "'" + s.replace("'", "''") + "'"


def desktop_dir() -> str:
    """桌面真实路径 —— 从注册表取（OneDrive 重定向的机器上 %USERPROFILE%\\Desktop 是假的）。
    路径在 Python 侧算，不从 PowerShell 的 stdout 读：中文经管道会被控制台码页搞坏。"""
    import os
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER,
                            r"Software\Microsoft\Windows\CurrentVersion\Explorer\User Shell Folders") as k:
            raw = winreg.QueryValueEx(k, "Desktop")[0]
        return os.path.expandvars(raw)
    except Exception:
        return os.path.join(os.path.expanduser("~"), "Desktop")


def run_ps(script: str, subs: dict) -> tuple:
    for k, v in subs.items():
        script = script.replace(k, v)
    p = subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                       capture_output=True, text=True, encoding="utf-8", errors="replace")
    return p.returncode, (p.stdout or "").strip(), (p.stderr or "").strip()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry", action="store_true", help="只打印将写入的值")
    a = ap.parse_args()

    print("== 建「%s」桌面快捷方式 ==" % NAME)
    for label, p in (("pythonw", PYW), ("入口", ENTRY), ("图标", ICO)):
        print("  %-6s %s  [%s]" % (label, p, "在" if p.exists() else "缺失"))
    if not ICO.exists():
        print("\n!! 图标文件不在 —— 先跑 tools\\make_icon_07.py，否则快捷方式上是个空白图标")
        return 1

    lnk = str(Path(desktop_dir()) / (NAME + ".lnk"))
    subs = {
        "%LNK%": ps_quote(lnk),
        "%TARGET%": ps_quote(str(PYW)),
        "%ARGS%": ps_quote('"%s"' % ENTRY),
        "%WORKDIR%": ps_quote(str(MID)),
        "%ICON%": ps_quote("%s,0" % ICO),
        "%DESC%": ps_quote(DESC),
        "%AUMID%": ps_quote(AUMID),
    }
    if a.dry:
        print("\n[--dry] 将写入：")
        print("  target   %s" % PYW)
        print("  args     \"%s\"" % ENTRY)
        print("  workdir  %s" % MID)
        print("  icon     %s,0" % ICO)
        print("  aumid    %s" % AUMID)
        print("  lnk      %s" % lnk)
        return 0

    rc, out, err = run_ps(PS_LNK, subs)
    print("\n[1/2] .lnk 字段：rc=%d %s" % (rc, out or err))
    if rc != 0 or "SAVED=True" not in out:
        print("!! 快捷方式没建成，停在这一步")
        return 1

    rc, out, err = run_ps(PS_AUMID, subs)
    print("[2/2] AppUserModel.ID：rc=%d %s" % (rc, out or err))
    if rc != 0 or "AUMID_HR=0" not in out:
        print("!! AUMID 没写进去 —— 桌面图标是对的，但运行时任务栏可能裂成两个按钮"
              "（一个是 07，一个是 pythonw 的蓝蛇）。把上面这行报错贴回来。")
        return 2

    print("\n结论：快捷方式已就位。判读三看 ——")
    print("  ① 桌面「%s」：深蓝底 + 亮蓝一颤，不是白纸/蓝蛇" % NAME)
    print("  ② 双击后窗口起来，任务栏**只有一个**角色按钮，图标一致")
    print("  ③ 右键这个按钮 → 固定到任务栏，固定后重启再点，仍不裂成两个")
    return 0


if __name__ == "__main__":
    sys.stdout.reconfigure(encoding="utf-8") if hasattr(sys.stdout, "reconfigure") else None
    raise SystemExit(main())
