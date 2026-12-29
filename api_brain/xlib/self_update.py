# -*- coding: utf-8 -*-
"""xlib.self_update —— 开源版软件内更新（检查 + 从 GitHub 拉最新代码覆盖程序文件）。

设计目标（2026-12-28）：
  · 只更新「程序文件」，绝不碰用户数据（个人配置 / 角色 / 记忆 / 聊天记录 / 凭据 / 运行态 / 缓存全在保护名单里）。
  · 不依赖本机 git（zip 下载安装也能用），只用标准库。
  · 覆盖前把被替换的旧文件备份到 <ROOT>/更新备份/<时间戳>/，出问题可以手工还原。
  · 版本标识：仓库根目录的 VERSION 文件（如 0.1.0）。发新版时改大 VERSION 并 push 即可被用户检查到。

对外：
  current_version() -> str
  check_update()    -> dict {ok, current_version, latest_version, has_update, repo, notes, error?}
  apply_update()    -> dict {ok, count, changed[], skipped, backup_dir, applied_version, restart_required, message, error?}
  is_protected(rel) -> bool   （rel 为仓库根相对路径，True = 受保护，更新时跳过）
"""
from __future__ import annotations

import base64
import io
import json
import os
import re
import shutil
import urllib.error
import urllib.request
import zipfile
from datetime import datetime
from pathlib import Path

# 项目根：<ROOT>/api_brain/xlib/self_update.py
ROOT = Path(__file__).resolve().parent.parent.parent

# 默认更新源（GitHub owner/repo）。可在环境变量 EVERSTAY_UPDATE_REPO 或
# api_brain/brain_config.json 的 "update": {"repo": "owner/repo"} 覆盖。
DEFAULT_REPO = "Fishboy000/everstay"

_UA = "Everstay-Updater/1.0"
_STATE_FILE = ".update_state.json"
_BACKUP_DIRNAME = "更新备份"

# 顶层放行的普通文件（仓库根目录的代码/文档/脚本；数据文件不在此列）
_ALLOW_ROOT_FILES = {
    "setup.py", "setup.html", "setup_gui.pyw", "reset_data.py", "stop.py", "重置数据.py",
    "初始化.bat", "启动.bat", "停止.bat", "重置数据.bat",
    "requirements.txt", "requirements-voice.txt", "pyproject.toml", "VERSION",
    "README.md", "LICENSE", "操作指南.md", "使用指南.md", "项目地图.md",
    ".env.example", ".gitignore", ".gitattributes",
}
# 顶层放行的目录（其内部还要过保护名单）
_ALLOW_DIRS = ("api_brain/", "companion-ui/", "维护手册/", "docs/", "tests/", "manager/")

# 目录前缀保护名单（这些路径下的一切都不覆盖）
_PROTECTED_PREFIXES = (
    ".git/", ".venv/", "python311/", "NapCat/", "node_modules/",
    "UI美化评审/", "更新备份/", "logs/", "备份/", "旧备份/",
    "api_brain/memories/", "api_brain/logs/", "api_brain/models/",
    "companion-ui/人格/", "companion-ui/他/", "companion-ui/聊天记录/",
    "companion-ui/记忆/", "companion-ui/语音缓存/", "companion-ui/语音demo/",
    "companion-ui/桌面预览/", "companion-ui/runtime/audio_clips/",
    "companion-ui/runtime/spk_", "companion-ui/tools/tts-train/",
    "companion-ui/tools/migration/", "companion-ui/ui/plugins/background/assets/",
)
# 精确文件保护名单
_PROTECTED_FILES = {
    "api_brain/brain_config.json", "api_brain/world.json", "api_brain/time_anchors.json",
    "api_brain/instance_lexicon.json", "api_brain/chain_events.json",
    "api_brain/chain_events_archive.json", "api_brain/voice_state.json",
    "api_brain/important_dates.json", "api_brain/proactive_state.json",
    "api_brain/explore_refs.json", "api_brain/explore_state.json",
    "companion-ui/ui_recent_faces.json",
    "companion-ui/.mobile_auth.json", "companion-ui/.audio_secret",
    "companion-ui/.ui_state.json", "companion-ui/.sim_session.json",
    "companion-ui/.sim_window.json", "companion-ui/.sim_presence.json",
    "companion-ui/.offline_pending.json", "companion-ui/.reply_request.json",
    "companion-ui/.reply_response.json", "companion-ui/.pending.json",
    "companion-ui/.send_request.json",
    "companion-ui/runtime/tts_config.json",
    "companion-ui/runtime/qqbot/official_openid_map.json",
}
# 允许覆盖的默认头像（其余 avatar/* 视为用户头像，保护）
_DEFAULT_AVATARS = {"default_avatar.png", "default_avatar_female.png", "default_avatar_male.png"}
# 随库自带、允许更新（但保留用户已填 api_key）的 provider 预设；custom / aux / 自建的不在其中
_PRESET_PROVIDERS = {"_template", "ark", "dashscope", "deepseek", "kimi",
                     "lmstudio", "ollama", "openai", "openrouter", "siliconflow", "zhipu"}
