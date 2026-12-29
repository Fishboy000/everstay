/* Bridge 抽象层（双端方案）
   桌面实现 = pywebview js_api（file://）；手机实现 = HTTP Transport（http(s)://）。
   app.js 只依赖本 Bridge，绝不直接碰 pywebview / fetch / 127.0.0.1。 */
window.Bridge = (() => {
  const isDesktop = location.protocol === 'file:';

  /* ============ 桌面实现（pywebview） ============ */
  if(isDesktop){
    let _api = null;
    let _readyFlag = false;
    const _wait = [];
    const caps = {
      winControls: true, resize: true,
      aggregate: true, proactive: true, autostart: true,
      facesLocal: true, statusPill: true, memPanel: true, paramPanel: true, soundPicker: true,
      mobileSwitch: true, warp: true, qqPanel: true,
      imageSend: true,          // 2026-12-26 看图：桌面窗口「线上线」可发图（穿越线隐藏入口）
      update: true,             // 2026-12-28 软件内更新：设置→通用「检查更新 / 立即更新」（仅桌面端）
    };
    window.addEventListener('pywebviewready', () => {
      _api = (window.pywebview && window.pywebview.api) || null;
      _readyFlag = true;
      _wait.splice(0).forEach(cb => { try{ cb(); }catch(_){} });
    });
    function ready(cb){
      if(_readyFlag){ try{ cb(); }catch(_){} }
      else _wait.push(cb);
    }
    function isReady(){ return _readyFlag; }
    function _call(name, ...args){
      if(_api && typeof _api[name] === 'function'){
        try{
          const a = args.filter(x => x !== undefined);
          return a.length ? _api[name](...a) : _api[name]();
        }catch(e){ return Promise.resolve(null); }
      }
      return Promise.resolve(null);
    }
    const faceUrl = id => '../assets/faces/' + id + '.png';
    return {
      caps, ready, isReady,
      log_js_error:        (m, s) => _call('log_js_error', m, s),
      get_init:            () => _call('get_init'),
      load_history:        (tail) => _call('load_history', tail),
      send_text:           (t, r) => _call('send_text', t, r ? JSON.stringify(r) : null),   // r = {who,text} 引用回复（JSON 字符串，pywebview 对象传参不可靠）
      send_image:          (d) => _call('send_image', d),                                  // d = data URL；返回 {ok, error?}
      request_status:      () => _call('request_status'),
      list_faces:          () => _call('list_faces'),
      get_recent_faces:    () => _call('get_recent_faces'),
      push_recent_face:    (id) => _call('push_recent_face', id),
      clear_recent_faces:  () => _call('clear_recent_faces'),
      face_url:            faceUrl,
      copy_text:           (t) => _call('copy_text', t),
      set_theme:           (p) => _call('set_theme', p),
      set_accent:          (a) => _call('set_accent', a),
      set_time_sep:        (m) => _call('set_time_sep', m),
      set_zoom:            (d) => _call('set_zoom', d),
      set_hotkey:          (n, c) => _call('set_hotkey', n, c),
      get_hotkeys:         () => _call('get_hotkeys'),
      reset_hotkeys:       () => _call('reset_hotkeys'),
      save_draft:          (t) => _call('save_draft', t),
      set_notify:          (n, s, t) => _call('set_notify', n, s, t),
      set_autostart:       (b) => _call('set_autostart', b),
      get_mobile:          () => _call('get_mobile'),
      set_mobile:          (b) => _call('set_mobile', b),
      flush_now:           () => _call('flush_now'),
      retry_timeout:       () => _call('retry_timeout'),
      start_brain:         () => _call('start_brain'),
      open_log:            () => _call('open_log'),
      update_check:        () => _call('update_check'),
      update_apply:        (confirmRules, skipRules) => _call('update_apply', !!confirmRules, !!skipRules),
      guide_chapters:      () => _call('guide_chapters'),
      guide_ask:           (q, history) => _call('guide_ask', q, history ? JSON.stringify(history) : ''),
      get_win_rect:        () => _call('get_win_rect'),
      get_win_size:        () => _call('get_win_size'),
      move_to:             (x, y) => _call('move_to', x, y),
      set_rect:            (x, y, w, h) => _call('set_rect', x, y, w, h),
      resize_win:          (w, h) => _call('resize_win', w, h),
      minimize:            () => _call('minimize'),
      close:               () => _call('close'),
      recall_message:      (seq) => _call('recall_message', seq),
      set_agg_ms:          (sec) => _call('set_agg_ms', sec),
      set_ui_mode:         (m) => _call('set_ui_mode', m),
      get_ui_mode:         () => _call('get_ui_mode'),
      set_window_title:    (t) => _call('set_window_title', t),
      page_ready:          () => _call('page_ready'),
      poll_events:         (since) => null,   // 阶段4：桌面=文件轮询
      mem_get_overview:    () => _call('mem_get_overview'),
      mem_recall:          (t) => _call('mem_recall', t),
      mem_open_viz:        () => _call('mem_open_viz'),
      mem_entries:         () => _call('mem_entries'),
      mem_board:           () => _call('mem_board'),
      mem_board_apply:     (ops) => _call('mem_board_apply', ops),
      // 大脑参数面板
      get_params:          () => _call('get_params'),
      set_params:          (p) => _call('set_params', p),
      get_brain_status:    () => _call('get_brain_status'),
      restore_backup:      (k) => _call('restore_backup', k),
      get_voice_state:     () => _call('get_voice_state'),
      // 插件表（界面插件化 · 地基）
      get_plugins:          () => _call('get_plugins'),
      set_plugin_enabled:   (id, enabled) => _call('set_plugin_enabled', id, enabled),
      set_plugin_order:     (order) => _call('set_plugin_order', order),
      get_plugin_states:    () => _call('get_plugin_states'),
      get_plugin_config:    (id) => _call('get_plugin_config', id),
      set_plugin_config:    (id, config) => _call('set_plugin_config', id, config),
      save_plugin_asset:    (id, name, b64, oldName) => _call('save_plugin_asset', id, name, b64, oldName),
      // QQ 链路面板（2026-09-25；2026-10-17 双入口：qq_start 带 lane）
      qq_qr:                () => _call('qq_qr'),
      qq_status:            () => _call('qq_status'),
      qq_start:             (lane) => _call('qq_start', lane || 'napcat'),
      qq_stop:              () => _call('qq_stop'),
      qq_set_agg:           (sec) => _call('qq_set_agg', sec),
      open_qq_admin:        () => _call('open_qq_admin'),
      list_sounds:           () => _call('list_sounds'),
      get_sound:             () => _call('get_sound'),
      set_sound:             (n) => _call('set_sound', n),
      preview_sound:         (n) => _call('preview_sound', n),
    };
  }

  /* ============ 手机实现（HTTP Transport，http(s):// 同源） ============ */
  const caps = {
    winControls: false, resize: false,
    aggregate: true, proactive: false, autostart: false,   // 聚合：与 PC 端一致（多条攒一批发）
    facesLocal: true, statusPill: true, memPanel: false, paramPanel: false, soundPicker: false,
    mobileSwitch: false, warp: true,      // 穿越（2026-09-19 手机端同步）：入口开放 + 后端 /api/ui_mode
    imageSend: false,                    // 手机端（局域网浏览器）暂时没有发图接口
    update: false,                       // 软件更新只走桌面端（手机端不显示更新区）
  };

  let lastSeq = 0;   // 增量轮询游标（jsonl seq）
  let pending = [];  let aggTimer = null;   // 手机端聚合：待发队列 + 倒计时
  let aggMs = 15000;                        // 聚合发送等待(ms)，init 时从桌面配置同步
  const _App = () => window.App || null;

  /* 手机端自己发出的消息先在本地渲染：把 CQ 表情码拆成 tokens，
     否则 appendMsg 只收到 [['text', 原文]]，表情会显示成 [CQ:face,id=…] 原文。
     与服务端 tokenize_text 保持同样的 face/record/其他 CQ 处理口径。 */
  function _outgoingTokens(text){
    const src = String(text == null ? '' : text);
    const out = [];
    const re = /\[(?:CQ|citation):face\b[^\]]*\]|\[CQ:record\b[^\]]*\]/gi;
    let pos = 0;
    let m;
    while((m = re.exec(src))){
      if(m.index > pos){
        const chunk = src.slice(pos, m.index).replace(/\[CQ:[^\[\]]*\]/gi, '');
        if(chunk) out.push(['text', chunk]);
      }
      const seg = m[0];
      if(/^\[CQ:record\b/i.test(seg)){
        const fm = /\bfile\s*=\s*([^,\]]+)/i.exec(seg);
        out.push(fm && fm[1].trim() ? ['audio', fm[1].trim()] : ['text', '[语音]']);
      }else{
        const fm = /\bid\s*=\s*(\d+)/i.exec(seg);
        out.push(['face', fm ? fm[1] : '?']);
      }
      pos = m.index + seg.length;
    }
    const tail = src.slice(pos).replace(/\[CQ:[^\[\]]*\]/gi, '');
    if(tail) out.push(['text', tail]);
    const merged = [];
    for(const tk of out){
      if(tk[0] === 'text' && merged.length && merged[merged.length - 1][0] === 'text'){
        merged[merged.length - 1][1] += tk[1];
      }else{
        merged.push(tk);
      }
    }
    return merged.length ? merged : [['text', '']];
  }

  /* ---- M1 鉴权（2026-10-21）：token 存 localStorage，随请求头 X-XC-Token 发 ----
     ⛔ 不进 URL query：服务端 log_message 记的是请求行，token 会明文落进 mobile_server.log。 */
  let token = '';
  try{ token = localStorage.getItem('xc_token') || ''; }catch(_){ token = ''; }

  function needPin(){
    const g = document.getElementById('pinGate');
    if(!g || !g.hidden) return;                  /* 已显示就不重复弹（首屏会并发多个 401） */
    g.hidden = false;
    const i = document.getElementById('pinInput');
    if(i){ i.value = ''; setTimeout(()=>{ try{ i.focus(); }catch(_){} }, 60); }
    const e = document.getElementById('pinErr');
    if(e) e.textContent = '';
  }

  async function submitPin(){
    const i = document.getElementById('pinInput');
    const e = document.getElementById('pinErr');
    const pin = String((i && i.value) || '').replace(/\D/g, '').slice(0, 6);
    if(pin.length !== 6){ if(e) e.textContent = '请输入 6 位数字'; return; }
    try{
      const r = await fetch('/api/auth', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({pin: pin}),
      });
      if(r.status === 429){ if(e) e.textContent = '试错太多次，请 5 分钟后再试'; return; }
      const d = await r.json().catch(()=>({}));
      if(r.ok && d && d.token){
        token = d.token;
        try{ localStorage.setItem('xc_token', token); }catch(_){}
        location.reload();                       /* 整页重来：首屏所有请求都带新 token */
        return;
      }
      if(e) e.textContent = 'PIN 不对';
    }catch(_){ if(e) e.textContent = '连不上服务'; }
  }

  function _bindPinGate(){
    const b = document.getElementById('pinGo');
    if(b) b.addEventListener('click', submitPin);
    const i = document.getElementById('pinInput');
    if(i) i.addEventListener('keydown', (ev) => { if(ev.key === 'Enter') submitPin(); });
  }
  if(document.readyState === 'loading') document.addEventListener('DOMContentLoaded', _bindPinGate);
  else _bindPinGate();

  async function _j(url, opt){
    opt = opt || {};
    opt.headers = Object.assign({}, opt.headers || {}, {'X-XC-Token': token || ''});
    const r = await fetch(url, opt);
    if(r.status === 401){ needPin(); throw new Error('unauthorized'); }
    return r.json();
  }
  return {
    caps,
    ready(cb){ cb(); },          // 手机无桥等待，立即可用
    isReady(){ return true; },
    log_js_error(m, s){ try{ fetch('/api/health'); }catch(_){} },
    get_init: async function(){
      const d = await _j('/api/init');
      if(d && d.agg_ms != null) aggMs = d.agg_ms;
      return d;
    },
    load_history:  (tail) => _j('/api/history?tail=' + (tail || 80)),   // {items, last_seq}
    async flushBatch(){
      clearTimeout(aggTimer); aggTimer = null;
      const A = _App();
      if(!A) return;
      const items = pending.slice(); pending = [];
      A.endAgg();
      if(!items.length) return;  // 修复：texts 未定义（ReferenceError），手机端聚合发送从未真正发出过
      A.typing(true);
      try{
        const ctrl = new AbortController();
        const timer = setTimeout(() => ctrl.abort(), 100000);
        const data = await _j('/api/chat_batch', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({items}),
          signal: ctrl.signal,
        });
        clearTimeout(timer);
        if(A) A.typing(false);
        if(!A) return;
        if(data.error){
          A.appendSys('（出错：' + data.error + '）', true);
          A.setStatus('err', '出错');
          return;
        }
        const toks = data.tokens || [];
        const interval = Math.min((data.interval || 2) * 1000, 3000);
        for(let i = 0; i < toks.length; i++){
          if(i > 0) await new Promise(r => setTimeout(r, interval));
          A.appendMsg('ai', toks[i], (data.ts || new Date().toISOString()));
        }
        if(data.dt) A.setStatus('ok', data.dt + 's');
        if(data.seq && data.seq > lastSeq) lastSeq = data.seq;
      }catch(e){
        if(A){ A.typing(false);
          A.appendSys(e.name === 'AbortError' ? '（回复超时，稍后再试）' : '（网络错误：' + e.message + '）', true);
          A.setStatus('off', '网络错误');
        }
      }
    },
    send_text: async function(text, reply){
      const A = _App();
      if(!A || !text) return true;
      const r = (reply && String(reply.text || '').trim()) ? {who: reply.who || 'ai', text: String(reply.text)} : null;
      const seq = 'm' + Date.now() + Math.random().toString(36).slice(2, 6);   // 撤回标识（发送中）
      try{
        A.appendMsg('me', _outgoingTokens(text), new Date().toISOString(), r, text, seq);  // 立即显示自己的消息（表情也按 token 渲染）
      }catch(e){ console.warn('[bridge] appendMsg 上屏失败：', e); }
      A.clearInput();                                                  // 无论上屏是否异常都清空输入框
      /* 手机端发送按钮/软键盘回车会把 contenteditable 的焦点抢走，键盘随之收起。
         在同一次点击手势里把焦点还给输入框，保持输入框和键盘常驻；
         再补一个 0ms 兜底，处理个别浏览器 click 结束后才真正 blur 的情况。 */
      try{ A.focusInput(); }catch(_){}
      setTimeout(() => { try{ A.focusInput(); }catch(_){} }, 0);
      pending.push({seq, text, reply_to: r});
      A.beginAgg(aggMs);
      clearTimeout(aggTimer); aggTimer = null;
      if(aggMs > 0){                      // 0 = 不限时：不自动发，等「立即发送」/Ctrl+Enter
        aggTimer = setTimeout(() => { aggTimer = null; Bridge.flushBatch(); }, aggMs);
      }
      return true;
    },
    send_image: async function(){
      return {ok: false, error: '手机端（浏览器）暂时不支持发图，请用电脑窗口或 QQ'};
    },
    request_status: async function(){
      try{
        const s = await _j('/api/status');
        const A = _App();
        if(A && s){
          A.setStatus(s.brain ? 'ok' : 'off', s.text || '在线中');
          A.setStartEnabled(false);     // 手机直连 brain，无需启动按钮
          A.setFlashEnabled(true);      // 手机聚合：显示「立即发送」
          A.setSendEnabled(true);       // 手机直连：始终可发送
        }
      }catch(e){ console.warn('[bridge] request_status 刷新状态失败：', e); }
    },
    list_faces:      () => _j('/api/faces'),
    get_recent_faces:() => Promise.resolve([]),
    push_recent_face:(id) => Promise.resolve([]),
    clear_recent_faces:() => Promise.resolve([]),
    face_url:        id => '/faces/' + id + '.png',
    copy_text: async function(t){
      try{
        if(navigator.clipboard && navigator.clipboard.writeText){
          await navigator.clipboard.writeText(t);
          return true;
        }
      }catch(e){ console.warn('[bridge] clipboard 写入失败：', e); }
      try{
        const ta = document.createElement('textarea');
        ta.value = t; ta.style.position = 'fixed'; ta.style.opacity = '0';
        document.body.appendChild(ta); ta.select();
        const ok = document.execCommand('copy');
        ta.remove();
        return !!ok;
      }catch(_){ return false; }
    },
    set_theme:    (p) => Promise.resolve(p),       // 本地生效（app.js then 里 applyTheme）
    set_accent:   (a) => Promise.resolve(a),
    set_time_sep: (m) => Promise.resolve(m),
    set_zoom:     () => Promise.resolve(1),
    set_hotkey:   () => Promise.resolve(null),
    get_hotkeys:  () => Promise.resolve(null),
    reset_hotkeys:() => Promise.resolve(null),
    save_draft:   () => Promise.resolve(null),     // 手机无草稿持久化
    set_notify:   () => Promise.resolve(null),
    set_autostart:() => Promise.resolve(null),
    recall_message: async function(seq){
      const i = pending.findIndex(x => String(x.seq) === String(seq));
      if(i < 0) return {ok: false, err: '消息已发送，无法撤回'};
      pending.splice(i, 1);
      if(pending.length === 0){                        // 撤回最后一条：停掉聚合倒计时
        clearTimeout(aggTimer); aggTimer = null;
        const A = _App(); if(A) A.endAgg();
      }
      return {ok: true, seq: String(seq)};
    },
    flush_now:    () => Bridge.flushBatch(),       // 立即发送聚合批次
    retry_timeout:() => Promise.resolve(null),
    start_brain:  () => Promise.resolve(null),
    open_log:     () => Promise.resolve(null),
    guide_chapters: async function(){
      try{ return await _j('/api/guide/chapters'); }
      catch(e){ return {ok: false, error: '指南读取失败：' + ((e && e.message) || e)}; }
    },
    guide_ask: async function(q, history){
      try{
        return await _j('/api/guide/ask', {
          method: 'POST',
          headers: {'Content-Type': 'application/json'},
          body: JSON.stringify({question: q, history: history || []}),
        });
      }catch(e){ return {ok: false, error: '指南助手暂时无法连接：' + ((e && e.message) || e)}; }
    },
    get_win_rect: () => Promise.resolve(null),
    get_win_size: () => Promise.resolve(null),
    move_to:      () => Promise.resolve(null),
    set_rect:     () => Promise.resolve(null),
    resize_win:   () => Promise.resolve(null),
    minimize:     () => Promise.resolve(null),
    close:        () => Promise.resolve(null),
    set_ui_mode: async function(m){
      try{
        const d = await _j('/api/ui_mode', {method:'POST',
          headers:{'Content-Type':'application/json'}, body: JSON.stringify({mode: m})});
        return !!(d && d.ok);   // 契约：布尔「服务端是否真写盘」（写失败⇒false，setWorld 据此回退界面）
      }catch(e){   // F4(2026-10-12)：原空 catch ⇒ 手机端网络/写盘失败全静默（UI 静默失败）
        try{ console.warn('[bridge] set_ui_mode(' + m + ') 失败：', e); }catch(_){}
        return false;   // 调用方 setWorld 据此回退界面并提示
      }
    },
    get_ui_mode: async function(){
      try{ const d = await _j('/api/ui_mode'); return (d && d.mode) || ''; }   // 空串交给前端按 world.default_mode 兜底
      catch(_){ return ''; }
    },
    set_window_title: (t) => { try{ document.title = t; }catch(_){} return Promise.resolve(null); },
    reload_on_mode: async function(){      // 切世界后按新 mode 重载历史（桌面端由 Python post 完成）
      try{
        const d = await _j('/api/history?tail=80');
        const A = _App();
        if(A && d && d.items) A.reloadItems(d.items);
      }catch(e){ console.warn('[bridge] reload 历史失败：', e); }
    },
    page_ready:   () => Promise.resolve(true),
    poll_events:  () => null,                       // 阶段4：/api/events
    start_poll: function(last, onItems){
      lastSeq = Math.max(0, last || 0);
      const tick = async () => {
        try{
          const d = await _j('/api/history?tail=500&after=' + lastSeq);
          if(!d || !d.items) return;
          if(d.items.length && onItems){
            const list = (d.items[0] && d.items[0].t === 'sep') ? d.items.slice(1) : d.items;
            if(list.length) list.forEach(it => onItems(it));
          }
          if(d.last_seq > lastSeq) lastSeq = d.last_seq;
        }catch(e){ console.warn('[bridge] 轮询历史失败：', e); }
      };
      tick();
      setInterval(tick, 3000);
    },
    mem_get_overview: () => Promise.resolve(null),  // 记忆面板仅桌面
    mem_recall:       () => Promise.resolve(null),
    mem_open_viz:     () => Promise.resolve(null),
    mem_entries:    () => Promise.resolve(null),
    mem_board:      () => Promise.resolve(null),
    mem_board_apply: () => Promise.resolve(null),
    // 大脑参数面板（仅桌面；手机不渲染入口，占位防 undefined）
    get_params:      () => Promise.resolve(null),
    set_params:      () => Promise.resolve(null),
    get_brain_status:() => Promise.resolve(null),
    restore_backup:  () => Promise.resolve(null),
    // 插件表（界面插件化 · 地基）：手机端仅桌面可管理，占位防 undefined
    get_plugins:      () => Promise.resolve(null),
    set_plugin_enabled:() => Promise.resolve(null),
    set_plugin_order: () => Promise.resolve(null),
    get_plugin_states:() => Promise.resolve(null),
    // 插件通用配置/素材：手机端不持久化，返回 null ⇒ 插件内降级为仅本次会话生效
    get_plugin_config: () => Promise.resolve(null),
    set_plugin_config: () => Promise.resolve(null),
    save_plugin_asset: () => Promise.resolve(null),
    // QQ 链路面板（仅桌面；手机声明"不支持"而不是崩）。qq_start 忽略 lane 参数：手机端一律不支持
    qq_qr:          () => Promise.resolve({unsupported: true, url: '', ts: 0}),
    qq_status:      () => Promise.resolve({unsupported: true, error: '手机端不支持 QQ 链路管理'}),
    qq_start:       () => Promise.resolve({unsupported: true, error: '手机端不支持 QQ 链路管理'}),
    qq_stop:        () => Promise.resolve({unsupported: true, error: '手机端不支持 QQ 链路管理'}),
    qq_set_agg:     () => Promise.resolve({unsupported: true, error: '手机端不支持 QQ 链路管理'}),
    open_qq_admin:  () => Promise.resolve(null),
    list_sounds:   () => Promise.resolve([]),
    get_sound:     () => Promise.resolve(null),
    set_sound:     () => Promise.resolve(null),
    preview_sound: () => Promise.resolve(null),
  };
})();
