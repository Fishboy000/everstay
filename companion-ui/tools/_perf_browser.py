# -*- coding: utf-8 -*-
"""浏览器侧实测：字体加载 / 长会话渲染 / 搜索 / 背景滑块 / 入场动画。

办法：Edge(headless, 同 Chromium 内核) + CDP，页面里注入 mock pywebview 桥，
加载**真实** ui/index.html 与真实 app.js / style.css，只替换 Python 侧。
零副作用：不启动 sim_chat_web.pyw，不读写项目状态文件，连的是临时 profile。

跑法：python311\python.exe tools\_perf_browser.py
"""
import json, os, shutil, subprocess, sys, tempfile, threading, time
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.request import urlopen

import websocket

ROOT = Path(__file__).resolve().parent.parent
UI = ROOT / "ui"
EDGE = r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"
PROFILE = Path(tempfile.gettempdir()) / "_perf_edge_profile"
FONTPAGE = ROOT / "tools" / "_perf_fontpage.html"
PORT = 18931
CDP_PORT = 19931


# ---------------- 本地静态服务（只为拿 resource timing，file:// 拿不到） ----------------
class Quiet(SimpleHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def __init__(self, *a, **kw):
        super().__init__(*a, directory=str(ROOT), **kw)


def serve():
    srv = ThreadingHTTPServer(("127.0.0.1", PORT), Quiet)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


# ---------------- CDP 同步客户端 ----------------
class CDP:
    def __init__(self, ws_url):
        self.ws = websocket.create_connection(ws_url, timeout=60, max_size=None)
        self.n = 0
        self.events = []

    def send(self, method, params=None, timeout=60):
        self.n += 1
        mid = self.n
        self.ws.send(json.dumps({"id": mid, "method": method, "params": params or {}}))
        end = time.time() + timeout
        while time.time() < end:
            msg = json.loads(self.ws.recv())
            if msg.get("id") == mid:
                if "error" in msg:
                    raise RuntimeError("%s -> %s" % (method, msg["error"]))
                return msg.get("result", {})
            if "method" in msg:
                self.events.append(msg)
        raise TimeoutError(method)

    def eval(self, expr, await_promise=True, timeout=120):
        r = self.send("Runtime.evaluate", {
            "expression": expr, "returnByValue": True, "awaitPromise": await_promise,
            "userGesture": True, "timeout": timeout * 1000,
        }, timeout=timeout)
        res = r.get("result", {})
        if r.get("exceptionDetails"):
            raise RuntimeError("JS 异常: " + json.dumps(r["exceptionDetails"], ensure_ascii=False)[:900])
        return res.get("value")

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def launch_edge():
    if PROFILE.exists():
        shutil.rmtree(PROFILE, ignore_errors=True)
    args = [EDGE, "--headless=new", "--remote-debugging-port=%d" % CDP_PORT,
            "--user-data-dir=%s" % PROFILE, "--allow-file-access-from-files",
            "--no-first-run", "--no-default-browser-check", "--disable-extensions",
            "--disable-background-timer-throttling", "--disable-renderer-backgrounding",
            "--disable-backgrounding-occluded-windows", "--window-size=1280,900",
            "--hide-scrollbars", "about:blank"]
    p = subprocess.Popen(args, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(120):
        try:
            urlopen("http://127.0.0.1:%d/json/version" % CDP_PORT, timeout=0.5).read()
            return p
        except Exception:
            time.sleep(0.25)
    raise RuntimeError("Edge 调试端口未就绪")


def new_target(url="about:blank"):
    from urllib.request import Request
    req = Request("http://127.0.0.1:%d/json/new?%s" % (CDP_PORT, url), method="PUT")
    return json.loads(urlopen(req, timeout=10).read())["webSocketDebuggerUrl"]


# ---------------- 页面注入的 mock 桥 ----------------
MOCK = r"""
(() => {
  const N = window.__PERF_HIST || 160;
  const t0 = performance.now();
  const TL = [];
  const log = (k) => TL.push([k, +(performance.now() - t0).toFixed(1)]);
  const body = '窗外风把纸页吹得响了一下。小满把杯子挪开，示意我坐近一点。' +
               '这句话的长度接近真实回复，用来压住渲染开销。';
  function mk(i){
    const me = (i % 3 === 0);
    const toks = [['text', '［' + i + '］' + body]];
    if (i % 7 === 0) toks.push(['face', '101']);
    if (i % 11 === 0) toks.push(['audio', 'C:/<项目>/companion-ui/voice_%d.wav' % i]);
    return { t:'msg', who: me ? 'me' : 'ai',
             tokens: toks, text: '［' + i + '］' + body,
             ts: '2026-12-01T1' + (i % 10) + ':0' + (i % 6) + ':00',
             seq: me ? String(100000 + i) : null,
             name: (i % 5 === 0 && !me) ? '配角甲' : null };
  }
  window.__PERF_MK = mk;
  const hist = [];
  for (let i = 1; i <= N; i++) hist.push(mk(i));
  const wrap = (name, ret) => (...a) => { log('api:' + name); return ret(...a); };
  window.pywebview = { api: {
    log_js_error: wrap('log_js_error', () => null),
    page_ready:   wrap('page_ready',   () => true),
    get_init:     wrap('get_init',     () => ({ theme:'dark', accent_color:'#7fd6a5',
                       agg_ms:15000, zoom:1.0, nick_me:'我', nick_ai:'小满',
                       notify_flash:true, notify_sound:false, notify_toast:true,
                       sounds:[], sound_name:'', autostart:false, time_sep:1 })),
    load_history: wrap('load_history', () => ({ items: hist, last_seq: N })),
    get_plugins:  wrap('get_plugins',  () => ({ plugins: {
        items: {
          memory:     { enabled:true, entry:'plugins/memory/memory.js' },
          qq:         { enabled:true, entry:'plugins/qq/qq.js' },
          warp:       { enabled:true, entry:'plugins/warp/warp.js' },
          phone:      { enabled:true, entry:'plugins/phone/phone.js' },
          background: { enabled:true, entry:'plugins/background/background.js' },
        },
        order: ['memory','qq','warp','phone','background'] } })),
    get_ui_mode:  wrap('get_ui_mode',  () => 'online'),
    get_hotkeys:  wrap('get_hotkeys',  () => ({})),
    request_status: wrap('request_status', () => true),
    list_faces:   () => [], get_recent_faces: () => [],
    push_recent_face: () => null, clear_recent_faces: () => null,
    start_poll:   () => null, poll_events: () => null,
    copy_text: () => null, set_theme: () => null, set_accent: () => null,
    set_time_sep: () => null, set_zoom: () => null, set_hotkey: () => null,
    reset_hotkeys: () => null, save_draft: () => null, set_notify: () => null,
    set_autostart: () => null, get_mobile: () => ({ on:false }), set_mobile: () => null,
    flush_now: () => null, retry_timeout: () => null, start_brain: () => null,
    open_log: () => null, get_win_rect: () => ({x:0,y:0,w:1280,h:900}),
    get_win_size: () => ({w:1280,h:900}), move_to: () => null,
    set_rect: () => null, minimize: () => null, close: () => null,
    set_ui_mode: () => null, qq_status: () => ({qq:false,nap:false,watchdog:false}),
    get_ui_state: () => null, send_text: () => null, set_agg: () => null,
    list_sounds: () => [], get_sound: () => null, set_sound: () => null,
    list_memories: () => [], get_params: () => null, set_param: () => null,
    get_tts_state: () => null, set_tts: () => null, open_path: () => null,
  }};
  window.__PERF_TL = TL;
  document.addEventListener('DOMContentLoaded', () => {
    log('dom-content-loaded');
    setTimeout(() => window.dispatchEvent(new Event('pywebviewready')), 0);
  });
})();
"""


# ---------------- 页面内测量脚本 ----------------
MEASURE = r"""
(async () => {
  const R = { timeline: (window.__PERF_TL || []).slice(), };
  const now = () => performance.now();
  const med = (fn, n) => { let a=[]; for(let i=0;i<n;i++){ const t=now(); try{ fn(i); }catch(e){ a.push(-1); continue; } a.push(now()-t); }
    a = a.filter(x=>x>=0).sort((x,y)=>x-y);
    if(!a.length) return { n:0, err:1 };
    return { n:a.length, min:+a[0].toFixed(1), med:+a[a.length>>1].toFixed(1), max:+a[a.length-1].toFixed(1) }; };

  const wait = ms => new Promise(r => setTimeout(r, ms));
  await wait(600);   // 让 init 跑完

  R.msgItems = (typeof msgItems !== 'undefined') ? msgItems.length : -1;
  R.feed_rows = document.querySelectorAll('#feed .row').length;
  R.dom_nodes = document.querySelectorAll('*').length;

  // 1) 真机首屏：从 timeOrigin 到 init 完成
  R.boot = {
    domContentLoaded: (performance.timing && performance.timing.domContentLoadedEventEnd - performance.timing.navigationStart) || null,
    loadEvent: (performance.timing && performance.timing.loadEventEnd - performance.timing.navigationStart) || null,
    domInteractive: (performance.timing && performance.timing.domInteractive - performance.timing.navigationStart) || null,
  };
  R.resources = performance.getEntriesByType('resource')
    .filter(e => /\.(ttf|woff2?|css|js|png|svg)$/i.test(e.name))
    .map(e => ({ f: e.name.split('/').slice(-2).join('/'), dur: +e.duration.toFixed(1),
                 size: e.transferSize || e.encodedBodySize || 0 }));
  R.fontTiming = performance.getEntriesByType('resource')
    .filter(e => /LXGWWenKai/i.test(e.name))
    .map(e => ({ dur: +e.duration.toFixed(1), size: e.encodedBodySize || 0,
                 start: +e.startTime.toFixed(1), respEnd: +e.responseEnd.toFixed(1) }));

  // 2) 长会话渲染：逐条 vs 一次拼串（同等条件，都含清空 + 一次滚动）
  const mk = window.__PERF_MK;
  const make = n => { const a=[]; for(let i=1;i<=n;i++) a.push(mk(i)); return a; };
  const feedEl = document.getElementById('feed');
  const msgsEl = document.getElementById('msgs');
  R.render = {};
  R.render_batch = {};
  for (const n of [80, 160, 300, 600, 1000]) {
    const items = make(n);
    R.render['renderItems_' + n] = med(() => renderItems(items), 3);
    // 对照：清空 + 拼一个大串 + 一次滚动（报告建议的写法）
    R.render_batch['batch_' + n] = med(() => {
      feedEl.innerHTML = '';
      feedEl.insertAdjacentHTML('beforeend', items.map(it => itemHtml(it)).join(''));
      msgsEl.scrollTop = msgsEl.scrollHeight;
    }, 3);
  }

  // 3) 单条追加：带滚动 vs 不带滚动（分离 layout thrash 的真实成本）
  renderItems(make(160));
  R.append = { cur_200: med((i) => appendItem(mk(900 + i)), 200) };
  renderItems(make(160));
  R.append_no_scroll = med((i) => {
    feedEl.insertAdjacentHTML('beforeend', itemHtml(mk(1500 + i)));
  }, 200);
  renderItems(make(160));
  R.append_no_both = med((i) => {   // 只拼串不插入，纯 HTML 生成成本
    itemHtml(mk(1800 + i));
  }, 200);

  // 逐 50 条一段，看"越用越卡"的劣化曲线（含真实 appendItem）
  renderItems(make(160));
  R.append_grow_per_item = [];
  for (let k = 0; k < 6; k++) {
    const t = now();
    for (let i = 0; i < 50; i++) appendItem(mk(2000 + k * 50 + i));
    R.append_grow_per_item.push(+((now() - t) / 50).toFixed(2));
  }
  R.dom_after_460 = document.querySelectorAll('#feed .row').length;

  // 4) 强制布局成本：只做"读 scrollHeight + 写 scrollTop"
  R.layout_thrash_only = {};
  for (const n of [160, 300, 1000]) {
    renderItems(make(n));
    R.layout_thrash_only['rows_' + n] = med(() => { msgsEl.scrollTop = msgsEl.scrollHeight; }, 100);
  }

  // 5) msgItems 线性扫描 + refreshSelMarks
  renderItems(make(1000));
  const lastEl = msgItems[msgItems.length-1].el;
  R.findIndex_1000 = med(() => msgItems.findIndex(m => m.el === lastEl), 200);
  try { selMode = true; } catch(e) {}
  R.refreshSelMarks_1000 = med(() => refreshSelMarks(), 5);
  try { selMode = false; refreshSelMarks(); } catch(e) {}

  // 6) 搜索：逐字符输入重建
  try {
    openSearch();
    const sinp = document.getElementById('sinp');
    R.search = med((i) => { sinp.value = '窗户风'.slice(0, 1 + (i % 3)); searchRebuild(false); }, 12);
    sinp.value = '';
    closeSearch();
  } catch(e) { R.search = { err: String(e) }; }

  // 7) 入场动画：对照组（A 真实现 / B 关动画 / C 空 feed / D 再关滤镜+噪点）
  const rafProbe = (ms) => new Promise(res => {
    const t0 = performance.now(); let frames = 0, gaps = [], last = t0;
    function tick(t){
      frames++; gaps.push(t - last); last = t;
      if (t - t0 < ms) requestAnimationFrame(tick);
      else { gaps.sort((a,b)=>a-b); res({ frames, span: +(t-t0).toFixed(0),
             avg_gap: +(frames ? (t-t0)/frames : 0).toFixed(1),
             p95_gap: +(gaps[Math.floor(gaps.length*0.95)] || 0).toFixed(1),
             max_gap: +(gaps[gaps.length-1] || 0).toFixed(1) }); }
    }
    requestAnimationFrame(tick);
  });
  R.anim = {};
  const st = document.createElement('style'); st.id = 'perf-css';
  document.head.appendChild(st);
  renderItems(make(160));
  R.anim.A_real_160 = await rafProbe(600);
  st.textContent = '#feed .row{animation:none !important}';
  renderItems(make(160));
  R.anim.B_no_anim_160 = await rafProbe(600);
  renderItems([]);
  R.anim.C_empty = await rafProbe(600);
  st.textContent += ' #top,#composer,#sbar{backdrop-filter:none !important} body::after{display:none !important}';
  R.anim.D_no_effects_empty = await rafProbe(600);
  st.remove();
  renderItems(make(160));

  // 7b) 滚动 / 滑块拖动 的合成成本（静态 rAF 测不出来，必须动起来）
  const drive = (ms, onFrame) => new Promise(res => {
    const t0 = performance.now(); let frames = 0, gaps = [], last = t0, i = 0;
    function tick(t){
      frames++; gaps.push(t - last); last = t;
      try { onFrame && onFrame(i++); } catch(e) {}
      if (t - t0 < ms) requestAnimationFrame(tick);
      else { gaps.sort((a,b)=>a-b); res({ frames, span: +(t-t0).toFixed(0),
             avg_gap: +(frames ? (t-t0)/frames : 0).toFixed(1),
             p95_gap: +(gaps[Math.floor(gaps.length*0.95)] || 0).toFixed(1) }); }
    }
    requestAnimationFrame(tick);
  });
  R.motion = {};
  const st2 = document.createElement('style'); document.head.appendChild(st2);
  renderItems(make(160));
  R.motion.S1_scroll_effects = await drive(800, (i) => { msgsEl.scrollTop = (i * 17) % 3000; });
  st2.textContent = '#top,#composer,#sbar{backdrop-filter:none !important} body::after{display:none !important}';
  R.motion.S2_scroll_no_effects = await drive(800, (i) => { msgsEl.scrollTop = (i * 17) % 3000; });
  st2.textContent = '';
  if (typeof BackgroundUI !== 'undefined' && BackgroundUI.updateLine) {
    R.motion.S3_slider = await drive(800, (i) => BackgroundUI.updateLine('online', { peak: 0.5 + (i % 50) / 100 }));
    st2.textContent = '#top,#composer,#sbar{backdrop-filter:none !important} body::after{display:none !important}';
    R.motion.S4_slider_no_effects = await drive(800, (i) => BackgroundUI.updateLine('online', { peak: 0.5 + (i % 50) / 100 }));
  }
  st2.remove();
  renderItems(make(160));

  // 7c) 拖窗：合成 200 次 mousemove，统计 Bridge.move_to 实际被调次数（结构性事实）
  try {
    let calls = 0;
    const api = window.pywebview.api;
    const orig = api.move_to;
    api.move_to = function(){ calls++; return null; };
    const topEl = document.getElementById('top');
    const r0 = topEl.getBoundingClientRect();
    topEl.dispatchEvent(new MouseEvent('mousedown', { bubbles:true, clientX:r0.width/2, clientY:8,
      screenX:600, screenY:300 }));
    await wait(30);
    const tMove = now();
    for (let i = 0; i < 200; i++) {
      window.dispatchEvent(new MouseEvent('mousemove', { bubbles:true, clientX:r0.width/2 + i,
        clientY:8, screenX:600 + i, screenY:300 }));
    }
    const jsMs = now() - tMove;
    window.dispatchEvent(new MouseEvent('mouseup', { bubbles:true }));
    api.move_to = orig;
    R.drag = { events_sent: 200, move_to_calls: calls, js_ms: +jsMs.toFixed(1),
               per_event_us: +(jsMs * 1000 / 200).toFixed(1) };
  } catch(e) { R.drag = { err: String(e) }; }

  // 8) 背景滑块：等插件就绪后测 updateLine 全链路
  for (let i = 0; i < 80; i++) {
    if (typeof BackgroundUI !== 'undefined' && BackgroundUI.updateLine) break;
    await wait(100);
  }
  try {
    if (typeof BackgroundUI === 'undefined' || !BackgroundUI.updateLine) {
      R.bg = { err: 'BackgroundUI 未装载' }; R.plugin_ready = false;
    } else {
      R.plugin_ready = true;
      R.bg = { peak_40: med((i) => BackgroundUI.updateLine('online', { peak: 0.5 + (i % 20) / 100 }), 40) };
      R.bg.veil_40 = med((i) => BackgroundUI.updateLine('online', { veil: 0.5 + (i % 20) / 100 }), 40);
      R.bg.bright_40 = med((i) => BackgroundUI.updateLine('online', { brightness: 0.7 + (i % 20) / 100 }), 40);
      R.bg.mask_on = (() => { const el = document.querySelector('.bg-img,#bgimg,img[class*=bg]');
        return el ? getComputedStyle(el).maskImage.slice(0, 60) : 'n/a'; })();
    }
  } catch(e) { R.bg = { err: String(e) }; }

  // 9) backdrop-filter / 噪点 是否真的在生效（计算样式取证）
  const cs = (sel, prop) => { const el = document.querySelector(sel); return el ? getComputedStyle(el)[prop] : null; };
  R.css_effects = {
    top_backdrop: cs('#top', 'backdropFilter'),
    composer_backdrop: cs('#composer', 'backdropFilter'),
    body_after_z: (() => { const s = getComputedStyle(document.body, '::after'); return { z: s.zIndex, pos: s.position }; })(),
    row_animation: cs('#feed .row', 'animationName'),
    av_shadow_len: (cs('#feed .av', 'boxShadow') || '').length,
  };

  // 9) 插件脚本注入耗时（放最后：重复执行插件会二次注册，可能污染前序测量）
  R.plugin_load = [];
  for (const f of ['plugins/memory/memory.js', 'plugins/qq/qq.js', 'plugins/warp/warp.js',
                   'plugins/phone/phone.js', 'plugins/background/background.js']) {
    const t = now();
    await new Promise(res => {
      const s = document.createElement('script');
      s.src = f; s.onload = () => res(); s.onerror = () => res();
      setTimeout(res, 3000); document.body.appendChild(s);
    });
    R.plugin_load.push([f.replace('plugins/', '').replace('.js', ''), +(now() - t).toFixed(1)]);
  }

  R.mem = performance.memory ? { usedMB: +(performance.memory.usedJSHeapSize/1048576).toFixed(1) } : null;
  return JSON.stringify(R);
})()
"""

FONT_MEASURE = r"""
(async () => {
  const out = {};
  const T0 = performance.now();
  document.fonts.ready.then(() => { out.fontsReady = +(performance.now() - T0).toFixed(1); });
  const t = performance.now();
  const ff = new FontFace('PerfFont', 'url(/assets/fonts/LXGWWenKai-Regular.ttf)');
  await ff.load();
  out.fontface_load_ms = +(performance.now() - t).toFixed(1);
  document.fonts.add(ff);
  await document.fonts.ready;
  out.fonts_ready_ms = +(performance.now() - T0).toFixed(1);
  out.entries = performance.getEntriesByType('resource')
    .filter(e => /LXGWWenKai/.test(e.name))
    .map(e => ({ dur: +e.duration.toFixed(1), start: +e.startTime.toFixed(1),
                 size: e.encodedBodySize || e.transferSize || 0,
                 fetchStart: +e.fetchStart.toFixed(1), responseEnd: +e.responseEnd.toFixed(1) }));
  // 首次用该字体做布局（触发字形栅格化）
  const d = document.createElement('div');
  d.style.cssText = 'font-family:PerfFont;font-size:16px;position:absolute;left:-9999px';
  d.textContent = '窗外风把纸页吹得响了一下。小满把杯子挪开，示意我坐近一点。';
  const t2 = performance.now();
  document.body.appendChild(d);
  d.getBoundingClientRect();
  out.first_layout_ms = +(performance.now() - t2).toFixed(1);
  d.remove();
  return JSON.stringify(out);
})()
"""

FONTPAGE_HTML = """<!doctype html><meta charset="utf-8">
<title>font perf</title>
<style>html,body{margin:0;background:#111;color:#ddd}</style>
<h1 style="font-family:'LXGW WenKai'">字体加载实测</h1>
<div style="font-family:'LXGW WenKai';font-size:20px">窗外风把纸页吹得响了一下。</div>
"""


def wf(p, s):
    Path(p).write_text(s, encoding="utf-8")


def main():
    serve()
    wf(FONTPAGE, FONTPAGE_HTML)
    edge = launch_edge()
    out = {}
    try:
        # ---- 阶段 1：字体页（http，能拿 resource timing） ----
        ws1 = new_target("about:blank")
        c1 = CDP(ws1)
        c1.send("Page.enable")
        c1.send("Runtime.enable")
        c1.send("Page.navigate", {"url": "http://127.0.0.1:%d/tools/_perf_fontpage.html" % PORT})
        time.sleep(2.0)
        try:
            out["font_page"] = json.loads(c1.eval(FONT_MEASURE))
        except Exception as e:
            out["font_page"] = {"err": repr(e)[:400]}
        c1.close()

        # ---- 阶段 2：真 UI 页（file:// + mock 桥） ----
        ws2 = new_target("about:blank")
        c2 = CDP(ws2)
        c2.send("Page.enable")
        c2.send("Runtime.enable")
        c2.send("Page.addScriptToEvaluateOnNewDocument", {"source": MOCK})
        url = Path(UI / "index.html").as_uri()
        c2.send("Page.navigate", {"url": url})
        # 等 readyState complete
        for _ in range(120):
            time.sleep(0.25)
            try:
                if c2.eval("document.readyState", await_promise=False) == "complete":
                    break
            except Exception:
                pass
        time.sleep(1.0)
        out["ui_page"] = json.loads(c2.eval(MEASURE))
        out["console"] = [e for e in c2.events if e.get("method") in
                          ("Runtime.consoleAPICalled", "Runtime.exceptionThrown")][:12]
        c2.close()
    finally:
        try:
            edge.terminate()
            edge.wait(timeout=8)
        except Exception:
            try:
                edge.kill()
            except Exception:
                pass
        try:
            FONTPAGE.unlink()
        except Exception:
            pass
        shutil.rmtree(PROFILE, ignore_errors=True)

    print(json.dumps(out, ensure_ascii=False, indent=2))
    outp = ROOT / "tools" / "_perf_out.json"
    outp.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n[saved] %s" % outp)


if __name__ == "__main__":
    main()
