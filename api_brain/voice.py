# -*- coding: utf-8 -*-
"""voice —— 语音闸门（掷骰决定整轮语音/文字）+ 剥台词 + TTS 合成。

2026-10-18 从 `brain.py` 拆出（brain 拆分 · 批次 10）。语音侧改造完工后拆的。

15 个定义、246 行，**出边只有 1 个**：`read_ui_mode`（取当前世界权重）。
那一处用**函数内延迟 import** 解决 —— `from brain import read_ui_mode` 在调用时才执行，
既不产生模块级循环，又能被测试的 `brain.read_ui_mode = fake` 打到。

⛔ 边界：本模块只决定「这轮发不发语音」并调 tts_server 合成，不发送、不碰 QQ/桥文件。
⚠️ brain.py 用 `from voice import ...` 重新导出，测试靠 `brain.xxx = fake` 打桩。
"""
import json
import os
import subprocess
import time
import urllib.request
from datetime import datetime
from pathlib import Path

import random
import re

from state_frame import load_state_frame
from xlib.common import BASE_DIR, log
from xlib.outbound import sanitize_face_cq, strip_official_face_tags


VOICE_SCENE_BLOCK_KEYWORDS = ("教室", "图书馆", "上课", "开会", "会议室", "晚自习", "演讲", "面试")

VOICE_SCENE_HIGH_KEYWORDS = ("床上", "被窝", "山里", "溪边", "后山", "河", "田", "院", "散步", "刚醒", "自家", "房间")

def voice_gate_scene_weight(scene_text: str) -> float:
    """w_scene：命中高权关键词 → 1.5；否则默认 1.0（公共场合由硬拦处理，不在本层）。"""
    t = str(scene_text or "")
    for kw in VOICE_SCENE_HIGH_KEYWORDS:
        if kw in t:
            return 1.5
    return 1.0

def voice_gate_time_weight(now=None) -> float:
    """w_time：23:00~01:00 / 06:00~08:00 → 1.3；其余 1.0（设计 §2.3）。"""
    try:
        h = (now or datetime.now()).hour
    except Exception:
        return 1.0
    if h >= 23 or h < 1 or (6 <= h < 8):
        return 1.3
    return 1.0

def voice_gate(*, enabled: bool, scene_text: str, want_voice: bool = False,
               base: float = 0.25, clamp_lo: float = 0.02, clamp_hi: float = 0.85,
               now=None, rnd=None, force: bool = False, world_weight: float = 1.0):
    """语音闸门纯函数。返回 (allow: bool, reason: str, p: float)。

    硬拦（任一命中 → 直接 False，不掷骰）：
      ① 总开关关        → reason 'disabled'
      ② 场合禁声        → reason 'scene:<命中词>'
    硬放行：
      ③ 用户想听声音(want_voice=True，模型判定) → reason 'want_voice'（直接放行，不掷骰）
    软权重（设计 §2.2，受限乘数 + 两端 clamp，绝不裸连乘）：
      P = clamp(base × w_scene × w_time × world_weight, clamp_lo, clamp_hi)
      放行 ⇔ random() < P   （force=True 时跳过掷骰直接放行，供"强制放行一次"调试用）

    ⚠️ 本函数**不读写任何全局/文件**（纯函数）—— 落盘计数由调用方负责。
    """
    if not enabled:
        return (False, "disabled", 0.0)
    # ① 场合硬拦
    st = str(scene_text or "")
    for kw in VOICE_SCENE_BLOCK_KEYWORDS:
        if kw in st:
            return (False, "scene:%s" % kw, 0.0)
    # ② 用户想听声音：硬放行（模型判定，命中直接发语音）
    if want_voice:
        return (True, "want_voice", 1.0)
    # ③ 软权重连乘 + 两端 clamp
    p = float(base)
    p *= voice_gate_scene_weight(scene_text)
    p *= voice_gate_time_weight(now)
    p *= float(world_weight)
    p = max(float(clamp_lo), min(float(clamp_hi), p))
    if force:
        return (True, "force", p)
    r = rnd.random() if rnd is not None else random.random()
    if r < p:
        return (True, "roll:%.3f<%.3f" % (r, p), p)
    return (False, "roll:%.3f>=%.3f" % (r, p), p)

