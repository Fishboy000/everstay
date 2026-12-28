# -*- coding: utf-8 -*-
"""xlib.env_notes —— 环境注记的「料」：天气 / 日历 / 重要日子。

2026-10-18 从 `brain.py` 拆出（brain 拆分 · 批次 5 第二层的前置）。

搬它的原因：主动消息（`_proactive_note` / `_followup_note`）造注记时要问
「今天什么节」「天气怎么样」「有没有快到纪念日」，原本得反向 import brain。
把「料」下沉之后，主动消息与环境注记两个消费者都只依赖本模块。

⛔ 不含「组装」：`build_env_note`（把料拼成注入文本）留在 brain ——
   它要读配置、拼上下文，属于编排侧。

⚠️ brain.py 用 `from xlib.env_notes import ...` 重新导出，测试靠 `brain.xxx = fake` 打桩。
"""
import json
import os
import re
import threading
import urllib.request
from datetime import datetime, timedelta
from pathlib import Path

from xlib.common import BASE_DIR, log
from xlib.xio import _atomic_write

# 开源解耦 W4：所在地天气坐标从 brain_config.json 的 location 读（缺省兜底示例城市）。
def _loc_cfg():
    try:
        from xlib.llm import load_config
        _c, _p, _pe = load_config()
        return _c.get("location") or {}
    except Exception:
        return {}

_LOC = _loc_cfg()
_LOC_NAME = str(_LOC.get("name") or "示例城市")
_LOC_LON = float(_LOC.get("lon") or 116.4074)
_LOC_LAT = float(_LOC.get("lat") or 39.9042)
_LOC_AREAID = str(_LOC.get("areaid") or "101010100")
_LOC_WTTR = str(_LOC.get("wttr_city") or "Beijing")


_WEATHER_URL = "https://wttr.in/%s?format=j1&lang=zh" % _LOC_WTTR   # 兜底：免费无 key，但为模型插值、非观测

# 2026-12-02（天气口径改造·换源）：
#   wttr.in 的 current_condition 是全球模式插值（连"所在地"都是地理编码猜的点），
#   常与眼前实况对不上，被误当"她窗外的此刻"。
#   优先用有坐标精度的源：中国天气网所在地站实况（官方观测）→ 和风（有 key 时，实况）→
#   Open-Meteo（无 key，高分辨率模式值）。wttr.in 降为最后兜底。
#   ⚠️ 换源不改口径：天气注记仍然只描述"她这边"，不宣称他那边的天（`_wx_render` 已守这一条）。
_QWEATHER_KEY = (os.environ.get("QWEATHER_KEY") or "").strip()
_QWEATHER_LOC = "%s,%s" % (_LOC_LON, _LOC_LAT)          # 所在地（经度,纬度）
_QWEATHER_URL = ("https://devapi.qweather.com/v7/weather/now?location=%s&key=%s"
                 % (_QWEATHER_LOC, _QWEATHER_KEY))
# 中国天气网·所在地站实况（areaid 由 d4 geong 按坐标反查；官方观测站，非模式插值）
_CMA_URL = "http://d1.weather.com.cn/sk_2d/%s.html" % _LOC_AREAID
_OPENMETEO_URL = ("https://api.open-meteo.com/v1/forecast"
                  "?latitude=%s&longitude=%s"
                  "&current=temperature_2m,weather_code,is_day,visibility&timezone=Asia%%2FShanghai"
                  % (_LOC_LAT, _LOC_LON))

# WMO weather_code → 中文（Open-Meteo 用 WMO 4677 码表）
_WMO_T = {
    0: "晴", 1: "大部晴", 2: "多云", 3: "阴",
    45: "雾", 48: "冻雾",
    51: "零星毛毛雨", 53: "毛毛雨", 55: "浓毛毛雨",
    56: "冻毛毛雨", 57: "强冻毛毛雨",
    61: "小雨", 63: "中雨", 65: "大雨",
    66: "冻雨", 67: "强冻雨",
    71: "小雪", 73: "中雪", 75: "大雪", 77: "米雪",
    80: "阵雨", 81: "强阵雨", 82: "暴雨",
    85: "阵雪", 86: "强阵雪",
    95: "雷阵雨", 96: "雷阵雨伴冰雹", 99: "强雷阵雨伴冰雹",
}