# 隐藏文件里允许更新的几个
_ALLOWED_DOTFILES = {".env.example", ".gitignore", ".gitattributes"}


# ------------------------------------------------------------------ 基础
def _repo() -> str:
    r = str(os.environ.get("EVERSTAY_UPDATE_REPO") or "").strip().strip("/")
    if r:
        return r
    try:
        cfg = json.loads((ROOT / "api_brain" / "brain_config.json").read_text(encoding="utf-8"))
        u = cfg.get("update") if isinstance(cfg, dict) else None
        if isinstance(u, dict) and str(u.get("repo") or "").strip():
            return str(u["repo"]).strip().strip("/")
    except Exception:
        pass
    return DEFAULT_REPO


def _mirror() -> str:
    """可选 GitHub 加速镜像前缀（如 "https://ghproxy.net/"）：
    给原地址前拼上前缀（ghproxy 风格：<mirror>https://github.com/...）。
    环境变量 EVERSTAY_UPDATE_MIRROR 或 brain_config.json 的 update.mirror 配置。"""
    m = str(os.environ.get("EVERSTAY_UPDATE_MIRROR") or "").strip()
    if m:
        return m
    try:
        cfg = json.loads((ROOT / "api_brain" / "brain_config.json").read_text(encoding="utf-8"))
        u = cfg.get("update") if isinstance(cfg, dict) else None
        if isinstance(u, dict) and str(u.get("mirror") or "").strip():
            return str(u["mirror"]).strip()
    except Exception:
        pass
    return ""


def _via_mirror(url: str) -> str:
    m = _mirror()
    if not m:
        return url
    return m.rstrip("/") + "/" + url


def current_version() -> str:
    """当前版本：优先根目录 VERSION 文件，其次 pyproject.toml 的 version。"""
    vf = ROOT / "VERSION"
    try:
        if vf.exists():
            first = vf.read_text(encoding="utf-8", errors="ignore").strip().splitlines()[0].strip()
            if first:
                return first
    except Exception:
        pass
    try:
        t = (ROOT / "pyproject.toml").read_text(encoding="utf-8", errors="ignore")
        m = re.search(r'(?m)^\s*version\s*=\s*"([^"]+)"', t)
        if m:
            return m.group(1).strip()
    except Exception:
        pass
    return "0.0.0"


def _ver_tuple(v: str):
    nums = re.findall(r"\d+", str(v or ""))
    return tuple(int(x) for x in nums[:4]) if nums else (0,)


def _state_path() -> Path:
    return ROOT / _STATE_FILE


def _load_state() -> dict:
    try:
        d = json.loads(_state_path().read_text(encoding="utf-8"))
        return d if isinstance(d, dict) else {}
    except Exception:
        return {}


def _save_state(d: dict) -> None:
    try:
        _state_path().write_text(json.dumps(d, ensure_ascii=False, indent=1), encoding="utf-8")
    except Exception:
        pass


