# -*- coding: utf-8 -*-
"""admin_config_api.py · 开发者管理平台的配置管理接口（仅本地 127.0.0.1 使用）。

由 memory_viz_server.py 的路由调用：handle_get(path, query) / handle_post(path, body)。
覆盖：模型服务（providers）、我的信息、世界观、时间线、生活词表（锚词/方言词）、
人格设定小节与规则文件编辑、玩法与插件 / 主动消息 / 看图 / 语音 / 记忆开关。
所有写入走原子写，并在 memories/admin_backups 留一份旧文件备份。
"""
import json
import os
import re
import shutil
import time
from datetime import datetime
from pathlib import Path

BASE = Path(__file__).resolve().parent
ROOT = BASE.parent
CFG_FILE = BASE / "brain_config.json"
CFG_EXAMPLE = BASE / "brain_config.example.json"
WORLD_FILE = BASE / "world.json"
TIME_FILE = BASE / "time_anchors.json"
LEX_FILE = BASE / "instance_lexicon.json"
LEX_EXAMPLE = BASE / "instance_lexicon.example.json"
PERSONAS_DIR = BASE / "personas"
PROVIDERS_DIR = BASE / "providers"
RULES_DIR = BASE / "rules"
PERSONA_ROOT = ROOT / "companion-ui" / "人格"
BACKUP_DIR = BASE / "memories" / "admin_backups"

WORLD_GEOS = {
    "same_city": {"label": "同城·不同片区", "near": "城西", "far": "城东"},
    "close": {"label": "同城·住得近", "near": "梧桐里", "far": "河滨路"},
    "nearby": {"label": "异地·1~2小时", "near": "临江市", "far": "云州市"},
    "far": {"label": "异地·较远", "near": "北川", "far": "南屿"},
}
_GEO_ALIAS = {
    "同城": "same_city", "same_city": "same_city", "同城不同片区": "same_city", "同城·不同片区": "same_city",
    "住得近": "close", "close": "close", "同城住得近": "close", "同城·住得近": "close",
    "异地": "nearby", "nearby": "nearby", "异地·1~2小时": "nearby", "异地一两小时": "nearby",
    "far": "far", "异地较远": "far", "异地·较远": "far",
}

_TIME_DOC = ("时间线锚点（不变量，由初始化引导填写）。代码据此算值，每轮替换注入文本里的 "
             "{{年龄}}/{{年级}}/{{在一起}}/{{他的年级}}。改完不必重启 brain（按 mtime 重读）。"
             "null = 未填，对应变量不注入。")


def _load_json(path, default):
    try:
        if path.exists():
            d = json.loads(path.read_text(encoding="utf-8"))
            return d if isinstance(d, dict) else default
    except Exception:
        pass
    return json.loads(json.dumps(default))


def _backup(path):
    try:
        if not path.exists():
            return
        BACKUP_DIR.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
        shutil.copy2(path, BACKUP_DIR / f"{ts}_{path.name}")
        files = sorted(BACKUP_DIR.glob("*_" + path.name), key=lambda p: p.stat().st_mtime, reverse=True)
        for old in files[12:]:
            try:
                old.unlink()
            except Exception:
                pass
    except Exception:
        pass