_WEATHER_CACHE = Path(BASE_DIR) / "memories" / "weather_cache.json"

_WEATHER_T = {  # wttr.in lang=zh 的天气码映射(兜底, 返回即用优先)
    "Sunny": "晴", "Clear": "晴", "Partly cloudy": "多云", "Overcast": "阴",
    "Mist": "薄雾", "Fog": "雾", "Light rain": "小雨", "Moderate rain": "中雨",
    "Heavy rain": "大雨", "Light rain shower": "阵雨", "Moderate or heavy rain shower": "强阵雨",
    "Thundery outbreaks possible": "雷阵雨", "Patchy rain possible": "局部有雨",
    "Patchy rain nearby": "附近有雨", "Light drizzle": "毛毛雨", "Cloudy": "多云",
    "Freezing fog": "冻雾", "Patchy light rain": "零星小雨", "Patchy light rain with thunder": "雷阵雨",
    "Moderate or heavy rain with thunder": "雷暴雨", "Light freezing rain": "冻雨",
    "Heavy freezing drizzle": "强冻毛毛雨", "Blowing snow": "吹雪", "Blizzard": "暴风雪",
    "Light snow": "小雪", "Moderate snow": "中雪", "Heavy snow": "大雪",
    "Patchy light snow": "零星小雪", "Light snow showers": "阵雪", "Moderate or heavy snow showers": "强阵雪",
    "Sleet": "雨夹雪", "Light sleet": "小雨夹雪", "Moderate or heavy sleet": "强雨夹雪",
    "Partly Cloudy": "多云", "Patchy light drizzle": "零星毛毛雨",
    "Smoky haze": "霾", "Haze": "霾", "Smoke": "烟霾",
}

_WEATHER_TTL_H = 5          # 5 小时内算「此刻」（2026-10-21 定稿）
_WEATHER_HARD_TTL_H = 24    # 超过一天：不再注入，宁可不说

def _wx_core(desc) -> str:
    """天气码 → 抬头能看到的感知（不是气象站读数）。"""
    d = str(desc or "")
    if "雷" in d:
        return "外头在打雷"
    if "雨" in d:
        # 2026-10-21：「附近有雨 / 局部有雨」= 她那儿未必在下（wttr 的 Patchy 码）。
        # 原实现一律渲染成「外头在下雨」⇒ 把「远处有雨」说成「我这儿正下」，是「天天雨」的来源之一。
        if any(k in d for k in ("附近", "局部")):
            return "外头阴着，远处像是有雨"
        if any(k in d for k in ("大", "强")):
            return "外头雨不小"
        if any(k in d for k in ("小", "零星", "毛毛", "阵")):
            return "外头下着小雨"
        return "外头在下雨"
    if "雪" in d:
        return "外头飘着雪"
    if "雾" in d:
        return "外头雾蒙蒙的"
    if "霾" in d or "烟" in d:
        return "天灰蒙蒙的，像蒙了层灰"
    if "晴" in d:
        return "外头亮得晃眼，晒"
    if "阴" in d:
        return "天阴着"
    if "云" in d:
        return "天上有云"
    return "天色一般"

def _wx_warm(temp) -> str:
    """温度 → 体感词（她不知道读数，只觉得冷暖）。"""
    try:
        t = float(temp)
    except Exception:
        return ""
    if t >= 30:
        return "有点闷热"
    if t >= 26:
        return "暖和"
    if t >= 20:
        return ""
    if t >= 12:
        return "有点凉"
    return "冷"

# 天气口径硬约束（2026-11-13 修 A7）。三处天气注记（回复线 / 主动线 / 续话线）共用同一句，
# 免得三份措辞各写一遍又走样。
# 起因：11-13 实测她在「外头阴着，远处像是有雨」的天色下说成「雨落得密」，还经状态帧盖章固化。
# 注记只描述她抬头能看到的，不授权她升级成事实。
WX_HARD_RULE = ("- 上面只写「远处像是有雨／阴着」时，就是**你这边还没淋到**：不许说成正在下雨、"
                "也不许说「雨落得密／下起来了」；只有写「在下雨／下着小雨」才是在下。"
                "别把「远处有雨」升级成「我这儿在下」。")

