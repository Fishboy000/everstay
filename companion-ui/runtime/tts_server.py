#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""常驻 TTS 服务（阶段 3）

跑在 WSL2 的 conda `cosy` 环境（Windows 侧的 venv 是 torch+cpu，跑不了）。
模型只在启动时加载一次；/tts 串行（锁），/status 不占锁。

接口：
  POST /tts     {"text": "...", "speed": 1.0}  -> {"wav": "...", "duration": N, "rtf": N, ...}
  GET  /status  -> 模型/锚/采样/运行时长/失败计数
  POST /reload  -> 重读配置并重建（换权重/换锚后不用杀进程）

启动后自检 7 条见 _print_selfcheck()。

启动（Windows 侧一条命令拉起，别手敲）：
  wsl.exe bash -lc "source ~/miniconda3/etc/profile.d/conda.sh && conda activate cosy && \
      python /mnt/c/<项目>/companion-ui/runtime/tts_server.py"
"""
import argparse
import hashlib
import json
import os
import random
import sys
import threading
import time
import traceback
import uuid
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

CV_ROOT = "/mnt/d/FunCosyVoice3/CosyVoice"
HERE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_CFG = os.path.join(HERE, "tts_config.json")


def _bootstrap():
    """CosyVoice 的导入路径（与 微调/eval_exp6_53.py 同口径）"""
    for p in (CV_ROOT, os.path.join(CV_ROOT, "third_party", "Matcha-TTS")):
        if p not in sys.path:
            sys.path.insert(0, p if p == CV_ROOT else p)
    os.chdir(CV_ROOT)


_bootstrap()

import numpy as np                                            # noqa: E402
import torch                                                  # noqa: E402
import torchaudio                                             # noqa: E402
from cosyvoice.cli.cosyvoice import AutoModel                 # noqa: E402


# ---------------------------------------------------------------- 小工具
def md5_file(path):
    h = hashlib.md5()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def load_cfg(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def gpu_line():
    if not torch.cuda.is_available():
        return "CUDA 不可用"
    free, total = torch.cuda.mem_get_info()
    return "%s | free/total = %.0f/%.0f MiB" % (
        torch.cuda.get_device_name(0), free / 1048576, total / 1048576)


# ---------------------------------------------------------------- 引擎
class Engine:
    """持模型 + 锚 + 采样状态；/tts 走 lock 保证串行。"""

    def __init__(self, cfg, cfg_path):
        self.cfg = cfg
        self.cfg_path = cfg_path
        self.lock = threading.Lock()
        self.model = None
        self.load_report = {}
        self.anchor_echo = {}
        self.anchors_map = {}          # {锚点名: {spk_id, ref_wav, ref_text}}
        self.anchor_default = None     # 默认锚点名
        self.anchor_names = []         # 全部锚点名（按配置顺序）
        self.sampling_echo = {}
        self.started_at = time.time()
        self.stats = {"requests": 0, "ok": 0, "fail": 0,
                      "last_error": None, "last_rtf": None, "last_duration": None}

    # ---- 自检 ② 权重装载 ----
    def _load_ckpt(self):
        ckpt = self.cfg["engine"].get("ckpt")
        if not ckpt:
            return {"ckpt": None, "note": "未指定 ckpt —— 只用基座（zero-shot），链路照跑",
                    "missing": None, "unexpected": None, "loaded": False}
        if not os.path.exists(ckpt):
            raise RuntimeError("ckpt 不存在：%s" % ckpt)
        sd = torch.load(ckpt, map_location="cpu", weights_only=False)
        sd = {k: v for k, v in sd.items() if isinstance(v, torch.Tensor)}
        missing, unexpected = self.model.model.llm.load_state_dict(sd, strict=False)
        return {"ckpt": ckpt, "loaded": True, "tensors": len(sd),
                "missing": len(missing), "unexpected": len(unexpected),
                "missing_keys": list(missing)[:5], "unexpected_keys": list(unexpected)[:5]}

    # ---- 自检 ③ 音色锚（多锚点 · 带指纹，别动基座）----
    def _anchors_from_cfg(self):
        """把配置归一成 {名字: {spk_id, ref_wav, ref_text}}。

        兼容两种结构（2026-10-18 多锚点改造）：
          - 新：`anchors` 是字典（多个锚点，名字 → 锚点配置）
          - 旧：`anchor` 是单个对象（视为只有一个「平淡」）
        """
        cfg = self.cfg
        if isinstance(cfg.get("anchors"), dict) and cfg["anchors"]:
            return dict(cfg["anchors"])
        a = cfg.get("anchor")
        if isinstance(a, dict) and a:
            return {"平淡": a}
        raise RuntimeError("配置里既没有 anchors 也没有 anchor")

    def _anchor_cache_path(self, spk_id):
        """多锚点用 `spk_cache_dir/<spk_id>.pt`；没配就退回旧的单文件 spk_cache。"""
        d = self.cfg.get("spk_cache_dir")
        if d:
            return os.path.join(d, "%s.pt" % spk_id)
        return self.cfg["spk_cache"]

    def _ensure_one_anchor(self, name, a):
        spk_id = a["spk_id"]
        cache = self._anchor_cache_path(spk_id)
        want = {"ref_wav_md5": md5_file(a["ref_wav"]), "ref_text": a["ref_text"]}
        src = None
        if os.path.exists(cache):
            try:
                blob = torch.load(cache, map_location="cpu", weights_only=False)
                meta = blob.get("_meta", {})
                if (meta.get("ref_wav_md5") == want["ref_wav_md5"]
                        and meta.get("ref_text") == want["ref_text"]):
                    self.model.frontend.spk2info[spk_id] = blob["anchor"]
                    src = "cache(指纹一致)"
                    want = meta
                else:
                    src = "rebuilt(指纹不一致)"
            except Exception as e:
                src = "rebuilt(缓存读不出: %r)" % e
        else:
            src = "rebuilt(缓存不存在)"

        if src.startswith("rebuilt"):
            self.model.add_zero_shot_spk(a["ref_text"], a["ref_wav"], spk_id)
            meta = {"ref_wav_md5": want["ref_wav_md5"], "ref_text": a["ref_text"],
                    "created_at": datetime.now().isoformat(timespec="seconds")}
            tmp = cache + ".tmp"
            os.makedirs(os.path.dirname(cache), exist_ok=True)
            torch.save({"anchor": self.model.frontend.spk2info[spk_id], "_meta": meta}, tmp)
            os.replace(tmp, cache)          # 原子换入
            want = meta
        # 注：⛔ 不调 save_spkinfo()（它写死 {model_dir}/spk2info.pt，会写脏基座软链）
        return {"name": name, "spk_id": spk_id, "source": src, "ref_wav": a["ref_wav"],
                "ref_wav_md5": want["ref_wav_md5"], "ref_text_len": len(a["ref_text"])}

    def _ensure_anchors(self):
        anchors = self._anchors_from_cfg()
        default_name = self.cfg.get("default_anchor") or next(iter(anchors))
        if default_name not in anchors:
            raise RuntimeError("default_anchor=%r 不在 anchors 里（有 %s）"
                               % (default_name, list(anchors)))
        out = [self._ensure_one_anchor(n, a) for n, a in anchors.items()]
        self.anchors_map = anchors
        self.anchor_default = default_name
        self.anchor_names = list(anchors)
        default = dict(next(x for x in out if x["name"] == default_name))
        default["base_anchors"] = self.model.list_available_spks()
        self.anchor_echo = default
        return {"default": default, "list": out}

    # ---- 自检 ④ 采样回显（只回显 + 比对，不原地改）----
    def _sampling_echo_now(self):
        s = self.model.model.llm.sampling
        kw = dict(getattr(s, "keywords", {}) or {})
        fn = getattr(getattr(s, "func", None), "__name__", repr(s))
        cfg_sp = self.cfg.get("sampling", {})
        mismatch = {k: {"实际": kw.get(k), "配置": cfg_sp.get(k)}
                    for k in ("top_k", "top_p") if k in cfg_sp and kw.get(k) != cfg_sp.get(k)}
        return {"fn": fn, "effective_kwargs": kw,
                "configured": {k: cfg_sp.get(k) for k in ("seed", "top_k", "top_p", "speed")},
                "mismatch": mismatch}

    # ---- 装载（启动 / reload 共用）----
    def load(self):
        t0 = time.time()
        eng = self.cfg["engine"]
        self.model = AutoModel(model_dir=eng["model_dir"])
        load_s = time.time() - t0
        ck = self._load_ckpt()
        anchors = self._ensure_anchors()
        self.sampling_echo = self._sampling_echo_now()
        self.load_report = {
            "load_s": round(load_s, 1),
            "model_dir": eng["model_dir"],
            "class": type(self.model).__name__,
            "sample_rate": self.model.sample_rate,
            "ckpt": ck,
            "anchor": anchors["default"],
            "anchors": anchors["list"],
            "default_anchor": self.anchor_default,
            "sampling": self.sampling_echo,
            "gpu": gpu_line(),
        }
        return self.load_report

    def reload(self):
        with self.lock:
            self.cfg = load_cfg(self.cfg_path)
            try:
                del self.model
            except Exception:
                pass
            self.model = None
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
        return self.load()

    # ---- 合成 ----
    def _reseed(self):
        s = int(self.cfg.get("sampling", {}).get("seed", 42))
        random.seed(s)
        np.random.seed(s)
        torch.manual_seed(s)
        if torch.cuda.is_available():
            torch.cuda.manual_seed_all(s)

    def synth(self, text, speed=None, anchor=None):
        sp = self.cfg.get("sampling", {})
        speed = float(speed if speed is not None else sp.get("speed", 1.0))
        # 锚点解析：请求指定的名字必须在表里，否则回落默认（回落要能从返回值看出来，别静默）
        # ⚠️ 变量名必须避开 name —— 下面生成 wav 文件名时 name 会被复用（2026-10-18 踩过：回显成了文件名）
        anchor_name = anchor if anchor in (self.anchor_names or ()) else self.anchor_default
        spk_id = self.anchors_map[anchor_name]["spk_id"]
        outdir = self.cfg["server"]["out_dir"]
        with self.lock:
            self.stats["requests"] += 1
            t0 = time.time()
            try:
                self._reseed()                       # 首段之前先定种
                chunks = []
                # ✅ 固化锚走 zero_shot 缓存分支（frontend.py:186 {**spk2info[id]}）：
                #    既不碰参考音频，又保住 prompt_text / prompt_speech_token / prompt_speech_feat。
                # ⛔ 不要用 inference_sft —— frontend_sft(:162-166) 只读 ['embedding']，会丢韵律条件。
                gen = self.model.inference_zero_shot(
                    text, "", "", zero_shot_spk_id=spk_id, stream=False, speed=speed)
                for seg in gen:
                    chunks.append(seg["tts_speech"])
                    self._reseed()                   # 每段独立生成 ⇒ 段前重置随机状态，防句间飘
                if not chunks:
                    raise RuntimeError("模型没有产出任何音频段")
                wav = torch.cat(chunks, dim=1) if len(chunks) > 1 else chunks[0]
                sr = self.model.sample_rate
                dur = wav.shape[1] / sr
                el = time.time() - t0
                os.makedirs(outdir, exist_ok=True)
                name = time.strftime("%Y%m%d_%H%M%S") + "_" + uuid.uuid4().hex[:6] + ".wav"
                path = os.path.join(outdir, name)
                torchaudio.save(path, wav, sr)
                self.stats.update(ok=self.stats["ok"] + 1, last_rtf=round(el / dur, 2),
                                  last_duration=round(dur, 3))
                return {"wav": path, "duration": round(dur, 3), "rtf": round(el / dur, 2),
                        "segments": len(chunks), "elapsed": round(el, 2),
                        "chars": len(text), "max_chars": self.cfg["limits"]["max_chars"],
                        "speed": speed, "anchor": anchor_name,
                        "anchor_fallback": bool(anchor and anchor_name != anchor),
                        "spk_id": spk_id}
            except Exception as e:
                self.stats.update(fail=self.stats["fail"] + 1, last_error=repr(e))
                raise

    # ---- /status ----
    def status(self):
        return {"state": "ok", "pid": os.getpid(),
                "started_at": datetime.fromtimestamp(self.started_at).isoformat(timespec="seconds"),
                "uptime_s": round(time.time() - self.started_at, 1),
                "load": self.load_report, "stats": self.stats,
                "sampling_echo_live": self._sampling_echo_now() if self.model else None,
                "server": {"host": self.cfg["server"]["host"], "port": self.cfg["server"]["port"],
                           "out_dir": self.cfg["server"]["out_dir"]}}


# ---------------------------------------------------------------- 自检打印
def _print_selfcheck(rep, cfg):
    L = []
    ck = rep["ckpt"]
    if ck["loaded"]:
        warn = "" if (ck["missing"] == 0 and ck["unexpected"] == 0) else "  ⚠️ 非 0，权重可能没真装上"
        L.append("② 权重装载 : ckpt=%s | tensors=%d missing=%d unexpected=%d%s"
                 % (os.path.basename(ck["ckpt"]), ck["tensors"], ck["missing"], ck["unexpected"], warn))
    else:
        L.append("② 权重装载 : ckpt=null（只用基座 zero-shot）—— %s" % ck["note"])
    a = rep["anchor"]
    alist = rep.get("anchors") or [a]
    L.append("③ 音色锚   : %d 个 | 默认=%s | 基座自带锚=%s（未改动基座）"
             % (len(alist), rep.get("default_anchor") or a.get("name", "?"), a["base_anchors"]))
    for x in alist:
        L.append("             %-3s spk=%-20s %-22s len=%-4s %s"
                 % (x["name"], x["spk_id"], x["source"], x["ref_text_len"],
                    os.path.basename(x["ref_wav"])))
    s = rep["sampling"]
    L.append("④ 采样回显 : fn=%s | 实际 %s" % (s["fn"], s["effective_kwargs"]))
    if s["mismatch"]:
        L.append("             ⚠️ 配置与模型实际不一致（改错文件/未生效）：%s" % s["mismatch"])
    L.append("⑤ CUDA     : %s" % rep["gpu"])
    print("=" * 74)
    print("① 模型加载 : %.1fs | class=%s | sample_rate=%s" % (rep["load_s"], rep["class"], rep["sample_rate"]))
    for x in L:
        print(x)
    print("⑥ 采样配置 : %s" % s["configured"])
    print("⑦ 摘要     : ✔ 基座已载 · ckpt=%s · 锚=%d个(默认 %s) · %s:%s 就绪"
          % (os.path.basename(ck["ckpt"]) if ck["loaded"] else "null",
             len(alist), rep.get("default_anchor") or a.get("name", "?"),
             cfg["server"]["host"], cfg["server"]["port"]))
    print("=" * 74)


# ---------------------------------------------------------------- HTTP
class Handler(BaseHTTPRequestHandler):
    engine = None
    server_version = "AICompanionTTS/0.1"

    def log_message(self, fmt, *args):
        sys.stderr.write("[%s] %s\n" % (datetime.now().strftime("%H:%M:%S"), fmt % args))
        sys.stderr.flush()

    def _json(self, code, obj):
        b = json.dumps(obj, ensure_ascii=False, default=str).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/status":
            return self._json(200, self.engine.status())
        self._json(404, {"error": "not found", "path": path})

    def do_POST(self):
        path = self.path.split("?")[0]
        n = int(self.headers.get("Content-Length") or 0)
        raw = self.rfile.read(n) if n else b"{}"
        try:
            data = json.loads(raw.decode("utf-8") or "{}")
        except Exception as e:
            return self._json(400, {"error": "bad json: %r" % e})

        if path == "/tts":
            text = str(data.get("text") or "").strip()
            if not text:
                return self._json(400, {"error": "empty text"})
            try:
                r = self.engine.synth(text, data.get("speed"), data.get("anchor"))
                if r["segments"] > 1:
                    r["warn"] = ("超 %d 字被切成 %d 段（已按调用侧拼接兜底；段间音色可能略有跳）"
                                 % (r["max_chars"], r["segments"]))
                return self._json(200, r)
            except Exception as e:
                traceback.print_exc()
                return self._json(500, {"error": repr(e)})

        if path == "/reload":
            try:
                return self._json(200, self.engine.reload())
            except Exception as e:
                traceback.print_exc()
                return self._json(500, {"error": repr(e)})

        self._json(404, {"error": "not found", "path": path})


class Server(ThreadingHTTPServer):
    allow_reuse_address = False      # 单实例：第二份必须 bind 失败
    daemon_threads = True


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default=DEFAULT_CFG)
    ap.add_argument("--port", type=int, default=None)
    ap.add_argument("--selfcheck-only", action="store_true", help="只装载并打印自检，不起服务")
    args = ap.parse_args()

    cfg = load_cfg(args.config)
    if args.port:
        cfg["server"]["port"] = args.port
    host, port = cfg["server"]["host"], int(cfg["server"]["port"])

    if args.selfcheck_only:
        eng = Engine(cfg, args.config)
        _print_selfcheck(eng.load(), cfg)
        return 0

    # 先占端口：单实例保护要在 80 秒的模型加载之前生效
    try:
        httpd = Server((host, port), Handler)
    except OSError as e:
        print("✘ 端口 %s:%s 已被占用（单实例保护，未启动）：%s" % (host, port, e))
        return 2

    eng = Engine(cfg, args.config)
    Handler.engine = eng
    rep = eng.load()
    _print_selfcheck(rep, cfg)
    print("✔ 服务就绪 http://%s:%s   （POST /tts · GET /status · POST /reload）"
          % (host, port))
    sys.stdout.flush()
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\n收到 Ctrl-C，退出")
    finally:
        httpd.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
