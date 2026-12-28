# -*- coding: utf-8 -*-
"""在 Windows 桌面创建 Everstay 快捷方式（无 cmd 窗口）。

快捷方式指向 .venv\\Scripts\\pythonw.exe + Everstay.pyw（工作目录为项目根、图标 companion-ui\\assets\\app.ico），
以后双击桌面「Everstay」即可：首次打开先走图形化初始化，初始化完成后自动进入聊天；之后直接打开聊天窗。

用法（任选其一）：
  - 双击本文件（若系统已关联 .pyw）；
  - 或在项目根目录执行： .venv\\Scripts\\pythonw.exe 创建桌面快捷方式.pyw
"""
from __future__ import annotations

import base64
import ctypes
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CREATE_NO_WINDOW = 0x08000000


def _msgbox(text, title="Everstay", flags=0x40):
    try:
        if sys.platform == "win32":
            ctypes.windll.user32.MessageBoxW(0, str(text), str(title), flags)
    except Exception:
        pass


def _ps_quote(s):
    return str(s).replace("'", "''")


def create_desktop_shortcut():
    if sys.platform != "win32":
        raise RuntimeError("仅支持 Windows")
    py = ROOT / ".venv" / "Scripts" / "python.exe"
    pyw = ROOT / ".venv" / "Scripts" / "pythonw.exe"
    launcher = ROOT / "Everstay.pyw"
    ico = ROOT / "companion-ui" / "assets" / "app.ico"
    if not pyw.exists() or not py.exists():
        raise RuntimeError(
            "未找到虚拟环境 .venv。\n请先在项目根目录执行：\n"
            "python -m venv .venv\n"
            ".venv\\Scripts\\python.exe -m pip install -r requirements.txt")
    if not launcher.exists():
        raise RuntimeError("未找到 Everstay.pyw")
    if not ico.exists():
        ico = ""
    script = """
$ws = New-Object -ComObject WScript.Shell
$desktop = [Environment]::GetFolderPath('Desktop')
$path = Join-Path $desktop 'Everstay.lnk'
$lnk = $ws.CreateShortcut($path)
$lnk.TargetPath = '%s'
$lnk.Arguments = '"%s"'
$lnk.WorkingDirectory = '%s'
$lnk.Description = 'Everstay'
%s
$lnk.Save()
""" % (
        _ps_quote(pyw),
        _ps_quote(launcher),
        _ps_quote(ROOT),
        ("$lnk.IconLocation = '%s,0'" % _ps_quote(ico)) if ico else "",
    )
    enc = base64.b64encode(script.encode("utf-16-le")).decode("ascii")
    r = subprocess.run(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass",
         "-WindowStyle", "Hidden", "-EncodedCommand", enc],
        capture_output=True, stdin=subprocess.DEVNULL, creationflags=CREATE_NO_WINDOW, timeout=40)
    if r.returncode != 0:
        err = (r.stderr or b"").decode("utf-8", "replace").strip()
        raise RuntimeError("创建快捷方式失败（PowerShell rc=%s）：%s" % (r.returncode, err[:300]))
    return True


def main():
    try:
        create_desktop_shortcut()
    except Exception as e:
        _msgbox(str(e), "Everstay · 创建快捷方式失败", 0x10)
        return 1
    _msgbox("已在桌面创建「Everstay」快捷方式。\n\n以后双击它即可启动：首次会先打开初始化向导，完成后自动进入聊天。",
            "Everstay", 0x40)
    return 0


if __name__ == "__main__":
    sys.exit(main())