def voice_gate_cfg(cfg) -> dict:
    """语音闸门配置（brain_config.voice）。缺省 enabled=False（fail-safe：没配就等于关）。"""
    v = (cfg or {}).get("voice") or {}
    ej = v.get("emotion_judge") if isinstance(v.get("emotion_judge"), dict) else {}
    try:
        ej_timeout = float(ej.get("timeout_seconds", 5))
    except (TypeError, ValueError):
        ej_timeout = 5.0
    if ej_timeout <= 0:
        ej_timeout = 5.0
    return {
        "enabled": bool(v.get("enabled", False)),
        "base": float(v.get("base", 0.25)),
        "clamp_lo": float(v.get("clamp_lo", 0.02)),
        "clamp_hi": float(v.get("clamp_hi", 0.85)),
        "tts_url": str(v.get("tts_url", "http://127.0.0.1:28123/tts")),
        "tts_timeout_seconds": float(v.get("tts_timeout_seconds", 60)),
        "state_file": str(v.get("state_file", "voice_state.json")),
        "world_weights": {
            "online": float(v.get("world_weight_online", 1.0)),
            "sim_face": float(v.get("world_weight_sim_face", 1.0)),
            "sim_phone": float(v.get("world_weight_sim_phone", 1.0)),
        },
        # 放行后独立判语气锚点的配置（brain.judge_emotion / emotion_fallback_anchor 读这里）
        "emotion_judge": {
            "enabled": bool(ej.get("enabled", True)),
            "timeout_seconds": ej_timeout,
            "fallback_anchor": str(ej.get("fallback_anchor") or "平淡").strip() or "平淡",
        },
    }

def _voice_state_path(cfg) -> Path:
    sf = voice_gate_cfg(cfg)["state_file"]
    p = Path(sf)
    return p if p.is_absolute() else (BASE_DIR / p)

def load_voice_state(cfg) -> dict:
    """读语音闸门运行态（上次语音时间 + 当日候选/放行/拦计数，供观测）。异常→空 dict。"""
    try:
        p = _voice_state_path(cfg)
        if p.exists():
            d = json.loads(p.read_text(encoding="utf-8"))
            if isinstance(d, dict):
                return d
    except Exception:
        log.warning("[load_voice_state] 静默异常（原 except: pass）", exc_info=True)
    return {}

def save_voice_state(cfg, state: dict):
    """原子写语音闸门运行态（tmp → replace）。失败不抛（闸门不该拖垮对话）。"""
    try:
        p = _voice_state_path(cfg)
        tmp = p.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(state, ensure_ascii=False, indent=1), encoding="utf-8")
        tmp.replace(p)
    except Exception as e:
        log.warning(f"[语音] 状态保存失败: {e}")

def _voice_scene_text(user_id=None, group_id=None) -> str:
    """取当前场合文本（状态帧「正在做」）供闸门判场合。取不到返回 ''。"""
    try:
        fr = load_state_frame(user_id, group_id)
        f = fr.get("frame") if isinstance(fr, dict) else None
        if isinstance(f, dict):
            return str(f.get("正在做") or "")
    except Exception:
        log.warning("[_voice_scene_text] 静默异常（原 except: pass）", exc_info=True)
    return ""

