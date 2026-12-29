# -*- coding: utf-8 -*-
"""构建 Everstay 一键安装包（Windows）。

用法（在开源版根目录）：
    .venv\\Scripts\\python.exe installer\\build_installer.py
    .venv\\Scripts\\python.exe installer\\build_installer.py --clean

产物：
    dist\\Everstay-Setup-<VERSION>-win64.exe

设计：
    - Git 仓库存源码；安装包是构建产物，不进仓库。
    - 安装包内含干净源码 + Python 运行时（runtime\\python）+ 离线 wheelhouse。
    - 安装器首次安装时在目标目录离线创建 .venv 并安装依赖，不覆盖已有用户数据。
    - 打包前自动排除个人数据、凭据、登录态、测试/备份/构建产物。
    - 使用 Windows 自带 .NET Framework csc.exe 编译安装器，无需额外安装 Inno Setup。
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DIST = ROOT / "dist"
BUILD = ROOT / "installer_build"
STAGE = BUILD / "app"
WHEELHOUSE = BUILD / "wheelhouse"

TOP_FILES = [
    "Everstay.pyw",
    "setup.py",
    "setup_gui.pyw",
    "setup.html",
    "VERSION",
    "requirements.txt",
    "requirements-qq.txt",
    "requirements-voice.txt",
    "pyproject.toml",
    "LICENSE",
    ".env.example",
    "启动.bat",
    "停止.bat",
    "初始化.bat",
    "reset_data.py",
    "重置数据.bat",
    "重置数据.py",
    "操作指南.md",
    "使用指南.md",
    "README.md",
    "项目地图.md",
    "创建桌面快捷方式.pyw",
]

PROVIDER_ALLOW = {
    "_template.json",
    "ark.json",
    "custom.json",
    "dashscope.json",
    "deepseek.json",
    "deepseek-flash.json",
    "gemini-3.8-flash-low.json",
    "kimi.json",
    "lmstudio.json",
    "ollama.json",
    "openai.json",
    "openrouter.json",
    "siliconflow.json",
    "zhipu.json",
}

API_EXCLUDE_FILES = {
    "brain_config.json",
    "world.json",
    "time_anchors.json",
    "instance_lexicon.json",
    "chain_events.json",
    "chain_events_archive.json",
    "voice_state.json",
    "important_dates.json",
    "proactive_state.json",
    "explore_refs.json",
    "explore_state.json",
    ".last_panel_backup.json",
    ".board_request.json",
    ".board_response.json",
    ".brain_status.json",
    "规则变更记录.md",
}

API_EXCLUDE_DIRS = {"_backups", "_snap", "tests", "models", "memories", "logs", "__pycache__", "backup", "备份"}

UI_EXCLUDE_DIRS = {
    "人格",
    "记忆",
    "聊天记录",
    "他",
    "桌面预览",
    "语音缓存",
    "语音demo",
    "__pycache__",
    ".workbuddy",
    "audio_clips",
    "spk_cache",
}

UI_EXCLUDE_FILES = {
    "launcher.log",
    "sim_web.log",
    ".sim_session.json",
    ".sim_window.json",
    ".mobile_auth.json",
    ".audio_secret",
    ".ui_state.json",
    ".sim_presence.json",
    ".offline_pending.json",
    ".reply_request.json",
    ".reply_response.json",
    ".pending.json",
    ".send_request.json",
    "ui_recent_faces.json",
    "tts_config.json",
    ".env",
    "official_openid_map.json",
}

DEFAULT_AVATARS = {"default_avatar.png", "default_avatar_female.png", "default_avatar_male.png"}


def log(msg: str) -> None:
    print(f"[build] {msg}", flush=True)


def run(cmd, cwd=None, timeout=None):
    log("RUN: " + " ".join(str(x) for x in cmd))
    subprocess.run([str(x) for x in cmd], cwd=str(cwd or ROOT), check=True, timeout=timeout)


def copy_file(src: Path, dst: Path) -> None:
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src, dst)


def should_skip_common(name: str) -> bool:
    low = name.lower()
    if low in {"__pycache__", ".ds_store", "thumbs.db"}:
        return True
    if low.endswith((".pyc", ".pyo", ".log", ".pid", ".tmp", ".temp")):
        return True
    if ".bak" in low or low.endswith(".bak"):
        return True
    return False


def copy_api_brain() -> None:
    src_root = ROOT / "api_brain"
    dst_root = STAGE / "api_brain"
    for p in sorted(src_root.rglob("*")):
        rel = p.relative_to(src_root)
        parts = rel.parts
        if any(part in API_EXCLUDE_DIRS for part in parts[:-1]):
            continue
        if p.is_dir():
            continue
        name = p.name
        if should_skip_common(name):
            continue
        if name in API_EXCLUDE_FILES or name.startswith(".env"):
            continue
        if parts[0] == "personas" and name != "_example.json":
            continue
        if parts[0] == "providers" and name not in PROVIDER_ALLOW:
            continue
        if parts[0] == "static" and ".bak" in name.lower():
            continue
        copy_file(p, dst_root / rel)


def copy_companion_ui() -> None:
    src_root = ROOT / "companion-ui"
    dst_root = STAGE / "companion-ui"
    for p in sorted(src_root.rglob("*")):
        rel = p.relative_to(src_root)
        parts = rel.parts
        if any(part in UI_EXCLUDE_DIRS for part in parts[:-1]):
            continue
        if p.is_dir():
            continue
        name = p.name
        if should_skip_common(name):
            continue
        if name in UI_EXCLUDE_FILES:
            continue
        if name.startswith(".sim_"):
            continue
        if parts[0] == "ui" and len(parts) >= 3 and parts[1] == "avatar":
            if name not in DEFAULT_AVATARS:
                continue
        if len(parts) >= 3 and parts[1] == "plugins" and parts[2] == "background" and "assets" in parts[3:]:
            continue
        if parts[0] == "tools" and len(parts) >= 2 and parts[1] in {"tts-train", "migration"}:
            continue
        copy_file(p, dst_root / rel)


def copy_runtime_python(py: Path) -> None:
    base = subprocess.check_output(
        [str(py), "-c", "import sys; print(sys.base_prefix)"], text=True
    ).strip()
    src = Path(base)
    if not (src / "python.exe").is_file():
        raise RuntimeError(f"找不到基础 Python 运行时: {src}")
    log(f"copy base Python runtime: {src}")
    dst = STAGE / "runtime" / "python"

    def ignore(dirpath, names):
        out = []
        for n in names:
            if n in {"__pycache__", "test", "tests", "idlelib"}:
                out.append(n)
            elif n.endswith((".pyc", ".pyo")):
                out.append(n)
        return out

    shutil.copytree(src, dst, ignore=ignore)
    if not (dst / "python.exe").is_file():
        raise RuntimeError("Python 运行时复制失败")


def build_wheelhouse(py: Path, skip_download: bool = False) -> None:
    wheelhouse = WHEELHOUSE
    wheelhouse.mkdir(parents=True, exist_ok=True)
    reqs = [ROOT / "requirements.txt", ROOT / "requirements-qq.txt"]
    if not (skip_download and list(wheelhouse.glob("*.whl"))):
        cmd = [str(py), "-m", "pip", "download", "--disable-pip-version-check", "--dest", str(wheelhouse)]
        for r in reqs:
            cmd += ["-r", str(r)]
        run(cmd, cwd=ROOT)
        # 把只有 sdist 的纯 Python 包提前构建成 wheel，保证安装器离线安装不依赖构建后端。
        for archive in sorted(list(wheelhouse.glob("*.tar.gz")) + list(wheelhouse.glob("*.zip"))):
            log(f"build wheel from sdist: {archive.name}")
            run([str(py), "-m", "pip", "wheel", "--no-deps", "--disable-pip-version-check",
                 "-w", str(wheelhouse), str(archive)], cwd=ROOT)
            archive.unlink()
    else:
        log("skip wheel download, reuse cached wheelhouse")
    wh = [p for p in wheelhouse.glob("*.whl")]
    if not wh:
        raise RuntimeError("wheelhouse 为空")
    dst = STAGE / "wheelhouse"
    dst.mkdir(parents=True, exist_ok=True)
    for p in wh:
        shutil.copy2(p, dst / p.name)


def audit_stage() -> None:
    """隐私与完整性闸门：安装包不能带个人数据/凭据/登录态。"""
    errors = []
    for p in STAGE.rglob("*"):
        if not p.is_file():
            continue
        rel = p.relative_to(STAGE).as_posix()
        name = p.name
        if name == ".env":
            errors.append(f"发现 .env: {rel}")
        if rel.startswith("NapCat/") or rel.startswith(".venv/") or rel.startswith(".git/"):
            errors.append(f"发现禁止目录: {rel}")
        if rel.startswith("companion-ui/人格/") or rel.startswith("companion-ui/记忆/") \
                or rel.startswith("companion-ui/他/") or rel.startswith("companion-ui/聊天记录/") \
                or rel.startswith("companion-ui/桌面预览/"):
            errors.append(f"发现个人数据目录: {rel}")
        if name in {"brain_config.json", "world.json", "instance_lexicon.json", "proactive_state.json",
                    "chain_events.json", "chain_events_archive.json", "important_dates.json",
                    "time_anchors.json", "official_openid_map.json", "contacts.json"}:
            errors.append(f"发现私有配置/运行态: {rel}")
        if "夏蝉" in rel:
            errors.append(f"发现实例专属文件: {rel}")
    # provider 预设不能含真实 api_key
    for p in (STAGE / "api_brain" / "providers").glob("*.json"):
        try:
            d = json.loads(p.read_text(encoding="utf-8"))
        except Exception as e:
            errors.append(f"provider JSON 损坏 {p.name}: {e}")
            continue
        k = str(d.get("api_key") or "").strip()
        if k and k not in {"lm-studio", "ollama"}:
            errors.append(f"provider 含非占位 api_key: {p.name}")
    # 可执行与关键模板必须存在
    for rel in ("Everstay.pyw", "api_brain/brain.py", "api_brain/rules/主对话提示词.md",
                "companion-ui/sim_chat_web.pyw", "runtime/python/python.exe", "requirements-qq.txt"):
        if not (STAGE / rel).exists():
            errors.append(f"缺少关键文件: {rel}")
    if errors:
        for e in errors[:50]:
            log("AUDIT FAIL: " + e)
        raise RuntimeError(f"隐私/完整性审计失败，共 {len(errors)} 项")
    log("privacy audit OK")


def make_payload() -> Path:
    payload = BUILD / "payload.zip"
    if payload.exists():
        payload.unlink()
    files = sorted(p for p in STAGE.rglob("*") if p.is_file())
    log(f"zip payload: {len(files)} files ...")
    with zipfile.ZipFile(payload, "w", zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
        for p in files:
            zf.write(p, p.relative_to(STAGE).as_posix())
    log(f"payload size: {payload.stat().st_size / 1024 / 1024:.1f} MB")
    return payload


def find_csc() -> Path:
    candidates = [
        os.environ.get("CSC"),
        r"C:\Windows\Microsoft.NET\Framework64\v4.0.30319\csc.exe",
        r"C:\Windows\Microsoft.NET\Framework\v4.0.30319\csc.exe",
    ]
    for c in candidates:
        if c and Path(c).is_file():
            return Path(c)
    raise RuntimeError("找不到 .NET Framework csc.exe，无法编译安装器")


def build_installer_exe(payload: Path) -> Path:
    version = (ROOT / "VERSION").read_text(encoding="utf-8").strip()
    DIST.mkdir(parents=True, exist_ok=True)
    out = DIST / f"Everstay-Setup-{version}-win64.exe"
    if out.exists():
        out.unlink()
    csc = find_csc()
    src = ROOT / "installer" / "EverstaySetup.cs"
    cmd = [
        str(csc), "/nologo", "/target:winexe", "/optimize+", "/utf8output",
        "/out:" + str(out),
    ]
    icon = ROOT / "companion-ui" / "assets" / "app.ico"
    if icon.is_file():
        cmd.append("/win32icon:" + str(icon))
    cmd += [
        "/r:System.dll", "/r:System.Core.dll", "/r:System.Windows.Forms.dll",
        "/r:System.Drawing.dll", "/r:System.IO.Compression.dll",
        "/r:System.IO.Compression.FileSystem.dll",
        "/resource:" + str(payload) + ",payload.zip",
        str(src),
    ]
    run(cmd, cwd=ROOT)
    if not out.is_file():
        raise RuntimeError("安装器编译失败")
    sha = hashlib.sha256(out.read_bytes()).hexdigest()
    (DIST / f"Everstay-Setup-{version}-win64.sha256").write_text(sha + "  " + out.name + "\n", encoding="utf-8")
    log(f"installer: {out}  ({out.stat().st_size / 1024 / 1024:.1f} MB)")
    log(f"sha256: {sha}")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description="Build Everstay Windows one-click installer")
    ap.add_argument("--clean", action="store_true", help="构建前清理 installer_build 和 payload")
    ap.add_argument("--skip-wheels", action="store_true", help="开发调试用：复用已有 wheelhouse")
    args = ap.parse_args()

    py = ROOT / ".venv" / "Scripts" / "python.exe"
    if not py.is_file():
        raise SystemExit("找不到 .venv\\Scripts\\python.exe，请先在开源版根目录创建虚拟环境")

    if args.clean and BUILD.exists():
        shutil.rmtree(BUILD)
    if STAGE.exists():
        shutil.rmtree(STAGE)
    STAGE.mkdir(parents=True, exist_ok=True)
    # 注：--clean 会连 installer_build/wheelhouse 缓存一起清掉；不加 --clean 可复用缓存

    # 1) 程序源码（白名单/排除规则过滤个人数据）
    for name in TOP_FILES:
        src = ROOT / name
        if src.is_file():
            copy_file(src, STAGE / name)
        else:
            log(f"WARN: 缺少顶层文件 {name}")
    copy_api_brain()
    copy_companion_ui()
    for extra in ("manager",):
        src = ROOT / extra
        if src.is_dir():
            for p in sorted(src.rglob("*")):
                if p.is_file() and not should_skip_common(p.name):
                    copy_file(p, STAGE / extra / p.relative_to(src))

    # 2) 运行时 + 离线依赖
    copy_runtime_python(py)
    build_wheelhouse(py, skip_download=args.skip_wheels)

    # 3) 审计 + 压缩 + 编译
    audit_stage()
    payload = make_payload()
    out = build_installer_exe(payload)
    print(f"\nDONE: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())