# 2026-12-02（天气从「语气参考」升「窗外实况」）：
#   起因：实测第 1 轮注记写「霾」，她张口就是「阳台外头猎户座那三颗腰带星看得清清楚楚」。
#   天气是抬头就能看见的东西，不该由她另编一个相反的天色；也不必报（报数像念仪表）。
#   能见度由数据推导一句她自己的感知（看不看得着星/远处糊不糊），不写读数。
WX_FACT_RULE = ("- 这一段是你窗外此刻的实况（不是建议）：不用主动报天气，但你嘴里说到的天色得跟它一致；"
                "注记说霾／阴／雨／雪，就不许说成星星清楚、大太阳、天透亮。")

def _wx_vis_km(vis):
    """能见度 → 公里数（支持 '3km' / '3' / '10' 这类）；拿不到返回 None。"""
    if vis is None:
        return None
    m = re.match(r"\s*(\d+(?:\.\d+)?)", str(vis))
    if not m:
        return None
    try:
        return float(m.group(1))
    except Exception:
        return None

def _wx_star_line(desc, vis, now) -> str:
    """她能看见的一句感知：夜里星透不透 / 白天远处糊不糊。只在信息够时给，拿不准就不说。"""
    if now is None:
        return ""
    d = str(desc or "")
    v = _wx_vis_km(vis)
    h = now.hour
    if 6 <= h < 19:
        if v is not None and v < 5:
            return "远处糊着，看不了多远"
        if any(k in d for k in ("霾", "雾", "雨", "雪")):
            return "远处看不透"
        return ""
    if any(k in d for k in ("雨", "雪", "雾", "霾")):
        return "夜里天不透，星看不着"
    if v is not None and v < 10:
        return "夜里天不透，星看不着"
    if "晴" in d:
        return "夜里天透，星看得清"
    return ""

def _wx_render(desc, temp, mode="now", vis=None, now=None) -> str:
    """mode=now(具体) / stale(几小时前，降精度)。都只说「你自己抬头看到的」。
    2026-11-01 改：去掉「℃ 上下」精确读数；去掉「以今日天气事实为准」等长说明——
    此刻注记只描述当下，一句带过，别给模型可念的长句。"""
    core = _wx_core(desc)
    warm = _wx_warm(temp)
    body = core + ("，" + warm if warm else "")
    if mode == "stale":
        return "- 几小时前看：" + body + "。现在未必还是——别当此刻说，只能含糊带一句。"
    star = _wx_star_line(desc, vis, now)
    if star:
        body += "，" + star
    return "- " + body + "。"

def _wx_cache_dt(cache, now):
    """缓存时间：优先 ts；旧格式（day+hour）回推；都推不出 → None（视为过期）。"""
    ts = cache.get("ts")
    if ts:
        try:
            return datetime.fromisoformat(str(ts))
        except Exception:
            return None
    day, hour = cache.get("day"), cache.get("hour")
    if isinstance(day, str) and isinstance(hour, int):
        try:
            return datetime.strptime(day, "%Y-%m-%d").replace(hour=hour)
        except Exception:
            return None
    return None

def _wx_from_cache(cache, now):
    """缓存 → (文本, 档位)。档位: now / stale / none。"""
    if not cache:
        return "", "none"
    dt = _wx_cache_dt(cache, now)
    if dt is None:
        return "", "none"
    age_h = (now - dt).total_seconds() / 3600.0
    if age_h < 0:
        age_h = 0.0
    desc = cache.get("desc")
    temp = cache.get("temp")
    vis = cache.get("vis")
    if desc:
        if age_h <= _WEATHER_TTL_H:
            return _wx_render(desc, temp, "now", vis=vis, now=now), "now"
        if age_h <= _WEATHER_HARD_TTL_H:
            return _wx_render(desc, temp, "stale", vis=vis), "stale"
        return "", "none"
    # 旧格式只有渲染后的 text：只能按档位决定给不给，给的时候原样用
    text = str(cache.get("text") or "")
    if text in ("", "SKIP"):
        return "", "none"
    if age_h <= _WEATHER_TTL_H:
        return "- " + text + "。这是你所在" + _LOC_NAME + "的天色，不是他那边的。", "now"
    if age_h <= _WEATHER_HARD_TTL_H:
        return "- 几小时前看：" + text + "。现在未必还是——别当此刻说，只能含糊带一句。", "stale"
    return "", "none"