def _save_json(path, obj):
    _backup(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(tmp, path)


def _load_cfg():
    if CFG_FILE.exists():
        return _load_json(CFG_FILE, {})
    return _load_json(CFG_EXAMPLE, {})


def _persona_key(cfg):
    return str((cfg or {}).get("persona") or "_example").strip() or "_example"


def _persona_path(cfg):
    p = PERSONAS_DIR / f"{_persona_key(cfg)}.json"
    if p.exists():
        return p
    ex = PERSONAS_DIR / "_example.json"
    return ex


def _persona_dir(doc):
    d = str((doc or {}).get("dir") or "").replace("{ROOT}", str(ROOT))
    p = Path(d) if d else (PERSONA_ROOT / str((doc or {}).get("name") or ""))
    try:
        p = p.resolve()
        if str(p).startswith(str((ROOT / "companion-ui").resolve())):
            return p
    except Exception:
        pass
    return None


def _safe_file(kind, name):
    name = str(name or "").strip().replace("\\", "/")
    if not name or name.startswith("/") or ".." in name.split("/") or not name.lower().endswith(".md"):
        return None
    if kind == "rule":
        base = RULES_DIR.resolve()
    else:
        cfg = _load_cfg()
        doc = _load_json(_persona_path(cfg), {})
        d = _persona_dir(doc)
        if not d:
            return None
        base = d.resolve()
    p = (base / name).resolve()
    try:
        p.relative_to(base)
    except Exception:
        return None
    return p


def _world_default(mode="two"):
    if mode == "one":
        return {
            "mode": "one", "geo": "same_city",
            "worlds": {"near": "城西", "far": "城东"},
            "carriers": {
                "sim_face": {"label": "线下 · 见面", "rule": "世界与载体-同世界.md#世界申明（通用·同世界）,面对面",
                             "visible": True, "time_jump": True, "media": False},
                "sim_phone": {"label": "线上 · 手机", "rule": "世界与载体-同世界.md#世界申明（通用·同世界）,手机",
                              "visible": False, "time_jump": True, "media": True},
            },
            "overrides": {"sim_face": "变体 A", "sim_phone": "变体 B"},
        }
    return {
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


def _world_view():
    raw = _load_json(WORLD_FILE, {})
    mode = "one" if str(raw.get("mode") or "").strip().lower() in ("one", "same", "single") else "two"
    d = _world_default(mode)
    w = raw.get("worlds") if isinstance(raw.get("worlds"), dict) else {}
    for k in ("near", "far", "gate"):
        if isinstance(w.get(k), str) and w[k].strip():
            d["worlds"][k] = w[k].strip()
    if mode == "one":
        g = _GEO_ALIAS.get(str(raw.get("geo") or "").strip().lower(), "same_city")
        d["geo"] = g
    d["_exists"] = WORLD_FILE.exists()
    return d


def _time_view():
    raw = _load_json(TIME_FILE, {})
    me = raw.get("我") if isinstance(raw.get("我"), dict) else {}
    him = raw.get("他") if isinstance(raw.get("他"), dict) else {}
    return {
        "persona_birth": me.get("birth"),
        "persona_enroll_year": me.get("enroll_year"),
        "user_birth": him.get("birth"),
        "user_enroll_year": him.get("enroll_year"),
        "together_date": raw.get("在一起"),
    }


def _lexicon_view():
    exists = LEX_FILE.exists()
    d = _load_json(LEX_FILE if exists else LEX_EXAMPLE, {})
    anchors = d.get("anchor_words")
    anchors = [str(x).strip() for x in anchors if str(x or "").strip()] if isinstance(anchors, list) else []
    dialect = d.get("dialect_overrides") if isinstance(d.get("dialect_overrides"), dict) else {}
    dialect = {str(k).strip(): str(v).strip() for k, v in dialect.items() if str(k or "").strip() and str(v or "").strip()}
    return {"exists": exists, "anchors": anchors, "dialect": dialect}


AUX_PROVIDER_NAME = "aux"


def _provider_docs():
    """所有可选的模型提供方预设（不含辅助模型自身的 aux.json）。"""
    if not PROVIDERS_DIR.exists():
        return
    for p in sorted(PROVIDERS_DIR.glob("*.json")):
        if p.name.startswith("_") or p.stem == AUX_PROVIDER_NAME:
            continue
        yield p, _load_json(p, {})


def _key_is_set(j):
    """这个 provider 是否已配好密钥：直接写在 json 里，或对应环境变量已定义（如 .env 里的 DEEPSEEK_API_KEY）。"""
    if str(j.get("api_key") or "").strip():
        return True
    env = str(j.get("api_key_env") or "").strip()
    return bool(env and str(os.environ.get(env) or "").strip())


def _providers_view(cfg=None):
    out = []
    for p, j in _provider_docs():
        out.append({
            "name": p.stem,
            "label": str(j.get("label") or p.stem),
            "base_url": str(j.get("base_url") or ""),
            "model": str(j.get("model") or ""),
            "temperature": j.get("temperature", 0.9),
            "max_tokens": j.get("max_tokens", 600),
            "api_key_env": str(j.get("api_key_env") or ""),
            "api_key_set": _key_is_set(j),
            "has_file": p.exists(),
        })
    return out


def _infer_aux_preset(doc, aux_name=""):
    """从 aux.json 里推断它基于哪个提供方预设（兼容初始化引导写的老文件）。"""
    doc = doc if isinstance(doc, dict) else {}
    preset = str(doc.get("preset") or "").strip().lower()
    if preset and preset != AUX_PROVIDER_NAME and (PROVIDERS_DIR / f"{preset}.json").exists():
        return preset
    m = re.search(r"来自\s*([A-Za-z0-9_\-]+)", str(doc.get("label") or ""))
    if m:
        cand = m.group(1).lower()
        if cand != AUX_PROVIDER_NAME and (PROVIDERS_DIR / f"{cand}.json").exists():
            return cand
    if aux_name and aux_name != AUX_PROVIDER_NAME and (PROVIDERS_DIR / f"{aux_name}.json").exists():
        return aux_name
    base = str(doc.get("base_url") or "").strip().rstrip("/")
    if base:
        for p, j in _provider_docs():
            if str(j.get("base_url") or "").strip().rstrip("/") == base:
                return p.stem
    return "custom"


def _aux_view(cfg):
    cfg = cfg if isinstance(cfg, dict) else {}
    main_name = str(cfg.get("provider") or "deepseek").strip() or "deepseek"
    aux_name = str(cfg.get("aux_provider") or "").strip()
    if aux_name == main_name:
        aux_name = ""
    path = None
    if aux_name == AUX_PROVIDER_NAME:
        cand = PROVIDERS_DIR / f"{AUX_PROVIDER_NAME}.json"
        path = cand if cand.exists() else None
    elif aux_name:
        cand = PROVIDERS_DIR / f"{aux_name}.json"
        path = cand if cand.exists() else None
    if not aux_name or not path:
        return {
            "mode": "follow", "provider": aux_name, "preset": "", "label": "",
            "base_url": "", "model": "", "temperature": None, "max_tokens": None,
            "api_key_env": "", "api_key_set": False, "has_file": False,
        }
    doc = _load_json(path, {})
    return {
        "mode": "custom",
        "provider": aux_name,
        "preset": _infer_aux_preset(doc, aux_name),
        "label": str(doc.get("label") or aux_name),
        "base_url": str(doc.get("base_url") or ""),
        "model": str(doc.get("model") or ""),
        "temperature": doc.get("temperature"),
        "max_tokens": doc.get("max_tokens"),
        "api_key_env": str(doc.get("api_key_env") or ""),
        "api_key_set": _key_is_set(doc),
        "has_file": True,
    }


def _files_view(cfg):
    doc = _load_json(_persona_path(cfg), {})
    out = {"persona": [], "rule": []}
    d = _persona_dir(doc)
    if d and d.exists():
        out["persona"] = sorted(str(p.relative_to(d)).replace("\\", "/") for p in d.rglob("*.md"))
    if RULES_DIR.exists():
        out["rule"] = sorted(str(p.relative_to(RULES_DIR)).replace("\\", "/") for p in RULES_DIR.rglob("*.md"))
    return out


def get_config():
    cfg = _load_cfg()
    user = cfg.get("user") if isinstance(cfg.get("user"), dict) else {}
    persona_doc = _load_json(_persona_path(cfg), {})
    pl = cfg.get("plugins") if isinstance(cfg.get("plugins"), dict) else {}
    items = pl.get("items") if isinstance(pl.get("items"), dict) else {}
    plugins = [{
        "id": str(k),
        "label": str((v or {}).get("label") or k),
        "desc": str((v or {}).get("desc") or ""),
        "enabled": (v or {}).get("enabled") is not False,
    } for k, v in items.items()]
    order = [str(x) for x in (pl.get("order") or []) if str(x) in items]
    for k in items:
        if str(k) not in order:
            order.append(str(k))
    pro = cfg.get("proactive") if isinstance(cfg.get("proactive"), dict) else {}
    vis = cfg.get("vision") if isinstance(cfg.get("vision"), dict) else {}
    mem = cfg.get("memory") if isinstance(cfg.get("memory"), dict) else {}
    voice = cfg.get("voice") if isinstance(cfg.get("voice"), dict) else {}
    return {
        "ok": True,
        "persona_key": _persona_key(cfg),
        "persona": {
            "name": str(persona_doc.get("name") or ""),
            "short_name": str(persona_doc.get("short_name") or ""),
            "identity_line": str(persona_doc.get("identity_line") or ""),
            "user_pronoun": str(persona_doc.get("user_pronoun") or "他"),
        },
        "provider": str(cfg.get("provider") or "deepseek"),
        "aux_provider": str(cfg.get("aux_provider") or ""),
        "aux": _aux_view(cfg),
        "providers": _providers_view(cfg),
        "user": {
            "name": str(user.get("name") or ""),
            "gender": str(user.get("gender") or ""),
            "profile_line": str(user.get("profile_line") or ""),
            "place": str(user.get("place") or ""),
            "background": str(user.get("background") or ""),
            "qq_id": str(user.get("qq_id") or ""),
        },
        "world": _world_view(),
        "world_geos": [{"key": k, "label": v["label"], "near": v["near"], "far": v["far"]} for k, v in WORLD_GEOS.items()],
        "time": _time_view(),
        "lexicon": _lexicon_view(),
        "plugins": {"order": order, "items": plugins},
        "proactive": {
            "enabled": pro.get("enabled") is not False,
            "window_start": str(pro.get("window_start") or "08:00"),
            "window_end": str(pro.get("window_end") or "23:00"),
            "max_per_day": pro.get("max_per_day", 5),
            "min_gap_minutes": pro.get("min_gap_minutes", 60),
            "min_idle_minutes": pro.get("min_idle_minutes", 30),
        },
        "vision": {"enabled": vis.get("enabled") is not False},
        "voice": {"enabled": bool(voice.get("enabled"))},
        "memory": {
            "enabled": mem.get("enabled") is not False,
            "llm_maintain_enabled": bool(((mem.get("llm_maintain") or {}).get("enabled"))),
            "auto_ingest_enabled": bool(((mem.get("auto_ingest") or {}).get("enabled"))),
            "weekly_enabled": bool(((mem.get("weekly") or {}).get("enabled"))),
            "handnote_enabled": bool(((mem.get("handnote") or {}).get("enabled"))),
        },
        "files": _files_view(cfg),
        "paths": {
            "brain_config": str(CFG_FILE),
            "world": str(WORLD_FILE),
            "time": str(TIME_FILE),
            "lexicon": str(LEX_FILE),
            "rules": str(RULES_DIR),
        },
    }


def _valid_hhmm(s):
    s = str(s or "").strip()
    if len(s) != 5 or s[2] != ":":
        return False
    try:
        h, m = int(s[:2]), int(s[3:])
        return 0 <= h <= 23 and 0 <= m <= 59
    except Exception:
        return False


def _valid_date(s):
    s = str(s or "").strip()
    if not s:
        return ""
    if not (len(s) == 10 and s[4] == "-" and s[7] == "-"):
        raise ValueError("日期格式应为 YYYY-MM-DD")
    try:
        datetime.strptime(s, "%Y-%m-%d")
    except Exception:
        raise ValueError("日期不合法：" + s)
    return s


def _valid_year(s):
    s = str(s or "").strip()
    if not s:
        return None
    if not (len(s) == 4 and s.isdigit()):
        raise ValueError("年份应为 4 位数字，如 2024")
    y = int(s)
    if not (1900 <= y <= 2100):
        raise ValueError("年份超出范围")
    return y


def handle_post(path, body):
    body = body if isinstance(body, dict) else {}
    if path == "/api/admin/save/provider":
        name = str(body.get("name") or "").strip()
        p = PROVIDERS_DIR / f"{name}.json"
        if not name or not p.exists() or name.startswith("_") or name == AUX_PROVIDER_NAME:
            return {"ok": False, "error": "未知的模型服务：" + name}
        j = _load_json(p, {})
        base = str(body.get("base_url") or "").strip().rstrip("/")
        if base and not (base.startswith("http://") or base.startswith("https://")):
            return {"ok": False, "error": "Base URL 要以 http:// 或 https:// 开头"}
        if base:
            j["base_url"] = base
        if "model" in body:
            j["model"] = str(body.get("model") or "").strip()
        try:
            if str(body.get("temperature") or "").strip() != "":
                t = float(body.get("temperature"))
                if not (0 <= t <= 2):
                    return {"ok": False, "error": "temperature 要在 0~2 之间"}
                j["temperature"] = t
            if str(body.get("max_tokens") or "").strip() != "":
                mt = int(body.get("max_tokens"))
                if not (16 <= mt <= 100000):
                    return {"ok": False, "error": "max_tokens 范围 16~100000"}
                j["max_tokens"] = mt
        except Exception:
            return {"ok": False, "error": "temperature / max_tokens 要是数字"}
        key = str(body.get("api_key") or "").strip()
        if key:
            j["api_key"] = key
        _save_json(p, j)
        cfg = _load_cfg()
        if body.get("set_active"):
            cfg["provider"] = name
        _save_json(CFG_FILE, cfg)
        return {"ok": True, "message": "主模型配置已保存" + ("（已设为主服务）" if body.get("set_active") else "")}

    if path == "/api/admin/save/aux":
        cfg = _load_cfg()
        mode = str(body.get("mode") or "follow").strip().lower()
        if mode in ("follow", "跟随主服务", "none"):
            cfg.pop("aux_provider", None)
            _save_json(CFG_FILE, cfg)
            return {"ok": True, "message": "辅助模型已设为跟随主服务"}
        if mode not in ("custom", "独立配置"):
            return {"ok": False, "error": "未知的辅助模型模式：" + mode}
        preset = str(body.get("preset") or "").strip().lower()
        if not preset or preset == AUX_PROVIDER_NAME or not re.fullmatch(r"[a-z0-9_\-]+", preset):
            return {"ok": False, "error": "请选择辅助模型的提供方"}
        base_path = PROVIDERS_DIR / f"{preset}.json"
        if not base_path.exists():
            return {"ok": False, "error": "未知的提供方：" + preset}
        preset_doc = _load_json(base_path, {})
        aux_path = PROVIDERS_DIR / f"{AUX_PROVIDER_NAME}.json"
        existing = _load_json(aux_path, {}) if aux_path.exists() else {}
        existing_preset = _infer_aux_preset(existing, AUX_PROVIDER_NAME) if existing else ""
        use_existing = bool(existing) and existing_preset == preset
        data = dict(existing if use_existing else preset_doc)
        base_url = str(body.get("base_url") if "base_url" in body else "").strip().rstrip("/")
        model = str(body.get("model") if "model" in body else "").strip()
        api_key = str(body.get("api_key") or "").strip()
        if base_url and not (base_url.startswith("http://") or base_url.startswith("https://")):
            return {"ok": False, "error": "Base URL 要以 http:// 或 https:// 开头"}
        if preset == "custom":
            if not base_url:
                return {"ok": False, "error": "自定义辅助接口需要填 Base URL"}
            if not model:
                return {"ok": False, "error": "自定义辅助接口需要填模型名"}
            data["base_url"] = base_url
            data["api_key_env"] = ""
            is_local = ("localhost" in base_url) or ("127.0.0.1" in base_url) or ("::1" in base_url)
            if not api_key and use_existing:
                api_key = str(existing.get("api_key") or "").strip()
            if not api_key and not is_local:
                return {"ok": False, "error": "自定义辅助接口还需要填 API Key"}
            if api_key:
                data["api_key"] = api_key
        else:
            if base_url:
                data["base_url"] = base_url
            if not data.get("base_url"):
                data["base_url"] = str(preset_doc.get("base_url") or "")
            if not model:
                model = str(data.get("model") or "")
            if api_key:
                data["api_key"] = api_key
        eff_base = str(data.get("base_url") or "")
        is_local = ("localhost" in eff_base) or ("127.0.0.1" in eff_base) or ("::1" in eff_base)
        if not model and not is_local:
            return {"ok": False, "error": f"请填辅助模型的模型名（提供方 {preset} 的默认模型为空）"}
        data["name"] = AUX_PROVIDER_NAME
        data["label"] = f"辅助模型（后台记忆 · 来自 {preset}）"
        data["type"] = data.get("type") or "openai_compatible"
        data["preset"] = preset
        data["model"] = model
        data["notes"] = "开发者管理平台保存的独立辅助模型配置（后台记忆/写侧用）；可随时回来改。"
        _save_json(aux_path, data)
        cfg["aux_provider"] = AUX_PROVIDER_NAME
        _save_json(CFG_FILE, cfg)
        return {"ok": True, "message": f"辅助模型已保存：{preset} · {model}"}

    if path == "/api/admin/save/user":
        cfg = _load_cfg()
        user = cfg.setdefault("user", {})
        if not isinstance(user, dict):
            user = {}
            cfg["user"] = user
        name = str(body.get("name") or "").strip()
        if name:
            user["name"] = name
        for k in ("gender", "profile_line", "place", "background"):
            if k in body:
                user[k] = str(body.get(k) or "").strip()
        qq = str(body.get("qq_id") or "").strip()
        if qq:
            if not qq.isdigit():
                return {"ok": False, "error": "QQ 号只能填数字"}
            user["qq_id"] = int(qq)
        uid = str(user.get("qq_id") or "10000")
        mem = cfg.setdefault("memory", {})
        if isinstance(mem, dict):
            nm = mem.setdefault("nickname_map", {})
            if isinstance(nm, dict) and name:
                nm[uid] = name
        imp = cfg.setdefault("impression_card", {})
        if isinstance(imp, dict) and name:
            imp["nick"] = name
        _save_json(CFG_FILE, cfg)
        # 同步当前角色的 persona.user（规则里的 {user_place}/{user_background}）
        pp = _persona_path(cfg)
        pd = _load_json(pp, {})
        pu = pd.setdefault("user", {})
        if isinstance(pu, dict):
            if name:
                pu["name"] = name
            if user.get("place"):
                pu["place"] = user["place"]
            if user.get("background"):
                pu["background"] = user["background"]
            _save_json(pp, pd)
        return {"ok": True, "message": "你的信息已保存（重启聊天窗口后界面生效）"}

    if path == "/api/admin/save/world":
        mode = "one" if str(body.get("mode") or "").strip().lower() in ("one", "同", "same") else "two"
        geo = _GEO_ALIAS.get(str(body.get("geo") or "").strip().lower(), "same_city")
        w = _world_default(mode)
        worlds_in = body.get("worlds") if isinstance(body.get("worlds"), dict) else {}
        for k in ("near", "far", "gate"):
            v = str(worlds_in.get(k) or "").strip()
            if v:
                w["worlds"][k] = v[:16]
        if mode == "one":
            w["worlds"].pop("gate", None)
            w["geo"] = geo
            if not worlds_in.get("near"):
                w["worlds"]["near"] = WORLD_GEOS[geo]["near"]
            if not worlds_in.get("far"):
                w["worlds"]["far"] = WORLD_GEOS[geo]["far"]
        else:
            w.pop("geo", None)
        _save_json(WORLD_FILE, w)
        return {"ok": True, "message": "世界观已保存（重启聊天窗口 / brain 后完全生效）"}

    if path == "/api/admin/save/time":
        try:
            pb = _valid_date(body.get("persona_birth"))
            ub = _valid_date(body.get("user_birth"))
            td = _valid_date(body.get("together_date"))
            pe = _valid_year(body.get("persona_enroll_year"))
            ue = _valid_year(body.get("user_enroll_year"))
        except ValueError as e:
            return {"ok": False, "error": str(e)}
        ta = _load_json(TIME_FILE, {})
        ta["说明"] = _TIME_DOC
        ta["我"] = {"birth": pb or None, "enroll_year": pe}
        ta["他"] = {"birth": ub or None, "enroll_year": ue}
        ta["在一起"] = td or None
        _save_json(TIME_FILE, ta)
        return {"ok": True, "message": "时间线已保存（brain 按文件时间自动重读）"}

    if path == "/api/admin/save/lexicon":
        raw_anchors = body.get("anchors")
        if isinstance(raw_anchors, str):
            import re as _re
            anchors = [x.strip() for x in _re.split(r"[,，、;；\n]+", raw_anchors) if x.strip()]
        elif isinstance(raw_anchors, list):
            anchors = [str(x or "").strip() for x in raw_anchors if str(x or "").strip()]
        else:
            anchors = []
        anchors = list(dict.fromkeys(anchors))[:12]
        raw_d = body.get("dialect")
        dialect = {}
        if isinstance(raw_d, dict):
            for k, v in raw_d.items():
                k, v = str(k or "").strip()[:12], str(v or "").strip()[:100]
                if k and v:
                    dialect[k] = v
        elif isinstance(raw_d, str):
            import re as _re
            for ln in raw_d.splitlines():
                t = ln.strip().lstrip("-·•* ").strip()
                if not t:
                    continue
                mm = _re.split(r"\s*(?:——|—|：|:|=)\s*", t, maxsplit=1)
                if len(mm) == 2 and mm[0].strip() and mm[1].strip():
                    dialect[mm[0].strip()[:12]] = mm[1].strip()[:100]
        lex = _load_json(LEX_FILE if LEX_FILE.exists() else LEX_EXAMPLE, {})
        if not isinstance(lex, dict):
            lex = {}
        lex["anchor_words"] = anchors
        lex["fixed_event_hints"] = list(anchors)
        lex["dialect_overrides"] = dialect
        lex["_doc"] = ("由开发者管理平台维护的词表（基于示例结构；可编辑 anchor_words / dialect_overrides / "
                       "life_tree / life_face_words 等）。")
        _save_json(LEX_FILE, lex)
        return {"ok": True, "message": "生活词表已保存（锚词 %d 个 / 方言词 %d 条）" % (len(anchors), len(dialect))}

    if path == "/api/admin/save/persona":
        cfg = _load_cfg()
        pp = _persona_path(cfg)
        doc = _load_json(pp, {})
        if not doc:
            return {"ok": False, "error": "找不到当前角色配置"}
        for k in ("short_name", "identity_line", "user_pronoun"):
            if k in body:
                v = str(body.get(k) or "").strip()
                if v:
                    doc[k] = v
        _save_json(pp, doc)
        return {"ok": True, "message": "角色基本信息已保存（重启聊天窗口后人物卡生效）"}

    if path == "/api/admin/save/runtime":
        cfg = _load_cfg()
        # plugins
        if isinstance(body.get("plugins"), list):
            pl = cfg.setdefault("plugins", {})
            items = pl.setdefault("items", {})
            for it in body["plugins"]:
                if not isinstance(it, dict):
                    continue
                pid = str(it.get("id") or "").strip()
                if not pid:
                    continue
                cur = items.setdefault(pid, {})
                if "enabled" in it:
                    cur["enabled"] = bool(it.get("enabled"))
        # proactive
        if isinstance(body.get("proactive"), dict):
            p = body["proactive"]
            pro = cfg.setdefault("proactive", {})
            if "enabled" in p:
                pro["enabled"] = bool(p.get("enabled"))
            for k in ("window_start", "window_end"):
                v = str(p.get(k) or "").strip()
                if v:
                    if not _valid_hhmm(v):
                        return {"ok": False, "error": "主动消息时段格式应为 HH:MM"}
                    pro[k] = v
            try:
                if str(p.get("max_per_day") or "").strip() != "":
                    pro["max_per_day"] = max(1, min(50, int(p.get("max_per_day"))))
                if str(p.get("min_gap_minutes") or "").strip() != "":
                    pro["min_gap_minutes"] = max(1, min(1440, int(p.get("min_gap_minutes"))))
                if str(p.get("min_idle_minutes") or "").strip() != "":
                    pro["min_idle_minutes"] = max(1, min(1440, int(p.get("min_idle_minutes"))))
            except Exception:
                return {"ok": False, "error": "主动消息的条数/分钟要是数字"}
        if isinstance(body.get("vision"), dict) and "enabled" in body["vision"]:
            vis = cfg.setdefault("vision", {})
            vis["enabled"] = bool(body["vision"].get("enabled"))
        if isinstance(body.get("voice"), dict) and "enabled" in body["voice"]:
            vo = cfg.setdefault("voice", {})
            vo["enabled"] = bool(body["voice"].get("enabled"))
        if isinstance(body.get("memory"), dict):
            m = body["memory"]
            mem = cfg.setdefault("memory", {})
            if "enabled" in m:
                mem["enabled"] = bool(m.get("enabled"))
            for src, key in (("llm_maintain_enabled", "llm_maintain"), ("auto_ingest_enabled", "auto_ingest"),
                             ("weekly_enabled", "weekly"), ("handnote_enabled", "handnote")):
                if src in m:
                    sub = mem.setdefault(key, {})
                    if isinstance(sub, dict):
                        sub["enabled"] = bool(m.get(src))
        _save_json(CFG_FILE, cfg)
        return {"ok": True, "message": "玩法与运行配置已保存（重启 brain / 聊天窗口后完全生效）"}

    if path == "/api/admin/file/save":
        kind = str(body.get("kind") or "").strip()
        name = str(body.get("name") or "").strip()
        p = _safe_file(kind, name)
        if not p:
            return {"ok": False, "error": "文件不在允许编辑的范围内"}
        _backup(p)
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(str(body.get("text") or ""), encoding="utf-8")
        return {"ok": True, "message": "已保存 " + name + "（旧版本已备份）"}

    return None


def handle_get(path, query):
    if path == "/api/admin/config":
        return get_config()
    if path == "/api/admin/file":
        kind = str((query.get("kind") or [""])[0]).strip()
        name = str((query.get("name") or [""])[0]).strip()
        p = _safe_file(kind, name)
        if not p or not p.exists():
            return {"ok": False, "error": "找不到该文件"}
        try:
            return {"ok": True, "kind": kind, "name": name, "text": p.read_text(encoding="utf-8", errors="ignore")}
        except Exception as e:
            return {"ok": False, "error": str(e)}
    return None