def voice_gate_decide(cfg, user_id=None, group_id=None, want_voice=False, force=False, rnd=None, world=None):
    """接线用包装：读配置 + 运行态 + 场合 + want_voice，调纯函数 voice_gate()，回写计数。
    返回 (allow, reason, p)。⚠️ 只写自己的 voice_state.json，绝不写聊天档案、绝不进 prompt。
    world：世界加权键（online/sim_face/sim_phone）；缺省 None ⇒ 用当前 mode，取不到权重则 1.0。"""
    vc = voice_gate_cfg(cfg)
    if world is not None:
        _world = str(world)
    else:
        from brain import read_ui_mode   # 延迟导入：voice ↔ brain 不留模块级循环
        _world = str(read_ui_mode(cfg))
    _w = float((vc.get("world_weights") or {}).get(_world, 1.0))
    voice_gate_decide._world = _world
    voice_gate_decide._w = _w
    st = load_voice_state(cfg)
    today = datetime.now().strftime("%Y-%m-%d")
    if st.get("day") != today:                      # 跨天重置当日计数
        st = {"day": today,
              "cand": 0, "allow": 0, "block_scene": 0, "block_disabled": 0, "roll_block": 0}
    st["cand"] = int(st.get("cand", 0)) + 1
    allow, reason, p = voice_gate(
        enabled=vc["enabled"], scene_text=_voice_scene_text(user_id, group_id),
        want_voice=bool(want_voice), base=vc["base"],
        clamp_lo=vc["clamp_lo"], clamp_hi=vc["clamp_hi"], force=force, rnd=rnd,
        world_weight=_w)
    if allow:
        st["allow"] = int(st.get("allow", 0)) + 1
    elif reason == "disabled":
        st["block_disabled"] = int(st.get("block_disabled", 0)) + 1
    elif reason.startswith("scene:"):
        st["block_scene"] = int(st.get("block_scene", 0)) + 1
    else:
        st["roll_block"] = int(st.get("roll_block", 0)) + 1
    save_voice_state(cfg, st)
    return (allow, reason, p)

def _strip_for_tts(text: str) -> str:
    """语音专用剥离：要念出来的话不带任何括号框内容。

    与文字侧 `strip_stage_parens` **解耦** —— 后者在 mode=="sim_face"（穿越线·面对面）是
    **故意保留**括号的（动作/神态给眼睛看）；语音是耳朵通道，先前直接复用按 mode 分流的口径
    ⇒ 把「（低头笑了笑）」念了出来（2026-10-14 生产日志实测，见 语音机制-讨论留档.md「技术必修：
    不得把括号动作／【】块／CQ 码念出来」）。

    口径：括号一律剥，**不留白名单**（「（发你了）」念出来也没有意义）。"""
    t = str(text or "")
    # 半角意念块 [图片：…] / [视频：…] 等 → 整段剥（语音不该念出框内容）
    t = re.sub(r"\[(图片|视频|音频|文件|照片)[:：][^\[\]]{1,200}\]", "", t)
    # 全角括号段：一律剥（不看白名单、长度上限放宽到 200）
    t = re.sub(r"（[^（）]{1,200}）", "", t)
    # 【…】意念块 / 旁白块
    t = re.sub(r"【[^】]*】", "", t)
    # 空壳与标点清理（与 strip_stage_parens 同口径）
    t = t.replace("（）", "").replace("( )", "").replace("（ ）", "")
    t = re.sub(r" {2,}", " ", t)
    t = re.sub(r"[，,]{2,}", lambda m: m.group(0)[-1], t)
    t = re.sub(r"[，,、]+$", "", t.strip())
    return t.strip()

def prepare_tts_text(text: str, mode: str = "online") -> str:
    """T3：剥台词后再送合成 —— 去 CQ（表情/图片码不念出来）+ 去括号动作/【】块。

    mode 参数保留**仅为兼容既有调用点**（handle_batch / 主动线各 1 处），**不参与括号判断**：
    语音恒用 `_strip_for_tts` 的「一律剥」口径，不随 sim_face 保留括号（原因见该函数注释）。"""
    t = strip_official_face_tags(sanitize_face_cq(str(text or "")))
    # sanitize_face_cq 会把白名单 face 重写成 [CQ:face,id=..]，合成前再统一剥净所有 CQ 段
    t = re.sub(r"\[CQ:[^\[\]]*\]", "", t)
    t = _strip_for_tts(t)
    t = re.sub(r"\s+", " ", t).strip()
    return t