# ── 今日降水兜底（观测快照 → 「今天下没下过雨」）────────────────────────
# 2026-11-01 新增（治「单点此刻被当全天」）：weather_cache 从覆盖式单条改为
# 「单条(供此刻) + snaps 当日观测快照(供今日事实)」双写。快照只增不改，跨天保留最近 3 天。
# 只在「今天下过雨、此刻已停」时返回一句括号背景，其余零注入——天气只是环境的一角，不占权重。

def _wx_snapshot(cache, now, desc_raw, desc, temp):
    """抓取成功后把观测快照 append 进当日 snap 列表（只增不改；保留最近 3 天）。"""
    day = f"{now:%Y-%m-%d}"
    snaps = cache.get("snaps") or {}
    if not isinstance(snaps, dict):
        snaps = {}
    lst = snaps.get(day) or []
    if not isinstance(lst, list):
        lst = []
    lst.append({"ts": now.isoformat(timespec="seconds"),
                "desc_raw": desc_raw, "desc": desc, "temp": temp})
    snaps[day] = lst
    days = sorted(snaps.keys())
    if len(days) > 3:
        for old in days[:-3]:
            snaps.pop(old, None)
    cache["snaps"] = snaps

def _wx_seg_word(iso) -> str:
    """时刻 → 时段词（她心里只有早晚，不报几点几分）。"""
    try:
        h = datetime.fromisoformat(iso).hour
    except Exception:
        return ""
    if h < 6:
        return "凌晨"
    if h < 9:
        return "早上"
    if h < 12:
        return "上午"
    if h < 14:
        return "中午"
    if h < 17:
        return "下午"
    if h < 19:
        return "傍晚"
    if h < 23:
        return "晚上"
    return "夜里"

def _wx_is_rain_here(desc) -> bool:
    """是否她这儿真在下/下过雨（排除「附近/局部」这类远处有雨的 patchy 码）。"""
    d = str(desc or "")
    return "雨" in d and not any(k in d for k in ("附近", "局部"))

def get_today_facts_note(now=None) -> str:
    """今日降水兜底（防「此刻没下 → 以为今天没下」）。
    只在「今天下过雨、此刻已停」时返回一句括号背景；其余（没下过 / 正在下）返回 ''，零注入。
    数据来自当日观测快照（代码生成，非模型写）。"""
    now = now or datetime.now()
    day = f"{now:%Y-%m-%d}"
    try:
        cache = {}
        if _WEATHER_CACHE.exists():
            cache = json.loads(_WEATHER_CACHE.read_text(encoding="utf-8"))
    except Exception:
        cache = {}
    snaps = cache.get("snaps") or {}
    if not isinstance(snaps, dict):
        snaps = {}
    lst = snaps.get(day) or []
    if not isinstance(lst, list) or not lst:
        return ""
    # 相邻同 desc 压缩成「起-止」段
    segs = []  # [(desc, first_ts, last_ts)]
    for s in lst:
        desc = str(s.get("desc") or s.get("desc_raw") or "").strip()
        ts = str(s.get("ts") or "")
        if not desc:
            continue
        if segs and segs[-1][0] == desc:
            segs[-1] = (desc, segs[-1][1], ts)
        else:
            segs.append((desc, ts, ts))
    if not segs:
        return ""
    rained = any(_wx_is_rain_here(d) for (d, _, _) in segs)
    raining_now = _wx_is_rain_here(segs[-1][0])
    if not rained or raining_now:
        return ""
    first = next((d, t0) for (d, t0, _) in segs if _wx_is_rain_here(d))
    kind, t0 = first
    return f"- （今天{_wx_seg_word(t0)}下过{kind}，现在停了。）"