def _http_get(url: str, timeout: float = 15.0) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": _UA, "Accept": "*/*"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


# ------------------------------------------------------------------ 保护名单
def _norm_rel(rel: str) -> str:
    return str(rel or "").replace("\\", "/").strip("/")


def _is_safe_rel(rel: str) -> bool:
    """防路径穿越 / 非法路径：不得含 .. 空段 盘符 等。"""
    if not rel or rel.startswith("/") or "\\" in rel:
        return False
    parts = rel.split("/")
    for seg in parts:
        if not seg or seg in (".", "..") or ":" in seg:
            return False
    return True


def is_protected(rel: str) -> bool:
    """True = 受保护（用户数据 / 私人配置 / 运行态 / 缓存），更新时跳过。"""
    p = _norm_rel(rel)
    if not p or not _is_safe_rel(p):
        return True
    base = p.rsplit("/", 1)[-1]
    low = p.lower()

    # 缓存 / 日志 / 临时
    if "__pycache__/" in low or low.endswith((".pyc", ".pyo", ".log", ".pid", ".tmp", ".bak")):
        return True
    if low.endswith((".tmp", ".temp")) or ".bak-" in low or low.startswith("bak_"):
        return True
    # 任何 .env（.env.example 除外）
    if base.startswith(".env"):
        return base != ".env.example"
    # 隐藏文件 / 隐藏目录（几个白名单除外）
    parts = p.split("/")
    if any(x.startswith(".") for x in parts[:-1]) or base.startswith("."):
        if base not in _ALLOWED_DOTFILES:
            return True
    if p.startswith(_PROTECTED_PREFIXES) or p in _PROTECTED_FILES:
        return True
    # provider 配置：随库预设可更新（apply_update 会保留用户填过的 api_key）；
    # custom.json / aux.json / 自建 provider 等用户自己的配置一律不碰
    if p.startswith("api_brain/providers/"):
        if not base.endswith(".json") or p.count("/") != 2:
            return True
        return base[:-5] not in _PRESET_PROVIDERS
    # 角色 persona：只允许示例 _example.json；真实角色不碰
    if p.startswith("api_brain/personas/"):
        return p != "api_brain/personas/_example.json"
    # 头像：只允许三个默认头像；角色头像不碰
    if p.startswith("companion-ui/ui/avatar/"):
        return base not in _DEFAULT_AVATARS
    # 顶层放行
    if "/" not in p:
        return p not in _ALLOW_ROOT_FILES
    return not p.startswith(_ALLOW_DIRS)


# ------------------------------------------------------------------ 检查更新
def check_update() -> dict:
    """查远端 VERSION（GitHub raw，失败则退回 releases/latest API），与本地版本比较。"""
    repo = _repo()
    cur = current_version()
    out = {"ok": True, "repo": repo, "current_version": cur, "latest_version": cur,
           "has_update": False, "notes": "", "error": ""}
    if not repo:
        out.update(ok=False, error="未配置更新源（GitHub 仓库地址）")
        return out
    last_err = ""
    remote_ver = ""
    notes = ""
    # 1) raw VERSION（快、无 API 限额）；网络不通时可按镜像前缀重试
    for branch in ("main", "master"):
        u = _via_mirror("https://raw.githubusercontent.com/%s/%s/VERSION" % (repo, branch))
        try:
            raw = _http_get(u, timeout=8)
            txt = raw.decode("utf-8", "ignore").strip().splitlines()
            if txt and txt[0].strip():
                remote_ver = txt[0].strip()
                break
        except urllib.error.HTTPError as e:
            last_err = "HTTP %s" % e.code
            if e.code == 404:
                last_err = "仓库/分支不存在或尚未发布（404）"
        except Exception as e:
            last_err = "%s: %s" % (type(e).__name__, str(e)[:80])
    # 2) raw 不通时退回 GitHub API contents（api.github.com 在部分网络下比 raw 可达）
    if not remote_ver:
        try:
            req = urllib.request.Request(
                _via_mirror("https://api.github.com/repos/%s/contents/VERSION?ref=main" % repo),
                headers={"User-Agent": _UA, "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=8) as r:
                d = json.loads(r.read().decode("utf-8", "ignore"))
            b64 = str(d.get("content") or "").replace("\n", "").replace("\r", "")
            if b64:
                txt = base64.b64decode(b64).decode("utf-8", "ignore").strip().splitlines()
                if txt and txt[0].strip():
                    remote_ver = txt[0].strip()
        except urllib.error.HTTPError as e:
            if e.code == 404:
                last_err = "仓库/分支不存在或尚未发布（404）" if not last_err else last_err
        except Exception as e:
            if not last_err:
                last_err = "%s: %s" % (type(e).__name__, str(e)[:80])
    # 3) 再退回 GitHub releases/latest
    if not remote_ver:
        try:
            req = urllib.request.Request(
                _via_mirror("https://api.github.com/repos/%s/releases/latest" % repo),
                headers={"User-Agent": _UA, "Accept": "application/vnd.github+json"})
            with urllib.request.urlopen(req, timeout=8) as r:
                d = json.loads(r.read().decode("utf-8", "ignore"))
            remote_ver = str(d.get("tag_name") or "").strip().lstrip("vV")
            notes = str(d.get("body") or "").strip().replace("\r", "")
            if len(notes) > 400:
                notes = notes[:400] + "…"
        except urllib.error.HTTPError as e:
            if e.code == 404 and "404" not in (last_err or ""):
                last_err = "仓库不存在或尚未发布（404）"
        except Exception as e:
            if not last_err:
                last_err = "%s: %s" % (type(e).__name__, str(e)[:80])
    if not remote_ver:
        hint = "" if _mirror() else "；网络不通可在 brain_config.json 的 update.mirror 填镜像前缀"
        out.update(ok=False, error="检查更新失败：%s%s" % (last_err or "未知错误", hint))
        return out
    out["latest_version"] = remote_ver
    out["notes"] = notes
    out["has_update"] = _ver_tuple(remote_ver) > _ver_tuple(cur)
    return out


# ------------------------------------------------------------------ 下载与覆盖
def _download_zip(repo: str) -> bytes:
    """下载 main 分支源码 zip（单独成函数便于测试 monkeypatch）。"""
    urls = (
        _via_mirror("https://github.com/%s/archive/refs/heads/main.zip" % repo),
        _via_mirror("https://codeload.github.com/%s/zip/refs/heads/main" % repo),
    )
    last = None
    for u in urls:
        try:
            data = _http_get(u, timeout=45)
            if data:
                return data
        except Exception as e:
            last = e
    raise RuntimeError("下载更新包失败：%s" % (last or "空响应"))


def _strip_top(rel: str) -> str:
    """GitHub zip 顶层带 <repo>-main/ 前缀：去掉第一段。"""
    if "/" in rel:
        return rel.split("/", 1)[1]
    return ""


def apply_update(confirm_rules: bool = False, skip_rules: bool = False) -> dict:
    """下载最新代码 → 过滤保护名单 → 备份旧文件 → 覆盖 → 写状态。

    规则保护：api_brain/rules/ 下已存在且内容会变化的规则文件，默认不直接覆盖，
    先返回 needs_rule_confirm=True 让调用方确认；用户可选择：
      - confirm_rules=True：覆盖规则文件（覆盖前照常备份）；
      - skip_rules=True：保留本地规则，只更新其他程序文件；
      - 两者都不传：只返回确认提示，不写任何文件。
    """
    repo = _repo()
    out = {"ok": True, "count": 0, "changed": [], "skipped": 0, "backup_dir": "",
           "applied_version": "", "restart_required": False, "message": "", "error": "",
           "needs_rule_confirm": False, "rule_changes": [], "skipped_rules": []}
    if not repo:
        out.update(ok=False, error="未配置更新源（GitHub 仓库地址）")
        return out
    chk = check_update()
    if chk.get("ok") and not chk.get("has_update"):
        out.update(message="已是最新版本，无需更新", applied_version=chk.get("current_version") or current_version())
        return out
    try:
        data = _download_zip(repo)
    except Exception as e:
        out.update(ok=False, error=str(e))
        return out
    if not data or len(data) > 200 * 1024 * 1024:
        out.update(ok=False, error="更新包为空或过大，已取消")
        return out
    try:
        zf = zipfile.ZipFile(io.BytesIO(data))
    except Exception as e:
        out.update(ok=False, error="更新包损坏：%s" % e)
        return out

    skipped = 0
    pending = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        # 跳过符号链接
        if ((info.external_attr >> 16) & 0o170000) == 0o120000:
            skipped += 1
            continue
        rel = _strip_top(_norm_rel(info.filename))
        if not _is_safe_rel(rel) or is_protected(rel):
            skipped += 1
            continue
        try:
            raw = zf.read(info)
        except Exception:
            skipped += 1
            continue
        target = ROOT / rel
        if rel.startswith("api_brain/providers/") and target.exists():
            # 预设 provider：更新模型/地址等字段，但保留用户在这个文件里填过的 api_key
            try:
                old_doc = json.loads(target.read_text(encoding="utf-8-sig"))
                new_doc = json.loads(raw.decode("utf-8-sig"))
            except Exception:
                skipped += 1
                continue
            if isinstance(old_doc, dict) and isinstance(new_doc, dict):
                old_key = old_doc.get("api_key")
                if str(old_key or "").strip():
                    new_doc["api_key"] = old_key
                    raw = (json.dumps(new_doc, ensure_ascii=False, indent=2) + "\n").encode("utf-8")
        if target.exists():
            if not target.is_file():
                skipped += 1
                continue
            try:
                if target.read_bytes() == raw:
                    continue          # 内容一致，不算改动
            except Exception:
                pass
        pending.append((rel, raw, target))

    # 规则文件可能被用户手工优化过：涉及已有规则文件变化时先确认，不静默覆盖。
    rule_changes = [rel for rel, _raw, target in pending
                    if rel.startswith("api_brain/rules/") and target.exists()]
    if rule_changes and not confirm_rules and not skip_rules:
        out.update(needs_rule_confirm=True, rule_changes=rule_changes, skipped=skipped,
                   message="本次更新会覆盖 %d 个规则文件，请确认是否覆盖（旧文件会先备份）" % len(rule_changes))
        return out

    ts = datetime.now().strftime("%Y%m%d-%H%M%S")
    backup_root = ROOT / _BACKUP_DIRNAME / ts
    changed = []
    skipped_rules = []
    skip_set = set(rule_changes) if skip_rules else set()
    for rel, raw, target in pending:
        if rel in skip_set:
            skipped += 1
            skipped_rules.append(rel)
            continue
        if target.exists():
            # 覆盖前备份旧文件
            try:
                bp = backup_root / rel
                bp.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(target, bp)
            except Exception:
                pass
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp = target.with_name(target.name + ".upd_tmp")
        tmp.write_bytes(raw)
        os.replace(tmp, target)
        changed.append(rel)

    if not changed:
        msg = "文件已是新版内容，无需更新"
        if skipped_rules:
            msg = "已保留 %d 个本地规则文件，没有其他可更新文件" % len(skipped_rules)
        out.update(skipped=skipped, skipped_rules=skipped_rules, rule_changes=rule_changes,
                   message=msg, applied_version=chk.get("latest_version") or current_version())
        return out
    newver = chk.get("latest_version") or current_version()
    _save_state({"applied_version": newver, "applied_at": datetime.now().isoformat(timespec="seconds"),
                 "repo": repo})
    msg = "已更新 %d 个文件，重启聊天窗和大脑后生效" % len(changed)
    if skipped_rules:
        msg += "；已保留 %d 个本地规则文件（未覆盖）" % len(skipped_rules)
    out.update(count=len(changed), changed=changed, skipped=skipped,
               skipped_rules=skipped_rules, rule_changes=rule_changes,
               backup_dir=str(backup_root) if backup_root.exists() else "",
               applied_version=newver, restart_required=True, message=msg)
    return out