# -*- coding: utf-8 -*-
"""xlib.llm —— LLM 调用基础设施：读配置 / 解析 key / 调 chat/completions。

2026-10-18 从 `brain.py` 拆出（brain 拆分 · 批次 0）。拆的实据：

  · `memory_audit.py` / `memory_candidate.py` / `memory_viz_server.py` 此前为拿
    `load_config` / `call_api` / `resolve_api_key`，不得不 `import brain`（7560 行）。
    现在可改指向本模块。（前两个脚本已于 2026-12-07 随候选/审计链停用删除。）
  · `call_api` 在 brain.py 里只依赖 2 个名字（`_API_MAX_ATTEMPTS` / `resolve_api_key`），
    是全文件唯一「基础设施且零牵连」的块。

⚠️ 本模块 import 时不得读配置、建目录、起日志、抢端口（从 brain.py 继承的纪律）。
⚠️ brain.py 用 `from xlib.llm import ...` 重新导出，**不要**改成 `import xlib.llm` + 前缀调用 ——
   `test_side_char.py` 等测试靠 `brain.call_api = fake` 打桩，前缀调用会让桩静默失效。
"""
import json
import os
import re
import socket
import subprocess
import time
import urllib.error
import urllib.request
import ssl
import http.client

from xlib.common import CONFIG_FILE, PERSONAS_DIR, PROVIDERS_DIR, ROOT, log

# T14：一次话轮内真实 API 请求的合计上限（本模块 call_api 与 brain 侧 resolve_brain_reply 共用）
_API_MAX_ATTEMPTS = 3

# 本机 WSA/getaddrinfo 偶发 11001（路由器/双网卡环境）：域名解析失败时，
# 用 nslookup 直连公共 DNS 兜底取 A 记录，再按 IP 直连（Host/SNI 回域名）。
_DNS_FALLBACK = ["223.5.5.5", "119.29.29.29"]
_FALLBACK_CACHE = {}


def _dns_a_lookup(host):
    """返回域名可用 IPv4 列表；本地 getaddrinfo 成功则用本地，否则 nslookup 兜底。"""
    if host in _FALLBACK_CACHE:
        return _FALLBACK_CACHE[host]
    ips = []
    try:
        ips = [ai[4][0] for ai in socket.getaddrinfo(host, 443, socket.AF_INET)]
        if ips:
            _FALLBACK_CACHE[host] = ips
            return ips
    except Exception as e:
        log.warning("[DNS] 本地解析 %s 失败: %r，走 nslookup 兜底", host, e)
    if not ips:
        for dns in _DNS_FALLBACK:
            try:
                out = subprocess.run(["nslookup", host, dns],
                                     capture_output=True, timeout=6)
                # pythonw 无控制台时 nslookup 输出为 GBK；按字节解码、忽略非法字符，
                # 避免 UnicodeDecodeError 把整段输出吞成 None/空。
                out_text = (out.stdout or b"").decode("utf-8", errors="ignore") + \
                           (out.stderr or b"").decode("utf-8", errors="ignore")
                found = re.findall(r"\b(\d{1,3}\.\d{1,3}\.\d{1,3}\.\d{1,3})\b", out_text)
                found = [x for x in found if not x.startswith(tuple(dns.split(".")))]
                if found:
                    ips = found
                    log.info("[DNS] nslookup %s @%s 兜底成功: %s", host, dns, found[:3])
                    break
            except Exception as e:
                log.warning("[DNS] nslookup %s @%s 失败: %r", host, dns, e)
                continue
    if ips:
        _FALLBACK_CACHE[host] = ips
    return ips


def _is_dns_error(exc):
    """是否是本机域名解析失败（WSA 11001 / getaddrinfo failed）。"""
    if isinstance(exc, socket.gaierror):
        return True
    s = str(exc)
    return ("getaddrinfo" in s or "11001" in s or "Name or service not known" in s
            or "Temporary failure in name resolution" in s)


class _SNIHTTPSConnection(http.client.HTTPSConnection):
    """按 IP 直连、TLS SNI 仍带原域名（Cloudflare 等按 SNI 分发的站点必须，否则 TLSV1_UNRECOGNIZED_NAME）。"""
    def __init__(self, host, sni_host=None, **kw):
        super().__init__(host, **kw)
        self._sni_host = sni_host or host

    def connect(self):
        self.sock = socket.create_connection((self.host, self.port), self.timeout)
        if self._tunnel_host:
            self._tunnel()
        self.sock = self._context.wrap_socket(self.sock, server_hostname=self._sni_host)