def _fetch_cma():
    """中国天气网·所在地站实况（首选：官方观测站，含霾/阴/雨等天色）。返回 (desc_raw, desc, temp, src)。"""
    req = urllib.request.Request(_CMA_URL, headers={
        "User-Agent": "Mozilla/5.0", "Referer": "http://www.weather.com.cn/"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        raw = resp.read().decode("utf-8", "replace")
    i, j = raw.find("{"), raw.rfind("}")
    if i < 0 or j <= i:
        raise RuntimeError("cma no json")
    d = json.loads(raw[i:j + 1])
    desc = str(d.get("weather") or "").strip()
    temp = d.get("temp", "?")
    if not desc:
        raise RuntimeError("cma empty weather")
    # 中国天气网的能见度字段叫 njd（如 "3km"）；别的源可能叫 visibility，一并兼容
    vis = d.get("njd") or d.get("visibility")
    return desc, desc, temp, "cma", vis

def _fetch_qweather():
    """和风天气·实时（有 key 时首选）。返回 (desc_raw, desc, temp, src)。"""
    if not _QWEATHER_KEY:
        raise RuntimeError("no QWEATHER_KEY")
    req = urllib.request.Request(_QWEATHER_URL, headers={"User-Agent": "curl/8"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        d = json.loads(resp.read().decode("utf-8"))
    if str(d.get("code")) != "200":
        raise RuntimeError("qweather code=%s" % d.get("code"))
    now = d.get("now") or {}
    desc = str(now.get("text") or "").strip()
    temp = now.get("temp", "?")
    if not desc:
        raise RuntimeError("qweather empty desc")
    return desc, desc, temp, "qweather", now.get("vis")

def _fetch_openmeteo():
    """Open-Meteo·当前（无 key，坐标精确到所在地）。返回 (desc_raw, desc, temp, src)。"""
    req = urllib.request.Request(_OPENMETEO_URL, headers={"User-Agent": "curl/8"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        d = json.loads(resp.read().decode("utf-8"))
    cur = d.get("current") or {}
    code = cur.get("weather_code")
    if code is None:
        raise RuntimeError("open-meteo no weather_code")
    desc = _WMO_T.get(int(code), "未知")
    temp = cur.get("temperature_2m", "?")
    vis_m = cur.get("visibility")
    vis = None
    try:
        if vis_m is not None and vis_m != "":
            vis = "%.0fkm" % (float(vis_m) / 1000.0)
    except Exception:
        vis = None
    return desc, desc, temp, "open-meteo", vis

def _fetch_wttr():
    """wttr.in·兜底（免费无 key；模型插值，精度最差）。返回 (desc_raw, desc, temp, src)。"""
    req = urllib.request.Request(_WEATHER_URL, headers={"User-Agent": "curl/8"})
    with urllib.request.urlopen(req, timeout=8) as resp:
        d = json.loads(resp.read().decode("utf-8"))
    c = (d.get("current_condition") or [{}])[0]
    desc_raw = ((c.get("weatherDesc") or [{}])[0].get("value", "") or "").strip()
    desc = _WEATHER_T.get(desc_raw, desc_raw or "未知")
    temp = c.get("temp_C", "?")
    return desc_raw, desc, temp, "wttr", c.get("visibility")

def _fetch_weather():
    """按优先级试源：中国天气网实况 → 和风（有 key）→ Open-Meteo → wttr.in。全失败才抛。"""
    errs = []
    for fn in (_fetch_cma, _fetch_qweather, _fetch_openmeteo, _fetch_wttr):
        try:
            return fn()
        except Exception as e:
            errs.append("%s:%s" % (fn.__name__.replace("_fetch_", ""), e))
    raise RuntimeError("all weather sources failed: " + " | ".join(errs))

def get_weather_note(now=None, force=False, allow_fetch=True) -> str:
    """所在地实时天气 → 一行**她能感知到的天色**；读取时判新鲜度（2026-10-21）。

    三档（治「她那边总在下雨」）：
      · 5 小时内  → 具体：「外头在下雨，19℃ 上下，有点凉」
      · 5~24 小时 → 降精度：「几小时前看：…，现在未必还是，只能含糊带一句」
      · 超过 24h / 旧缓存推不出时间 → 返回 ''（宁可不说，不拿旧雨况顶此刻）

    allow_fetch=False 时**只读缓存绝不发起网络请求**——消息回复路径必须用 False，
    否则缓存过期时用户消息会白等最多 8 秒（真 bug，2026-09-09 修）。抓取交给后台线程。
    """
    now = now or datetime.now()
    try:
        cache = {}
        if _WEATHER_CACHE.exists():
            cache = json.loads(_WEATHER_CACHE.read_text(encoding="utf-8"))
    except Exception:
        cache = {}
    try:
        wx, tier = _wx_from_cache(cache, now)
        if tier == "now" and not force:
            return wx
        if not allow_fetch:
            # 只读模式：不抓。新鲜 → 用；过期 → 降精度那句；太旧 → 空。
            # （2026-10-21 修：原实现「返回任何旧缓存」，判不出日期 ⇒ 旧雨况被当此刻永久注入）
            return wx
        if tier == "stale" and not force:
            return wx
        # 抓取（8s 超时，失败标 SKIP 防每轮重试刷屏）；按源优先级取，全失败才进 except
        desc_raw, desc, temp, _src, _vis = _fetch_weather()
        cache.update({
            "day": f"{now:%Y-%m-%d}",
            "hour": now.hour,
            "ts": now.isoformat(timespec="seconds"),
            "desc": desc,
            "temp": temp,
            "vis": _vis,
            "text": "%s %s %s℃" % (_LOC_NAME, desc, temp),
            "src": _src,
        })
        _wx_snapshot(cache, now, desc_raw, desc, temp)
        _WEATHER_CACHE.parent.mkdir(parents=True, exist_ok=True)
        _atomic_write(_WEATHER_CACHE, json.dumps(cache, ensure_ascii=False))
        log.info("[天气] 抓取成功 src=%s desc_raw=%s → desc=%s temp=%s vis=%s（已 append 今日快照）",
                 _src, desc_raw, desc, temp, _vis)
        return _wx_render(desc, temp, "now", vis=_vis, now=now)
    except Exception as e:
        try:
            # 2026-10-21：必须同时清掉 desc/temp。原实现只更新 ts，
            # 于是「昨天抓到的下雨 + 刚才失败的 ts」会被读成「此刻正在下雨」——
            # 比修复前更糟（旧雨况被贴上了新鲜时间戳）。
            cache.update({"day": f"{now:%Y-%m-%d}", "hour": now.hour,
                          "ts": now.isoformat(timespec="seconds"), "text": "SKIP",
                          "desc": "", "temp": ""})
            _WEATHER_CACHE.parent.mkdir(parents=True, exist_ok=True)
            _atomic_write(_WEATHER_CACHE, json.dumps(cache, ensure_ascii=False))
        except Exception:
            log.warning("[get_weather_note] 静默异常（原 except: pass）", exc_info=True)
        return ""

def weather_sig(now=None) -> dict:
    """此刻实况的极简字段（新鲜才给）；拿不到返回 {}。给「分档注入」判定用（2026-12-02）。"""
    now = now or datetime.now()
    try:
        if not _WEATHER_CACHE.exists():
            return {}
        cache = json.loads(_WEATHER_CACHE.read_text(encoding="utf-8"))
        wx, tier = _wx_from_cache(cache, now)
        if not wx:
            return {}
        dt = _wx_cache_dt(cache, now)
        return {"desc": str(cache.get("desc") or ""), "temp": cache.get("temp") or "",
                "ts": dt.isoformat(timespec="seconds") if dt else "", "tier": tier}
    except Exception:
        return {}

def calendar_brief(now=None) -> str:
    """日历压到一行：只给日期与星期。农历/节气/节日留给 calendar_near_event 判命中后展开。
    2026-12-03：07:07 那轮她把「今天周四」搬成台词 ⇒ 常驻不再给整块日历。"""
    now = now or datetime.now()
    return "- 今天：%s %s" % (now.strftime("%m-%d"), _WEEKDAY_CN[now.weekday()])


def calendar_near_event(now=None, days=3) -> bool:
    """今天或未来 days 天内有没有节日/节气（有才值得展开整块）。"""
    now = now or datetime.now()
    today = now.date()
    try:
        _, t_today = _cal_day(today)
        if t_today or _cal_fest_at(today):
            return True
        for k in range(1, days + 1):
            d = today + timedelta(days=k)
            _, t = _cal_day(d)
            if t or _cal_fest_at(d):
                return True
    except Exception:
        return True          # 算不出来就按「有」处理：宁可多给，不可让日子错
    return False


def refresh_weather_bg():
    """后台线程刷新天气缓存（不阻塞主循环/消息回复）。"""
    def _run():
        try:
            get_weather_note(datetime.now(), force=True, allow_fetch=True)
        except Exception:
            log.warning("[_run] 静默异常（原 except: pass）", exc_info=True)
    try:
        threading.Thread(target=_run, daemon=True).start()
    except Exception:
        log.warning("[refresh_weather_bg] 静默异常（原 except: pass）", exc_info=True)

# ⚠️ 2026-10-18 搬迁修正：原来用 Path(__file__).parent 推导，搬到 xlib/ 后会指向
#    xlib\important_dates.json。必须用 BASE_DIR（api_brain 目录）。
IMPORTANT_DATES_FILE = BASE_DIR / "important_dates.json"

IMPORTANT_DATES_WINDOW = 7

_WEEKDAY_CN = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")

def load_important_dates() -> list:
    """读同目录 important_dates.json。失败=静默返回 []（数据文件坏了也绝不挡住回复）。"""
    try:
        raw = json.loads(IMPORTANT_DATES_FILE.read_text(encoding="utf-8"))
        out = []
        for x in (raw.get("dates") or []):
            md = str(x.get("md") or "").strip()
            if not re.match(r"^\d{2}-\d{2}$", md):
                continue
            try:
                datetime(2024, int(md[:2]), int(md[3:]))     # 合法性校验（2-30 之类直接丢）
            except Exception:
                continue
            out.append({"md": md, "name": str(x.get("name") or "").strip(),
                        "note": str(x.get("note") or "").strip(),
                        "who": str(x.get("who") or "").strip(),
                        "since": x.get("since")})
        return out
    except FileNotFoundError:
        return []                      # 可选文件未创建属正常态，不刷告警
    except Exception as e:
        log.warning(f"[重要日子] 读取失败（已忽略）: {e}")
        return []

def pick_important_date(dates, now, days=None):
    """未来 0~days 天里【最近的一条】；返回 (条目, 天数)。每年重复：今年已过就顺延明年。"""
    if not dates:
        return None, None
    days = IMPORTANT_DATES_WINDOW if days is None else int(days)
    best, best_d = None, None
    for x in dates:
        mm, dd = int(x["md"][:2]), int(x["md"][3:])
        try:
            tgt = now.replace(month=mm, day=dd, hour=0, minute=0, second=0, microsecond=0)
        except ValueError:
            continue
        if tgt.date() < now.date():
            try:
                tgt = tgt.replace(year=now.year + 1)
            except ValueError:
                continue
        d = (tgt.date() - now.date()).days
        if 0 <= d <= days and (best_d is None or d < best_d):
            best, best_d = x, d
    return best, best_d

def important_date_note(now=None, dates=None) -> str:
    """重要日子 → 一行注入文本；不在窗口内返回 ''（绝大多数轮次零增量）。"""
    now = now or datetime.now()
    days = IMPORTANT_DATES_WINDOW
    try:
        _raw = json.loads(IMPORTANT_DATES_FILE.read_text(encoding="utf-8"))
        if _raw.get("window_days"):
            days = int(_raw["window_days"])
    except FileNotFoundError:
        pass
    except Exception:
        log.warning("[important_date_note] 读取 window_days 失败（已忽略）")
    x, d = pick_important_date(load_important_dates() if dates is None else dates, now, days)
    if not x:
        return ""
    tgt = (now + timedelta(days=d)).date()
    when = "就是今天" if d == 0 else ("明天" if d == 1 else ("后天" if d == 2 else f"还有 {d} 天"))
    seg = f"{when}（{tgt.month:02d}-{tgt.day:02d} {_WEEKDAY_CN[tgt.weekday()]}）是{x['name']}"
    if x.get("since"):
        try:
            n = tgt.year - int(x["since"])
            if n >= 1 and "纪念" in x["name"]:
                seg += f"，第 {n} 年"
        except Exception:
            log.warning("[important_date_note] 静默异常（原 except: pass）", exc_info=True)
    if x.get("note"):
        seg += f" —— {x['note']}"
    return f"- 重要日子：{seg}"

_CAL_MEMO = {}

_CAL_FEST_KEEP = ("元旦", "春节", "元宵节", "情人节", "妇女节", "清明节", "劳动节",
                  "端午节", "七夕", "中元节", "中秋节", "国庆节", "重阳节", "腊八节",
                  "小年", "除夕", "寒衣节", "平安夜", "圣诞节", "母亲节", "父亲节",
                  "儿童节", "教师节", "愚人节")

_CAL_PREV_DAYS = 15

_CAL_NEXT_DAYS = 25

def _cal_day(d):
    """某天 → (节日名列表(已过滤), 节气名)。"""
    import cnlunar
    x = cnlunar.Lunar(datetime(d.year, d.month, d.day, 12, 0))
    raw_f = " ".join(str(z or "") for z in (x.get_legalHolidays(),
                                            x.get_otherLunarHolidays(),
                                            x.get_otherHolidays()))
    fests = [f for f in _CAL_FEST_KEEP if f in raw_f]
    term = str(x.todaySolarTerms or "")
    if term in ("无",):
        term = ""
    return fests, term

def _cal_fest_at(d):
    """某天的节日（含特判：次日是春节 ⇒ 今天是除夕；cnlunar 不报除夕）"""
    fests, _ = _cal_day(d)
    try:
        nf, _ = _cal_day(d + timedelta(days=1))
        if "春节" in nf and "除夕" not in fests:
            fests = fests + ["除夕"]
    except Exception:
        log.warning("[_cal_fest_at] 静默异常（原 except: pass）", exc_info=True)
    return fests

def get_calendar_note(now=None):
    """农历 + 节气 + 前后最近节日 → 三四行中文注记（进程内按天记忆；缺库/异常静默 ''）"""
    now = now or datetime.now()
    today = now.date()
    key = today.isoformat()
    if key in _CAL_MEMO:
        return _CAL_MEMO[key]
    note = ""
    try:
        import cnlunar
        x = cnlunar.Lunar(datetime(today.year, today.month, today.day, 12, 0))
        mon = str(x.lunarMonthCn or "").replace("大", "").replace("小", "")
        daycn = str(x.lunarDayCn or "")
        leap = "（闰月）" if getattr(x, "isLunarLeapMonth", False) else ""
        out = ["- 农历：%s%s%s" % (mon, daycn, leap)]
        _, t_today = _cal_day(today)
        f_today = _cal_fest_at(today)
        if f_today:
            out.append("- 今天就是：%s" % "、".join(dict.fromkeys(f_today)))
        if t_today:
            out.append("- 今天节气：%s" % t_today)
        for k in range(1, _CAL_PREV_DAYS + 1):
            d = today - timedelta(days=k)
            f = _cal_fest_at(d)
            if f:
                out.append("- 上一个节日：%s（%s，已过 %d 天）" % (f[0], d.strftime("%m-%d"), k))
                break
        for k in range(1, _CAL_NEXT_DAYS + 1):
            d = today + timedelta(days=k)
            f = _cal_fest_at(d)
            if f:
                out.append("- 下一个节日：%s（%s，还有 %d 天）" % (f[0], d.strftime("%m-%d"), k))
                break
        segs = []
        for k in range(1, 22):
            d = today - timedelta(days=k)
            _, t = _cal_day(d)
            if t:
                segs.append("%s %s（已过 %d 天）" % (t, d.strftime("%m-%d"), k))
                break
        for k in range(1, 22):
            d = today + timedelta(days=k)
            _, t = _cal_day(d)
            if t:
                segs.append("下一个 %s（%s，还有 %d 天）" % (t, d.strftime("%m-%d"), k))
                break
        if segs:
            out.append("- 节气：" + "；".join(segs))
        note = "\n".join(out)
    except Exception as e:
        try:
            log.warning("[日历] 注记生成失败（本轮跳过）: %s", e)
        except Exception:
            log.warning("[get_calendar_note] 静默异常（原 except: pass）", exc_info=True)
        note = ""
    _CAL_MEMO.clear()
    _CAL_MEMO[key] = note
    return note