def wsl_path_to_windows(p):
    """把 TTS 服务（WSL）返回的 /mnt/<盘>/… 路径换算成 Windows <盘>:\\… 。
    非 WSL 形态原样返回（幂等：已是 C:\\… 的动也不动）。"""
    try:
        s = str(p or "")
        if s.startswith("/mnt/") and len(s) > 6 and s[5].isalpha() and s[6] == "/":
            return s[5].upper() + ":\\" + s[7:].replace("/", "\\")
    except Exception:
        log.warning("[wsl_path_to_windows] 静默异常（原 except: pass）", exc_info=True)
    return p

def tts_synthesize(cfg, text: str, speed=None, anchor=None):
    """T4：调 tts_server 合成。成功返回 (True, wav_path, info)；**失败/服务不在返回 (False, None, err) —
    绝不抛异常**（调用方据此退回纯文字，保证整轮不失败）。

    注：服务在 WSL 里跑，返回的是 /mnt/c/… 形态路径；本函数统一换算成 Windows 形态，
    否则 Windows 侧 os.path.exists / [CQ:record,file=…] 都用不了（2026-10-09 实测）。

    F3（2026-10-11 回修）：TTS 随窗冷启动、模型加载约 68.5s，加载期端口已 bind 但尚未 serve，
    POST 会挂到超时 ⇒ 该轮白丢语音（闸门已放行）。① 合成前有界探活 /status 等就绪；
    ② 合成失败后短等重试一次（覆盖服务中途重启）。⛔ 不改闸门概率/参数，只在"放行之后"兑现语音。"""
    vc = voice_gate_cfg(cfg)
    url = vc["tts_url"]
    body = {"text": str(text or "")}
    if speed is not None:
        body["speed"] = float(speed)
    if anchor:
        body["anchor"] = str(anchor)       # 多锚点（2026-10-18）：名字不在服务端表里 ⇒ 服务端回落默认
    data = json.dumps(body, ensure_ascii=False).encode("utf-8")
    req = urllib.request.Request(url, data=data, method="POST",
                                headers={"Content-Type": "application/json; charset=utf-8"})

    def _synth_once():
        try:
            with urllib.request.urlopen(req, timeout=vc["tts_timeout_seconds"]) as resp:
                obj = json.loads(resp.read().decode("utf-8"))
            wav = obj.get("wav")
            if not wav:
                return (False, None, "no wav in response: %s" % str(obj)[:120])
            obj["wav_wsl"] = wav                  # 留原样便于排查（不改既有语义）
            wav_win = wsl_path_to_windows(wav)
            obj["wav"] = wav_win
            return (True, wav_win, obj)
        except Exception as e:
            return (False, None, repr(e))

    def _status_ready():
        """GET <tts_url 同源>/status（短超时 0.5s）：指纹命中 ⇒ 服务真就绪。
        与 sim 侧 _tts_alive 同判据、同超时：加载期端口在听但不应答 ⇒ 短超时即判未就绪。"""
        try:
            base = url.split("?", 1)[0]
            i = base.find("://")
            if i < 0:
                return False
            head, rest = base[:i + 3], base[i + 3:]
            host = rest.split("/", 1)[0]
            probe = urllib.request.Request(head + host + "/status", method="GET")
            with urllib.request.urlopen(probe, timeout=0.5) as r:
                obj = json.loads(r.read().decode("utf-8"))
            # state=="ok" 且 load 非空 ⇒ 模型装载完成（空 load 是加载期的半成品）
            return bool(obj.get("state") == "ok" and obj.get("load") and "stats" in obj)
        except Exception:
            return False

    # ① 合成前探活：未就绪则有界等待（冷启动加载 ~68.5s，留余量到 100s；超时仍走正常 POST 兜底）
    if not _status_ready():
        _deadline = time.time() + 100.0
        while time.time() < _deadline:
            if _status_ready():
                break
            time.sleep(2.0)
    ok, wav, info = _synth_once()
    if not ok:
        # ② 失败后短等重试一次（覆盖服务中途重启 / 探活与就绪的竞态）
        time.sleep(30.0)
        ok, wav, info = _synth_once()
    return (ok, wav, info)