def _ip_fallback_open(url, data, headers, timeout, host):
    """本地解析失败时的兜底：nslookup 取 IP → 按 IP 建连（SNI/Host 仍回域名，证书校验关闭）。"""
    ips = _dns_a_lookup(host)
    if not ips:
        raise urllib.error.URLError(f"DNS 解析失败且 nslookup 兜底无结果: {host}")
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE

    class _SNIHandler(urllib.request.HTTPSHandler):
        def https_open(self, req):
            return self.do_open(
                lambda h, timeout=None, **kw: _SNIHTTPSConnection(
                    h, sni_host=host, context=ctx, timeout=timeout), req)

    fallback_url = url.replace("://" + host, "://" + ips[0], 1)
    hdrs = dict(headers or {})
    hdrs["Host"] = host
    req = urllib.request.Request(fallback_url, data=data, headers=hdrs,
                                 method="POST" if data is not None else "GET")
    return urllib.request.build_opener(_SNIHandler()).open(req, timeout=timeout)


def _https_urlopen(url, req_headers, data, timeout, host):
    """urllib 请求；正常直连优先（真 DNS/SNI/证书校验），仅本地解析失败才走 nslookup IP 兜底。"""
    req = urllib.request.Request(url, data=data, headers=req_headers, method="POST")
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.URLError as e:
        if not _is_dns_error(getattr(e, "reason", e)):
            raise
        return _ip_fallback_open(url, data, req_headers, timeout, host)


def _https_get(url, headers, timeout, host):
    """GET 版本：模型自动发现等只读探测，同样「正常直连优先、解析失败才 IP 兜底」。"""
    req = urllib.request.Request(url, headers=headers)
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except urllib.error.URLError as e:
        if not _is_dns_error(getattr(e, "reason", e)):
            raise
        return _ip_fallback_open(url, None, headers, timeout, host)


def _expand_root(obj):
    """递归把配置里所有 str 值中的 {ROOT} 占位替换为实际项目根（§3 可搬迁改造）。
    必须在任何 Path(cfg[...]) 消费之前完成；ROOT 只算一次。"""
    if isinstance(obj, str):
        return obj.replace("{ROOT}", str(ROOT))
    if isinstance(obj, dict):
        return {_expand_root(k): _expand_root(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_expand_root(v) for v in obj]
    return obj


def load_config():
    cfg = json.loads(CONFIG_FILE.read_text(encoding="utf-8"))
    provider_name = cfg.get("provider", "deepseek")
    persona_name = cfg.get("persona", "_example")
    provider = json.loads((PROVIDERS_DIR / f"{provider_name}.json").read_text(encoding="utf-8"))
    persona = json.loads((PERSONAS_DIR / f"{persona_name}.json").read_text(encoding="utf-8"))
    return _expand_root(cfg), _expand_root(provider), _expand_root(persona)


def load_provider_by_name(name):
    """按名字读 providers/<name>.json（展开 {ROOT}）。"""
    return _expand_root(json.loads((PROVIDERS_DIR / f"{name}.json").read_text(encoding="utf-8")))


def load_aux_provider(cfg=None):
    """后台/写侧 provider（记忆沉淀、印象卡、自动入网、生活刷新、情绪判断…）。
    由 brain_config.json 的 "aux_provider" 指定；未配置 / 与主 provider 同名 /
    文件读不到 ⇒ 回退主 provider（全链路退回单模型，行为与旧版一致）。"""
    if cfg is None:
        cfg = _expand_root(json.loads(CONFIG_FILE.read_text(encoding="utf-8")))
    main_name = cfg.get("provider", "deepseek")
    aux_name = str(cfg.get("aux_provider") or "").strip()
    if not aux_name or aux_name == main_name:
        return load_provider_by_name(main_name)
    try:
        return load_provider_by_name(aux_name)
    except Exception as e:
        log.warning("[aux_provider] %s 读取失败(%r)，回退主 provider %s", aux_name, e, main_name)
        return load_provider_by_name(main_name)


def resolve_api_key(provider):
    """key 解析顺序：环境变量 api_key_env → api_key 字段（.env 由 xlib.common 导入时加载）。"""
    env_name = (provider or {}).get("api_key_env") or ""
    if env_name and os.environ.get(env_name):
        return os.environ[env_name].strip()
    return (provider or {}).get("api_key") or ""


def call_api(provider, messages, temperature, max_tokens, json_mode=None, thinking=None,
             max_attempts=None, attempts_out=None, timeouts=None, reasoning_effort=None,
             max_tokens_cap=None):
    """调 OpenAI 兼容 chat/completions，返回回复文本。
    json_mode=None=跟随 provider 配置；True/False=强制覆盖（中期记忆等纯文本产出传 False）。
    timeouts：可选逐次超时序列（秒），缺省 25/45/90；全量快照等大输入由调用方传更长超时。
    reasoning_effort：可选思考强度覆盖（low/medium/high）；仅 thinking 开启时生效。
    max_tokens_cap：输出被截断(finish=length)时自动翻倍的上限，默认 8000。"""
    base = provider["base_url"].rstrip("/")
    url = f"{base}/chat/completions"
    api_key = resolve_api_key(provider)
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {api_key}",
    }
    model = provider.get("model") or ""
    if not model:
        # 尝试自动发现（LM Studio 等本地服务）
        try:
            with _https_get(f"{base}/models", headers, 10,
                            urllib.request.urlparse(base).hostname) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            model = data["data"][0]["id"]
        except Exception as e:
            raise RuntimeError(f"model 未配置且自动发现失败: {e}")
    payload = {
        "model": model,
        "messages": messages,
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": False,
    }
    _use_json = (provider.get("json_mode") if json_mode is None else json_mode)
    # 2026-10-05 思考模式（flash 档实测铁律）：
    #   {"thinking":{"type":"enabled"}} 与 response_format=json_object 并存时，
    #   模型思考完 content 返回**空白**（实测 4/6 空，且 finish=stop 不报错）⇒ 静默不发消息。
    #   故：思考开启时一律不发 response_format，JSON 交给提示词里的格式硬要求 +
    #   parse_brain_reply 的容错解析/纯文本兜底（实测 4/4 稳定出稿）。
    #   thinking 参数：None=跟随 provider 配置；True/False/dict=本次调用覆盖。写侧一律传 False。
    _think = provider.get("thinking") if thinking is None else (
        {"type": "enabled"} if thinking is True else
        {"type": "disabled"} if thinking is False else thinking)
    # 2026-11-01（glm-5.3-flash 接入）：有的 provider 关不掉思考（发 disabled → 400/1210）。
    #   写侧（记忆沉淀/印象卡/主动由头）一律传 thinking=False，不兜底会整条链路 400 全挂。
    #   该 provider 在 json 里声明 "thinking_always": true 即可；只影响声明过的 provider。
    if (isinstance(_think, dict) and provider and provider.get("thinking_always")
            and str(_think.get("type", "")).lower() == "disabled"):
        _think = {"type": "enabled"}
    _think_on = bool(isinstance(_think, dict)
                     and str(_think.get("type", "")).lower() == "enabled")
    if _think_on:
        payload["thinking"] = {"type": "enabled"}
        _eff = reasoning_effort if reasoning_effort is not None else provider.get("reasoning_effort")
        if _eff:
            payload["reasoning_effort"] = _eff
    elif isinstance(_think, dict):
        payload["thinking"] = _think
    if _use_json and not _think_on:
        payload["response_format"] = {"type": "json_object"}
    # 网络层重试：断网/超时/HTTP 5xx/空白返回都重试；次数受 _API_MAX_ATTEMPTS 总封顶约束（T14）
    #   max_attempts=None ⇒ 用全局常量；调用方传更小值 ⇒ 用更小值（如打回重试后剩余额度）。
    #   attempts_out：可选 list，回填本次真实发出的 HTTP 请求次数（供 T13/T14 合计计量）。
    _cap = _API_MAX_ATTEMPTS if max_attempts is None else max(1, int(max_attempts))
    _cap_mt = int(max_tokens_cap) if max_tokens_cap else 8000
    last_err = None
    _trunc_seen = False          # 2026-10-06：是否出现过"输出被截断"（决定报错文案）
    _n_sent = 0                  # T14：本次 call_api 真实发出的 HTTP 请求次数
    for attempt in range(_cap):
        _n_sent = attempt + 1
        body = dict(payload)
        if attempt > 0 and _use_json and _think_on:
            body.pop("response_format", None)
        # 超时逐次放宽：25s → 45s → 90s（首次快速失败，网络抖动不干等 90s）
        if timeouts:
            _tseq = tuple(max(1, float(x)) for x in timeouts)
            to = _tseq[min(attempt, len(_tseq) - 1)]
        else:
            to = (25, 45, 90)[min(attempt, 2)]
        try:
            with _https_urlopen(url, headers, json.dumps(body).encode("utf-8"), to,
                                urllib.request.urlparse(url).hostname) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            _ch = (data.get("choices") or [{}])[0]
            content = str(((_ch.get("message") or {}).get("content")) or "").strip()
            if content:
                log.info("[API] usage=%s", json.dumps(data.get("usage", {}), ensure_ascii=False))
                if attempts_out is not None:
                    attempts_out.append(_n_sent)
                return content
            # 2026-10-06：认清"空白"的真因。实测 max_tokens 吃满（finish_reason=length）时 API 返回
            #   的 content 是**空串**（不是半截文本）⇒ 旧代码按"空白"原地重试同一参数、三次全空
            #   ⇒ 写侧立刻重触发，整晚死循环（10-05 夜里 32 次 / 那天记忆零沉淀）。
            #   现在：截断 → max_tokens 翻倍重试（上限 8000），并把 finish_reason 如实写进日志。
            _fin = str(_ch.get("finish_reason") or "")
            _mx = int(body.get("max_tokens") or 0)
            if _fin == "length" and 0 < _mx < _cap_mt:
                _new = min(_mx * 2, _cap_mt)
                log.warning("[API] 输出被截断(finish=length, max_tokens %d → %d)，加大重试", _mx, _new)
                payload["max_tokens"] = _new
                _trunc_seen = True
                time.sleep(1.0)
                continue
            # 2026-11-11 沉默兜底：thinking 开着偶发 content 全空（finish=stop，实测 4/6 空）。
            #   写侧 thinking=False 稳定出稿 ⇒ 后续重试关 thinking 拿干净 content，复用现有
            #   _API_MAX_ATTEMPTS 预算（不额外加调用）。thinking_always 的 provider 关不掉 ⇒ 跳过。
            if _think_on and not provider.get("thinking_always"):
                payload.pop("thinking", None)
                payload.pop("reasoning_effort", None)
                if _use_json:
                    payload["response_format"] = {"type": "json_object"}
                _think_on = False
                log.warning("[API] 第 %d 次空白(finish=%s)，关 thinking 重试", attempt + 1, _fin or "?")
            else:
                log.warning("[API] 第 %d 次返回空白(finish=%s)，重试", attempt + 1, _fin or "?")
        except urllib.error.HTTPError as e:
            err_body = e.read().decode("utf-8", errors="ignore")[:300]
            # 4xx 不重试（请求本身有问题）；5xx/429 重试
            if e.code < 500 and e.code != 429:
                if attempts_out is not None:
                    attempts_out.append(_n_sent)
                raise RuntimeError(f"HTTP {e.code}: {err_body}")
            log.warning("[API] HTTP %d: %s 重试(%d/%d)", e.code, err_body, attempt + 1, _cap)
        except (urllib.error.URLError, TimeoutError, ConnectionError, OSError) as e:
            log.warning("[API] 网络异常(%s) 重试(%d/%d)", type(e).__name__, attempt + 1, _cap)
            last_err = e
        if attempt < _cap - 1:
            time.sleep(1.5 * (attempt + 1))  # 退避 1.5s / 3s
    if attempts_out is not None:
        attempts_out.append(_n_sent)
    if last_err is not None:
        raise RuntimeError(f"API 网络失败 {_cap} 次: {last_err}")
    if _trunc_seen:
        raise RuntimeError(f"API 连续{_cap}次返回空白（真因：输出被 max_tokens 截断，已逐次翻倍重试到 {_cap_mt}）")
    raise RuntimeError(f"API 连续{_cap}次返回空白")
