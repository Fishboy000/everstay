
/* JS 异常上报（优化清单第1项）：onerror + unhandledrejection → Bridge.log_js_error → sim_web.log
   桥未就绪时静默（Bridge 判空）；上报本身 try 包住，绝不干扰页面 */
window.addEventListener('error', e => {
  try{
    Bridge.log_js_error(e.message || 'error',
      (e.error && e.error.stack) || (e.filename + ':' + e.lineno));
  }catch(_){}
});
window.addEventListener('unhandledrejection', e => {
  try{
    Bridge.log_js_error('unhandledrejection: ' +
      ((e.reason && e.reason.message) || e.reason || ''),
      (e.reason && e.reason.stack) || '');
  }catch(_){}
});
/* 快捷键（优化清单第4项）：3 项可配置（Python 侧持久化），其余固定只读 */
const DEFAULT_HOTKEYS = {
  ctrl_enter:   {key:'Enter', ctrl:true,  shift:false, alt:false},
  toggle_theme: {key:'T',     ctrl:true,  shift:true,  alt:false},
  open_settings:{key:',',     ctrl:true,  shift:false, alt:false},
  toggle_hero:  {key:'Tab',   ctrl:false, shift:false, alt:false},
  toggle_faces: {key:'`',    ctrl:true,  shift:false, alt:false},
};
const HOTKEY_LABELS = { ctrl_enter:'立即发送', toggle_theme:'切换主题', open_settings:'打开设置', toggle_hero:'唤出/收起人物卡', toggle_faces:'开关表情栏' };
const FIXED_HOTKEYS = [
  {label:'发送',                 combo:{key:'Enter',  ctrl:false, shift:false, alt:false}},
  {label:'换行',                 combo:{key:'Enter',  ctrl:false, shift:true,  alt:false}},
  {label:'关闭面板 / 退出多选',  combo:{key:'Escape', ctrl:false, shift:false, alt:false}},
  {label:'搜索聊天记录',         combo:{key:'F',      ctrl:true,  shift:false, alt:false}},
  {label:'缩放字号',             combo:{key:'滚轮',   ctrl:true,  shift:false, alt:false}},
];
let hotkeys = JSON.parse(JSON.stringify(DEFAULT_HOTKEYS));
function comboStr(c){
  return (c.ctrl?'Ctrl+':'') + (c.shift?'Shift+':'') + (c.alt?'Alt+':'') + c.key;
}
function matchCombo(e, c){
  let k = String(c.key).toLowerCase();
  let ek = String(e.key || '').toLowerCase();
  if(ek === '·') ek = '`';                       // 中文输入法下反引号键输出 ·
  if(ek === 'process' && (e.keyCode === 192 || e.which === 192)) ek = '`';  // IME 拦截时按键码兜底
  if(k === '·') k = '`';
  return !!e.ctrlKey === !!c.ctrl && !!e.shiftKey === !!c.shift && !!e.altKey === !!c.alt
    && ek === k;
}
function cycleTheme(){
  const order = ['dark','light','system'];
  const cur = order.includes(themePref) ? themePref : 'dark';
  const next = order[(order.indexOf(cur)+1) % order.length];
  Bridge.set_theme(next).then(()=>applyTheme(next)).catch(_bridgeFail);
}
function handleHotkey(e){
  // 多选模式下 Ctrl+C = 复制分享（普通模式不拦截，走默认复制）
  if(selMode && selected.size && e.ctrlKey && !e.shiftKey && !e.altKey && String(e.key||'').toLowerCase() === 'c'){
    e.preventDefault(); copySelected(); return true;
  }
  if(matchCombo(e, hotkeys.ctrl_enter)){
    e.preventDefault();
    Promise.resolve(fire()).then(()=>{ Bridge.flush_now(); });   // 输入框里还没按回车的那句（及暂存图）也先入队，等异步发完再冲刷
    return true;
  }
  if(matchCombo(e, hotkeys.toggle_theme)){ e.preventDefault(); cycleTheme(); return true; }
  if(matchCombo(e, hotkeys.open_settings)){ e.preventDefault(); openSettings(); return true; }
  if(hotkeys.toggle_hero && matchCombo(e, hotkeys.toggle_hero)){ e.preventDefault(); toggleHero(); return true; }
  if(hotkeys.toggle_faces && matchCombo(e, hotkeys.toggle_faces)){ e.preventDefault(); toggleFacePanel(); return true; }
  return false;
}
function refreshHotkeyTitles(){
  const s = document.getElementById('send'); if(s) s.title = '发送 (Enter)';
  const f = document.getElementById('flash'); if(f) f.title = '立即发送 (' + comboStr(hotkeys.ctrl_enter) + ')';
  const bs = document.getElementById('bset'); if(bs) bs.title = '设置 (' + comboStr(hotkeys.open_settings) + ')';
  const zp = document.getElementById('zplus'); if(zp) zp.title = '放大 (Ctrl+滚轮↑)';
  const zm = document.getElementById('zminus'); if(zm) zm.title = '缩小 (Ctrl+滚轮↓)';
}
let recording = null;
function renderHkList(){
  const box = document.getElementById('hklist');
  if(!box) return;
  let h = '';
  FIXED_HOTKEYS.forEach(f => {
    h += `<div class="hkrow"><span class="hk-name">${esc(f.label)}</span><span class="hk-combo">${esc(comboStr(f.combo))}</span><span class="hk-fixed-tag">固定</span></div>`;
  });
  Object.keys(DEFAULT_HOTKEYS).forEach(name => {
    h += `<div class="hkrow"><span class="hk-name">${esc(HOTKEY_LABELS[name]||name)}</span>` +
         `<span class="hk-combo" id="hk-combo-${name}">${esc(comboStr(hotkeys[name]))}</span>` +
         `<button class="sbtn hkrec" data-name="${name}" id="hkrec-${name}">录制</button></div>`;
  });
  box.innerHTML = h;
  box.querySelectorAll('.hkrec').forEach(b => b.addEventListener('click', () => startRecord(b.dataset.name)));
}
function startRecord(name){
  cancelRecord();
  const btn = document.getElementById('hkrec-' + name);
  btn.textContent = '按下新组合…'; btn.classList.add('on');
  recording = {name, btn, timer: setTimeout(cancelRecord, 8000)};
}
function cancelRecord(){
  if(!recording) return;
  clearTimeout(recording.timer);
  recording.btn.textContent = '录制';
  recording.btn.classList.remove('on');
  recording = null;
}
function finishRecord(name, combo){
  for(const f of FIXED_HOTKEYS){
    if(f.combo.key.toLowerCase() === combo.key.toLowerCase()
       && f.combo.ctrl === combo.ctrl && f.combo.shift === combo.shift && f.combo.alt === combo.alt){
      toast('与「' + f.label + '」冲突，未保存'); cancelRecord(); return;
    }
  }
  for(const n of Object.keys(DEFAULT_HOTKEYS)){
    if(n === name) continue;
    const c = hotkeys[n];
    if(c.key.toLowerCase() === combo.key.toLowerCase()
       && c.ctrl === combo.ctrl && c.shift === combo.shift && c.alt === combo.alt){
      toast('与「' + (HOTKEY_LABELS[n]||n) + '」重复，未保存'); cancelRecord(); return;
    }
  }
  Bridge.set_hotkey(name, combo).then(r => {
    if(r && r.ok && r.hotkeys) hotkeys = r.hotkeys;
    else toast((r && r.err) || '保存失败');
    renderHkList(); refreshHotkeyTitles(); cancelRecord();
  }).catch(_bridgeFail);
}
window.addEventListener('keydown', e => {
  if(recording){
    e.preventDefault(); e.stopPropagation();
    if(e.key === 'Escape'){ cancelRecord(); return; }
    const isMod = e.ctrlKey || e.shiftKey || e.altKey || e.metaKey;
    if(!isMod && e.key !== 'Tab' && e.key !== '`' && e.key !== '·'){ toast('需带修饰键（Ctrl/Shift/Alt）；Tab 与反引号键是可录的单键'); cancelRecord(); return; }
    finishRecord(recording.name, {key: e.key, ctrl: e.ctrlKey, shift: e.shiftKey, alt: e.altKey});
    return;
  }
  handleHotkey(e);
});
let AVA = "avatar/default_avatar.png";   // 默认头像；get_init 下发实例头像后覆盖（开源解耦 W4）
let NICK_ME = '示例用户', NICK_AI = '小满', PROFILE = '';
// 昵称由 get_init 覆盖（对齐 sim_chat.pyw NICK_ME/NICK_AI，改昵称只改一处）
const feed = document.getElementById('feed');
const msgs = document.getElementById('msgs');
const inp  = document.getElementById('inp');
const send = document.getElementById('send');
const box  = document.getElementById('box');
const pill = document.getElementById('pill');
const pilltext = document.getElementById('pilltext');
const tname  = document.getElementById('tname');
const hcName = document.getElementById('hcName');
/* 人物卡：点击侧栏头像打开，✕/点外/Esc 关闭 */
const herocard = document.getElementById('herocard');
const hcmask = document.getElementById('hcmask');
function openHero(){ herocard.classList.add('on'); hcmask.classList.add('on'); }
function closeHero(){ herocard.classList.remove('on'); hcmask.classList.remove('on'); }
function toggleHero(){ herocard.classList.contains('on') ? closeHero() : openHero(); }
/* 撤回（发送间隙）：仅对"发送中"消息生效，后端校验是否仍在聚合缓冲 */
function recallMsg(seq, btn){
  if(!seq || !Bridge.recall_message) return;
  Bridge.recall_message(seq).then(r => {
    if(r && r.ok){
      const row = btn.closest('.row');
      if(row){
        const plain = row.querySelector('.bbl .txt') ? row.querySelector('.bbl .txt').textContent : '';
        row.classList.add('recalled');
        const bbl = row.querySelector('.bbl');
        if(bbl) bbl.innerHTML = '<span class="recalled-txt">你撤回了一条消息</span>';
        const rb = row.querySelector('.recall'); if(rb) rb.remove();
        if(plain){ inp.innerHTML = renderDraftToEdit(plain); inp.focus(); sync(); }
      }
      toast('已撤回，可重新编辑');
    }else{
      const msg = (r && r.err) || '无法撤回';
      toast(msg);
      if(r && r.err && msg.indexOf('已发送') >= 0){ try{ btn.remove(); }catch(_){} }   // 已发出的旧消息：收回失效按钮
    }
  }).catch(_bridgeFail);
}
/* 对话栏里的角色头像也是入口（消息动态渲染，用事件委托） */
feed.addEventListener('click', e => {
  if(e.target.closest('.vtext')) return;          // 展开的原文区：不触发播放
  const au = e.target.closest('.audio');
  if(au){ e.stopPropagation(); toggleAudio(au); return; }
  const rb = e.target.closest('.recall');
  if(rb){ e.stopPropagation(); recallMsg(rb.dataset.seq, rb); return; }
  const av = e.target.closest('.av');
  if(av) openHero();
});
document.getElementById('ttava').addEventListener('click', openHero);
document.getElementById('hcclose').addEventListener('click', closeHero);
hcmask.addEventListener('click', closeHero);
document.addEventListener('keydown', e => { if(e.key === 'Escape') closeHero(); });

/* ---------- 世界模式（2026-12-27 世界形态；2026-12-28 一界改「线上/线下」）----------
   两界：online 这边线上 / sim_face 穿越线·那边在场 / sim_phone 小手机（那边异地）；
   一界（world.mode==='one'）：两条线 = sim_phone「线上」（没见面，手机线上聊天）/ sim_face「线下」（见面后当面互动）。
   形态配置由服务端 get_init().world 下发：{mode, allowed_modes, default_mode}。 */
const WORLD_FALLBACK = { mode:'two', allowed_modes:['online','sim_face','sim_phone'], default_mode:'online' };
let WORLD_CFG = Object.assign({}, WORLD_FALLBACK);
function _allowedModes(){ return (WORLD_CFG && Array.isArray(WORLD_CFG.allowed_modes) && WORLD_CFG.allowed_modes.length) ? WORLD_CFG.allowed_modes : WORLD_FALLBACK.allowed_modes; }
function _defaultMode(){ return (WORLD_CFG && WORLD_CFG.default_mode) || 'online'; }
function _isOneWorld(){ return !!(WORLD_CFG && WORLD_CFG.mode === 'one'); }
function _modeMediaOk(mode){ return _isOneWorld() ? (mode === 'sim_phone') : (mode === 'online'); }
let worldMode = _defaultMode();
let phoneOpen = false;
let uiHeartbeat = null;
function setWorld(mode, _revert){
  const prev = worldMode;        // F4(2026-10-12)：记住切换前的世界，供"服务端拒写"时回退
  const one = _isOneWorld();
  if(!_allowedModes().includes(mode)) mode = _defaultMode();
  worldMode = mode;
  document.body.classList.toggle('world-one', one);
  document.body.classList.toggle('world-sim', mode !== 'online');
  /* 2026-12-28：暖色（琥珀）只给「线下 / 那边」——一界线下=sim_face，两界非 online；
     一界线上（sim_phone）不再挂 world-warm，避免线上/线下同色 + 浅色主题被强改暗色 */
  document.body.classList.toggle('world-warm', one ? (mode === 'sim_face') : (mode !== 'online'));
  document.body.classList.toggle('mode-phone', mode === 'sim_phone');
  document.body.classList.toggle('mode-face', mode === 'sim_face');
  document.body.classList.toggle('line-online', one && mode === 'sim_phone');
  document.body.classList.toggle('line-offline', one && mode === 'sim_face');
  if(tname) tname.textContent = one
    ? (NICK_AI + (mode === 'sim_face' ? ' · 线下' : ' · 线上'))
    : ((mode === 'online') ? NICK_AI : '那边');
  if(inp){
    if(one) inp.setAttribute('placeholder', (mode === 'sim_face')
      ? ('当面跟 ' + NICK_AI + ' 说点什么…')
      : ('给 ' + NICK_AI + ' 发条消息…'));
    else inp.setAttribute('placeholder', '跟' + NICK_AI + '说点什么…');
  }
  if(window.WarpUI && WarpUI.applyMode) WarpUI.applyMode(mode);   // 控件显隐归插件自己（04 §2.1）
  if(window.BackgroundUI && BackgroundUI.applyMode) BackgroundUI.applyMode(mode);   // 聊天背景随线路切换（background 插件）
  if(!_modeMediaOk(mode) && stagedImgs.length) clearStaged();   // 切到不能发图的态：输入区暂存的照片作废
  phoneOpen = (mode === 'sim_phone' && !one);   // 一界：sim_phone 就用主窗口聊，不弹小手机浮层
  if(phoneOpen){ const pf = document.getElementById('pffeed'); if(pf) pf.innerHTML = feed.innerHTML; }   // 复用主界面当前消息（同一份历史）
  if(Bridge.set_window_title){
    let _t = NICK_AI;
    if(one){ _t = NICK_AI + (mode === 'sim_face' ? ' · 线下' : ' · 线上'); }
    else if(mode !== 'online'){ _t = NICK_AI + ' · 在那边'; }
    Bridge.set_window_title(_t);
  }
  if(Bridge.set_ui_mode){   // 返回值 = 服务端是否真写盘（桌面 True/False；手机 true/false）
    Promise.resolve(Bridge.set_ui_mode(mode)).then(ok => {
      if(!ok && worldMode === mode && !_revert){   // 被拒：QQ 链路在线时不许切互斥态 / 写盘失败
        toast(one
          ? '没切到线下：QQ 链路在线中，QQ 消息会按「线上聊天」处理，角色会以为你们不在一处，会穿帮。请先停止 QQ 再切。'
          : '没切到那边：QQ 链路在线中，QQ 消息会按线上状态处理，会穿帮。请先停止 QQ 再切。', 'err');
        if(prev !== mode) setWorld(prev, true);    // 回退界面（否则「界面切了、.ui_state.json 没写」）
      } else if(Bridge.reload_on_mode){
        // 手机端：**等写盘结果回来**再按新 mode 重载历史 —— 否则 GET /api/history 会抢在
        // POST /api/ui_mode 落盘前读到旧 world（并发读还会让写盘 os.replace 撞 WinError 5）
        Bridge.reload_on_mode();
      }
    }).catch(()=>{});
  } else if(Bridge.reload_on_mode){
    Bridge.reload_on_mode();   // 无写盘通道时仍按当前 world 重载一次
  }
  syncHeartbeat();
  if(feed && feed.children.length === 1 && feed.querySelector('.empty-hero')) _showEmptyHero();   // 空态欢迎屏跟随线路文案
  sync();
}
function syncHeartbeat(){
  if(uiHeartbeat){ clearInterval(uiHeartbeat); uiHeartbeat = null; }
  if(worldMode === 'online') return;                  // online 不启用心跳；setWorld 切回时已显式写过一次 online 覆盖残留 sim
  uiHeartbeat = setInterval(() => { if(Bridge.set_ui_mode) Bridge.set_ui_mode(worldMode); }, 30000);
}
document.addEventListener('visibilitychange', () => {           // 最小化节流补偿：回前台立即刷一次 mode
  if(!document.hidden && worldMode !== 'online' && Bridge.set_ui_mode) Bridge.set_ui_mode(worldMode);
});
function guardQqWarp(go, targetMode){
  /* §4.6 方向 B 前端拦截：QQ 链路在跑（bridge=3002）时拒绝切到和 QQ 互斥的态，提示原因先停 QQ。
     两界：online 才和 QQ 兼容，进 sim_face/sim_phone 都拦；
     一界：线上（sim_phone）本来就兼容 QQ，只拦切到线下见面（sim_face）。 */
  const one = _isOneWorld();
  const blockedMode = one ? (targetMode === 'sim_face') : (targetMode === 'sim_face' || targetMode === 'sim_phone');
  if(!blockedMode){ go(); return; }
  if(!Bridge.qq_status){ go(); return; }
  Bridge.qq_status().then(s => {
    if(s && s.bridge){
      alert(one
        ? '不能切到线下（见面）：QQ 链路在线中，QQ 消息会按「线上聊天」处理，角色会以为你们不在一处，和面对面的场景对不上（会穿帮）。\n请先停止 QQ 再切到线下。'
        : '不能进到那边（穿越线）：QQ 链路在线中，QQ 消息会按线上状态处理，角色会以为你不在身边，和当前场景对不上（会穿帮）。\n请先停止 QQ 再进穿越线。');
      return;
    }
    go();
  }).catch(e => {   // F4(2026-10-12)：读不到 QQ 状态仍放行（fail-open，不误困用户），但不再静默；
    try{ console.warn('[guardQqWarp] 读 QQ 状态失败，按放行处理：', e); }catch(_){}
    go();           //   真被服务端拒时，由 setWorld 的返回值检查兜底回退
  });
}
function enterSim(){ guardQqWarp(() => { closeHero(); setWorld('sim_face'); toast(_isOneWorld() ? '切到线下：见面了，当面聊' : '已经到那边了'); }, 'sim_face'); }
function exitSim(){ setWorld(_isOneWorld() ? 'sim_phone' : 'online'); toast(_isOneWorld() ? '切到线上：各自忙，用手机聊' : '回到这边'); }
function enterPhone(){ guardQqWarp(() => { setWorld('sim_phone'); toast(_isOneWorld() ? '切到线上：手机聊天' : '打开小手机'); }, 'sim_phone'); }
function exitPhone(){ setWorld('sim_face'); toast(_isOneWorld() ? '切到线下：见面了' : '收起小手机'); }
function toggleMeet(){ if(!_isOneWorld()) return; if(worldMode === 'sim_face') exitSim(); else enterSim(); }
window.WORLD_API = { isOne:_isOneWorld, cfg:() => WORLD_CFG, allowed:_allowedModes, defaultMode:_defaultMode, setWorld:setWorld, toggleMeet:toggleMeet };
const tstatus = document.getElementById('tstatus');
const aggrow = document.getElementById('aggrow');
const aggpill = document.getElementById('aggpill');
const flash = document.getElementById('flash');
const startbtn = document.getElementById('bstart');
const bface = document.getElementById('bface');
const bimg = document.getElementById('bimg');
const imgfile = document.getElementById('imgfile');
const imgstage = document.getElementById('imgstage');
if(bimg && !(Bridge.caps && Bridge.caps.imageSend)) bimg.style.display = 'none';   // 手机端浏览器暂无发图
const facepanel = document.getElementById('facepanel');
const facegrid = document.getElementById('facegrid');
const selbar = document.getElementById('selbar');
const selcount = document.getElementById('selcount');
const selcopy = document.getElementById('selcopy');
const ctxmenu = document.getElementById('ctxmenu');

let canSend = false;
let stagedImgs = [];        // 看图（2026-12-26）：输入区暂存的待发图片 [{id, dataUrl, name}]，随下一条一起发
let imgSending = false;     // 防重入：正在把暂存图片交给后端
let aggTimer = null;
let draftTimer = null;

function esc(s){ return String(s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
/* Bridge 调用失败提示：给 fire-and-forget 的 .then 链补 catch，防 unhandled rejection（静态体检 ★2） */
function _bridgeFail(e){ try{ toast('操作失败：' + ((e && e.message) || e), 'err'); }catch(_){} }
function toast(t, kind){
  const el = document.getElementById('toast');
  el.textContent = t;
  el.className = 'on' + (kind ? (' t-' + kind) : '');
  clearTimeout(el._h); el._h = setTimeout(()=>{ el.className = ''; }, kind === 'err' ? 2600 : 1800);
}

/* ---------- 渲染 ---------- */
/* ---------- 语音条（阶段2）：本地 wav → 可播放 URL ----------
   桌面 pywebview 走 file://；手机端（http 源）走服务端 /audio/<文件名>（阶段6，2026-10-11 已接）。 */
function audioUrl(p){
  const s = String(p == null ? '' : p);
  if(!s) return '';
  if(/^\/audio\//.test(s)) return s;   // 服务端签名 URL，原样放行（防二次编码：?e=&s= 会被 encodeURIComponent 毁掉）
  if(/^(?:https?|file|blob|data):/i.test(s)) return s;   // 已是 URL
  let u = s.replace(/\\/g, '/');
  if(/^[A-Za-z]:/.test(u)) u = '/' + u;                  // C:/… → /C:/…
  if(location.protocol === 'http:' || location.protocol === 'https:'){
    // 阶段6（2026-10-11）：手机端（http 源）走服务端 /audio/<文件名>。
    // 只取文件名；服务端还会再防一道穿越。桌面 pywebview 是 file: 源，不进这里 ⇒ 行为不变。
    return '/audio/' + encodeURIComponent(u.split('/').pop());
  }
  try{ return encodeURI('file://' + u); }catch(_){ return 'file://' + u; }
}
function renderAudio(p){
  const u = audioUrl(p);
  if(!u) return '<span class="audio broken" title="语音文件缺失">[语音]</span>';
  const src = esc(u);
  return `<span class="audio" role="button" tabindex="0" title="点击播放语音" data-src="${src}">`
       + `<span class="au-ic" aria-hidden="true"></span>`
       + `<span class="au-wave" aria-hidden="true"><i></i><i></i><i></i><i></i></span>`
       + `<span class="au-tag">语音</span>`
       + `<audio preload="metadata" src="${src}"></audio>`
       + `</span>`;
}
function renderVoice(p, title, text){
  /* 纯语音消息：气泡本身就是语音条（阶段4 追加 · 微信式带时长）。
     复用 .audio 的播放逻辑与媒体监听，.voice 只覆盖样式 + 加时长位。 */
  const u = audioUrl(p);
  if(!u) return '<div class="audio voice broken" title="语音文件缺失">[语音]</div>';
  const src = esc(u);
  return `<div class="audio voice" role="button" tabindex="0" title="${esc(title || '点击播放语音')}" data-src="${src}">`
       + `<span class="au-ic" aria-hidden="true"></span>`
       + `<span class="au-wave" aria-hidden="true"><i></i><i></i><i></i><i></i><i></i></span>`
       + `<span class="au-dur" aria-hidden="true"></span>`
       + `<div class="vtext">${esc(text||'')}</div>`
       + `<audio preload="metadata" src="${src}"></audio>`
       + `</div>`;
}
function toggleAudio(bar){
  const a = bar && bar.querySelector('audio');
  if(!a){ toast('语音文件缺失'); return; }
  if(a.paused){
    const pr = a.play();
    if(pr && pr.catch) pr.catch(()=>{ bar.classList.remove('playing'); toast('语音无法播放'); });
  }else{
    a.pause();
  }
}
/* 播放态样式：media 事件不冒泡，用捕获监听（feed 是 .audio 的祖先） */
feed.addEventListener('play',  e => { const b = e.target.closest && e.target.closest('.audio'); if(b) b.classList.add('playing'); }, true);
feed.addEventListener('pause', e => { const b = e.target.closest && e.target.closest('.audio'); if(b) b.classList.remove('playing'); }, true);
feed.addEventListener('ended', e => { const b = e.target.closest && e.target.closest('.audio'); if(b) b.classList.remove('playing'); }, true);
/* 纯语音气泡：读 metadata 拿时长填进 .au-dur（阶段4 追加） */
feed.addEventListener('loadedmetadata', e => {
  const b = e.target.closest && e.target.closest('.audio.voice');
  if(!b) return;
  const d = e.target.duration;
  if(d && isFinite(d)){ const el = b.querySelector('.au-dur'); if(el) el.textContent = Math.max(1, Math.round(d)) + '\u2033'; }
}, true);

function tokensPlain(toks){
  /* tokens → 纯文本（复制/msgItems 兜底；表情无名称表时用 [表情]，语音用 [语音]） */
  if(!toks) return '';
  return toks.map(tk => tk ? (tk[0] === 'face' ? '[表情]' : (tk[0] === 'audio' ? '[语音]' : String(tk[1] == null ? '' : tk[1]))) : '').join('');
}
function renderTokens(tokens){
  let h = '';
  for(const tk of (tokens||[])){
    if(tk && tk[0] === 'face') h += `<img class="face" src="${Bridge.face_url(esc(tk[1]))}" alt="[表情]">`;
    else if(tk && tk[0] === 'audio') h += renderAudio(tk[1]);
    else if(tk) h += esc(tk[1]).replace(/\n/g,'<br>');
  }
  return h;
}
/* 每条消息都完整显示头像/名字（不合并连续消息）：像 QQ 那样一条一条排下来 */
function itemHtml(it){
  if(it.t === 'sep') return `<div class="daysep"><span>${esc(it.label)}</span></div>`;
  if(it.t === 'sys'){
    const act = it.action === 'retry'
      ? `<button class="sysbtn" onclick="retryTimeout()">重试本批</button>` : '';
    return `<div class="sys ${it.err?'err':''}"><span>${esc(it.text)}</span>${act}</div>`;
  }
  const me = it.who === 'me';
  // P0-4 显示层兜底：AI 侧文本若仍是未解析 JSON 原文，绝不当台词渲染，改显系统提示
  if(!me){
    const _plain = it.tokens ? tokensPlain(it.tokens) : String(it.text || '');
    const _pt = _plain.trim();
    if(_pt.charAt(0) === '{' && _pt.indexOf('"replies"') !== -1){
      console.warn('[解析] 疑似未解析 JSON 被当作台词，已改显系统提示');
      return `<div class="sys err"><span>（这轮返回格式坏了）</span></div>`;
    }
  }
  const full = (it.ts && it.ts.length >= 16) ? it.ts.slice(0,16).replace('T',' ') : '';
  const rq = it.reply_to ? `<div class="repq"><span class="rp-who">${esc(it.reply_to.who === 'me' ? NICK_ME : NICK_AI)}</span>${esc(it.reply_to.text)}</div>` : '';
  const pureAudio = it.tokens && it.tokens.length === 1 && it.tokens[0] && it.tokens[0][0] === 'audio';
  const imgs = Array.isArray(it.images) ? it.images.filter(im => im && im.url) : [];
  const body = it.tokens ? (pureAudio ? renderVoice(it.tokens[0][1], full, it.text) : renderTokens(it.tokens)) : esc(it.text || '').replace(/\n/g,'<br>');
  const txtLen = (it.tokens ? tokensPlain(it.tokens) : String(it.text || '')).trim().length;
  const whoName = it.name || NICK_AI;
  let bubble;
  if(pureAudio){
    bubble = body;    // 纯语音：气泡本身就是语音条（.audio.voice），不再套 .bbl/.txt
  } else if(imgs.length){   // 看图（2026-12-26）：气泡里渲染照片缩略图（可有文字也可纯图）
    const imgHtml = '<div class="msgimgs">' + imgs.map(im =>
      `<img class="msgimg" src="${esc(im.url)}" alt="[图片]" loading="lazy">`).join('') + '</div>';
    bubble = `<div class="bbl hasimg${txtLen ? '' : ' imgonly'}"${full?` title="${full}"`:''}>${imgHtml}${txtLen ? `<span class="txt">${body}</span>` : ''}</div>`;
  } else {
    bubble = `<div class="bbl"${full?` title="${full}"`:''}><span class="txt">${body}</span></div>`;
  }
  return `<div class="row ${me?'me':''}">
    ${me?'':(it.name ? `<div class="av ph"></div>` : `<img class="av" src="${AVA}" alt="">`)}
    <div class="body-col">
      ${me?'':`<div class="who${it.name?' side':''}">${esc(whoName)}</div>`}
      ${rq}
      ${bubble}
      ${me && it.seq ? `<button class="recall" data-seq="${esc(it.seq)}" title="撤回并重新编辑">撤回</button>` : ''}
    </div>
  </div>`;
}
/* 单条新消息的入场动画：打完 .live 立刻挂 animationend 自摘。
   为什么要摘：openPhone() 与 renderItems() 都有 `pf.innerHTML = feed.innerHTML`
   （L198 / L408），若 .live 长在行上，整份复制进小手机浮层会一次起跑 N 个 fade
   —— 等于把「已修掉的批量动画」搬到浮层里。400ms 兜底防 prefers-reduced-motion
   或动画被系统关掉时 animationend 不触发、类名残留。 */
function playLive(el){
  if(!el) return;
  el.classList.add('live');
  const off = () => { el.classList.remove('live'); el.removeEventListener('animationend', off); };
  el.addEventListener('animationend', off, {once:true});
  setTimeout(() => { if(el.classList.contains('live')) off(); }, 400);
}
let lastMsgMeta = null;   // 保留变量占位（旧的连续消息合并已取消）

/* ---------- 空聊天态欢迎屏（2026-12-28） ---------- */
function _lineLabel(){
  if(_isOneWorld()) return worldMode === 'sim_face' ? '线下' : '线上';
  return worldMode === 'online' ? '线上' : '那边';
}
function _emptyHeroHtml(){
  const sub = (PROFILE ? PROFILE + ' · ' : '') + _lineLabel();
  return `<div class="empty-hero">`
    + `<div class="eh-ring"><img src="${esc(AVA)}" alt=""></div>`
    + `<div class="eh-name">${esc(NICK_AI)}</div>`
    + `<div class="eh-sub">${esc(sub)}</div>`
    + `<div class="eh-line">今天想聊点什么？</div>`
    + `<div class="eh-chips">`
    + `<button class="eh-chip" type="button" data-t="最近怎么样？">最近怎么样？</button>`
    + `<button class="eh-chip" type="button" data-t="今天过得还好吗？">今天过得还好吗？</button>`
    + `<button class="eh-chip" type="button" data-t="晚上吃点什么？">晚上吃点什么？</button>`
    + `</div>`
    + `<div class="eh-hint">她也会在某个安静下来的时刻主动找你</div>`
    + `</div>`;
}
function _bindEmptyHero(){
  feed.querySelectorAll('.eh-chip').forEach(b => b.addEventListener('click', () => {
    inp.textContent = b.getAttribute('data-t') || '';
    inp.dispatchEvent(new Event('input'));
    inp.focus();
  }));
  const ring = feed.querySelector('.eh-ring');
  if(ring) ring.addEventListener('click', openHero);
}
function _showEmptyHero(){
  if(!feed) return;
  feed.innerHTML = _emptyHeroHtml();
  _bindEmptyHero();
}

function appendItem(it){
  const hero = feed.querySelector('.empty-hero');
  if(hero) hero.remove();
  const html = itemHtml(it);
  feed.insertAdjacentHTML('beforeend', html);
  const el = feed.lastElementChild;
  /* 入场动画只在"单条新到达"时播：批量历史（renderItems）不给 .live，天然无动画。
     ⚠️ 别改成"渲染期间加 no-anim 再摘"——摘掉瞬间 animation none→fade 会重播（实测 160 条全重新起跑）。 */
  if(it.t === 'msg'){
    playLive(el);
    msgItems.push({who:it.who, text:it.text || tokensPlain(it.tokens) || ((it.images && it.images.length) ? '[图片]' : ''), ts:it.ts||'', tokens:it.tokens||null, el, self:it.who==='me', seq:it.seq||null, name:it.name||null});
  }
  msgs.scrollTop = msgs.scrollHeight;
  searchAfterRender();
  if(phoneOpen){ const pf = document.getElementById('pffeed'); if(pf){
    pf.insertAdjacentHTML('beforeend', itemHtml(it));   // 小手机浮层同步同一份消息
    if(it.t === 'msg') playLive(pf.lastElementChild);
  } }
}
function renderItems(items){
  feed.innerHTML = '';
  msgItems = [];
  lastMsgMeta = null;
  for(const it of (items||[])){
    feed.insertAdjacentHTML('beforeend', itemHtml(it));
    const el = feed.lastElementChild;
    lastMsgMeta = (it.t === 'msg') ? it : null;
    if(it.t === 'msg') msgItems.push({who:it.who, text:it.text || tokensPlain(it.tokens) || ((it.images && it.images.length) ? '[图片]' : ''), ts:it.ts||'', tokens:it.tokens||null, el, self:it.who==='me', seq:it.seq||null, name:it.name||null});
  }
  if(!feed.children.length) _showEmptyHero();
  msgs.scrollTop = msgs.scrollHeight;
  searchAfterRender();
  if(phoneOpen){ const pf = document.getElementById('pffeed'); if(pf) pf.innerHTML = feed.innerHTML; }
}

/* ---------- Python → JS 桥 ---------- */
window.App = {
  appendMsg(who, tokens, ts, replyTo, text, seq, name, images){ appendItem({t:'msg', who, tokens, ts, reply_to: replyTo||null, text, seq: seq||null, name: name||null, images: images||null}); },  appendSep(label){ appendItem({t:'sep', label}); },
  appendSys(text, err, action){ appendItem({t:'sys', text, err:!!err, action:action||null}); },
  clearRecall(seq){ document.querySelectorAll('#feed .recall').forEach(b => { if(String(b.dataset.seq) === String(seq)) b.remove(); }); },
  setStatus(kind, text){
    const k = ['ok','warn','err','busy','agg','off'].includes(kind) ? kind : 'busy';
    pill.className = 'pill st-' + k;
    pilltext.textContent = text;
    tstatus.textContent = text;
  },
  setSendEnabled(b){ canSend = !!b; sync(); },
  setStartEnabled(b){ startbtn.style.display = b ? 'inline-flex' : 'none'; },
  setFlashEnabled(b){ flash.style.display = b ? 'inline-flex' : 'none'; },
  beginAgg(ms){
    aggrow.classList.add('on');
    clearInterval(aggTimer); aggTimer = null;
    if(!(ms > 0)){                       // 0 = 不限时：不倒数，等手动发送
      aggpill.textContent = (Bridge.caps && Bridge.caps.winControls)
        ? ('不限时 · ' + comboStr(hotkeys.ctrl_enter) + ' 发送')
        : '不限时 · 点「立即发送」';
      return;
    }
    let left = Math.max(0, ms);
    aggpill.textContent = Math.ceil(left/1000) + 's 后发送';
    aggTimer = setInterval(()=>{
      left -= 1000;
      if(left <= 0){ clearInterval(aggTimer); aggTimer=null; return; }
      aggpill.textContent = Math.ceil(left/1000) + 's 后发送';
    }, 1000);
  },
  reloadItems(items){ renderItems(items || []); },
  endAgg(){
    clearInterval(aggTimer); aggTimer = null;
    aggrow.classList.remove('on');
  },
  clearInput(){ inp.innerHTML = ''; sync(); },
  focusInput(){ inp.focus(); },
  typing(on){
    const old = document.getElementById('typingrow');
    if(on){
      if(old) return;
      const hold = document.createElement('div');
      hold.id = 'typingrow'; hold.className = 'row';
      hold.innerHTML = `<img class="av" src="${AVA}" alt=""><div class="body-col"><div class="typing"><i></i><i></i><i></i></div></div>`;
      feed.appendChild(hold); msgs.scrollTop = msgs.scrollHeight;
    } else if(old){ old.remove(); }
  }
};

/* ---------- 输入框 ---------- */
/* 输入框序列化：<img data-face> 还原 [CQ:face,id=N]、<br>/<div> 换行、剥离其余标签 */
function textOf(el){
  const cl = el.cloneNode(true);
  cl.querySelectorAll('img[data-face]').forEach(im => {
    im.replaceWith(document.createTextNode('\uE000' + im.getAttribute('data-face') + '\uE001'));
  });
  let s = cl.innerHTML
    .replace(/<br\s*\/?>/gi, '\n')
    .replace(/<\/div>/gi, '\n')
    .replace(/<[^>]*>/g, '')
    .replace(/\uE000(\d+)\uE001/g, '[CQ:face,id=$1]');
  return s.replace(/\n+$/, '');
}
function inpText(){ return textOf(inp); }
/* 草稿（CQ 文本）恢复为输入框富文本：先 HTML 转义（防注入），再 CQ -> <img>、\n -> <br> */
function renderDraftToEdit(s){
  if(!s) return '';
  const escT = String(s)
    .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');
  return escT.split('\n').map(line =>
    line.replace(/\[CQ:face,id=(\d+)\]/gi,
      (m, id) => '<img class="cedit" data-face="' + id + '" src="' + Bridge.face_url(id) + '" alt="">')
  ).join('<br>');
}
function sync(){
  const has = !!inpText().trim() || stagedImgs.length > 0;
  send.disabled = !(canSend && (worldMode !== 'sim_phone' || _isOneWorld()) && has);
}
inp.addEventListener('input', () => {
  sync();
  clearTimeout(draftTimer);
  draftTimer = setTimeout(()=>{ Bridge.save_draft(inpText()); }, 600);
});
inp.addEventListener('focus', ()=>box.classList.add('focus'));
inp.addEventListener('blur',  ()=>box.classList.remove('focus'));
inp.addEventListener('keydown', e => {
  if(e.key === 'Enter' && !e.shiftKey && !e.ctrlKey && !e.altKey){ e.preventDefault(); fire(); }
  // Shift+Enter 走默认：contenteditable 插入 <br> 换行
  // Ctrl+Enter 等可配置快捷键统一由 window 层 handleHotkey 处理
});

async function fire(){
  const t = inpText().trim();
  // 穿越模式·小手机浮层开着时，主界面不得发出消息（2026-09-19 补洞）：
  // 按钮的 disabled 只是 UI 提示，回车(L346)与「立即发送」(L366) 都走这里 —— 必须在这一层拦。
  if(!canSend || (worldMode === 'sim_phone' && !_isOneWorld())) return;
  if(!t && !stagedImgs.length) return;
  if(imgSending) return;
  const r = replyTarget;
  // 看图（2026-12-26）：输入区暂存的图片先发（逐张等后端落盘回执，保序），再发文字
  if(stagedImgs.length){
    if(!_modeMediaOk(worldMode)){ toast('这会儿发不了图'); return; }
    const ok = await sendStagedImages();
    if(!ok) return;     // 有图没发成功：文字留在输入框、没发出去的图仍留暂存
  }
  if(t){
    replyTarget = null; replybar.style.display = 'none';
    Bridge.send_text(t, r);
  }
}
send.addEventListener('click', fire);
/* 手机端点发送按钮时，别让按钮抢走输入框焦点；click 仍照常触发发送。 */
send.addEventListener('mousedown', e => {
  if(Bridge.caps && !Bridge.caps.winControls) e.preventDefault();
});
/* Ctrl+滚轮 缩放（快捷键面板中标注为固定项） */
msgs.addEventListener('wheel', e => {
  if(e.ctrlKey){
    e.preventDefault();
    Bridge.set_zoom(e.deltaY < 0 ? 1 : -1).then(z => applyZoom(z)).catch(_bridgeFail);
  }
}, {passive:false});
flash.addEventListener('click', ()=>{ Promise.resolve(fire()).then(()=>Bridge.flush_now()); });  // 先发送当前输入（含暂存图，清空并入队），再立即冲刷
startbtn.addEventListener('click', ()=>{ openParam(); });
function retryTimeout(){ Bridge.retry_timeout(); }

/* ---------- 看图（2026-12-26）：桌面窗口·线上线发图 ----------
   入口只在线上线显示（body.world-sim 隐藏 #bimg；手机端浏览器 caps.imageSend=false 也隐藏）。
   选图按钮 / Ctrl+V 粘贴 / 拖进输入区 → 先暂存在输入区（#imgstage 缩略图，可点 × 移除、可继续打字）
   → 回车/发送（fire）时逐张交给 Python 落盘（Api.send_image）再发文字；同一条聚合通道进 brain。 */
function _readAsDataUrl(file){
  return new Promise((resolve, reject) => {
    const fr = new FileReader();
    fr.onload = () => resolve(String(fr.result || ''));
    fr.onerror = () => reject(fr.error || new Error('read error'));
    fr.readAsDataURL(file);
  });
}
let _stgSeq = 0;
function renderStage(){
  if(!imgstage) return;
  imgstage.classList.toggle('on', stagedImgs.length > 0);
  imgstage.innerHTML = '';
  for(const it of stagedImgs){
    const d = document.createElement('div');
    d.className = 'stgm';
    d.title = it.name || '图片';
    const im = document.createElement('img');
    im.src = it.dataUrl; im.alt = '';
    const x = document.createElement('button');
    x.type = 'button'; x.className = 'x'; x.title = '移除'; x.textContent = '×';
    x.addEventListener('click', () => removeStaged(it.id));
    d.appendChild(im); d.appendChild(x);
    imgstage.appendChild(d);
  }
  sync();
}
function removeStaged(id){ stagedImgs = stagedImgs.filter(x => x.id !== id); renderStage(); }
function clearStaged(){ if(!stagedImgs.length && !(imgstage && imgstage.classList.contains('on'))) return; stagedImgs = []; renderStage(); }
async function addImageFiles(files){
  const list = Array.from(files || []).filter(Boolean);
  if(!list.length) return;
  if(!_modeMediaOk(worldMode)){ toast('这会儿发不了图'); return; }
  if(!(Bridge.caps && Bridge.caps.imageSend)){ toast('这里暂不支持发图'); return; }
  const imgs = list.filter(f => /^image\/(png|jpeg|webp|gif)$/i.test(f.type || ''));
  const ignored = list.length - imgs.length;
  if(!imgs.length){ toast('只支持 jpg / png / webp / gif 图片'); return; }
  if(ignored > 0) toast('已忽略 ' + ignored + ' 个不是图片的文件');
  for(const f of imgs){
    if(f.size > 25 * 1024 * 1024){ toast('图片太大（超过 25MB）'); continue; }
    let du = '';
    try{ du = await _readAsDataUrl(f); }catch(_){ toast('读取图片失败'); continue; }
    if(!_modeMediaOk(worldMode)) return;    // 读盘期间切走了：不入暂存
    stagedImgs.push({id: 's' + (++_stgSeq), dataUrl: du, name: f.name || '图片'});
    renderStage();
  }
  if(stagedImgs.length && document.activeElement !== inp){ try{ inp.focus(); }catch(_){} }
}
async function sendStagedImages(){
  if(imgSending) return false;
  imgSending = true;
  try{
    while(stagedImgs.length){
      const it = stagedImgs[0];
      let r = null;
      try{ r = await Bridge.send_image(it.dataUrl); }catch(e){ _bridgeFail(e); r = {ok: false}; }
      if(!r || !r.ok){ toast((r && r.error) || '发图失败'); return false; }
      stagedImgs.shift();
      renderStage();
    }
    return true;
  } finally {
    imgSending = false;
  }
}
if(bimg && imgfile){
  bimg.addEventListener('click', () => {
    if(!_modeMediaOk(worldMode)){ toast('这会儿发不了图'); return; }
    if(!(Bridge.caps && Bridge.caps.imageSend)){ toast('这里暂不支持发图'); return; }
    imgfile.value = '';
    imgfile.click();
  });
  imgfile.addEventListener('change', () => {
    const fs = Array.from(imgfile.files || []);
    imgfile.value = '';
    addImageFiles(fs);
  });
}
inp.addEventListener('paste', e => {
  const cd = e.clipboardData || window.clipboardData;
  const its = cd && cd.items ? Array.from(cd.items) : [];
  for(const it of its){
    if(it.kind === 'file' && /^image\//i.test(it.type || '')){
      const f = it.getAsFile && it.getAsFile();
      if(f){ e.preventDefault(); addImageFiles([f]); return; }
    }
  }
});
/* 输入区拖拽图片（2026-12-26）：文件从资源管理器拖到输入区松手 → 暂存进输入区（可多张，不直接发）。
   整窗捕获阶段挡住默认行为，避免 WebView2 拖进文件后直接跳转 file:// 把窗口带走；只在 #composer 松手才导入。
   面对面/手机端浏览器不发：不亮提示、松手只 toast。 */
const composerEl = document.getElementById('composer');
function hasFileDrag(e){
  const dt = e && e.dataTransfer;
  if(!dt) return false;
  if(Array.from(dt.types || []).indexOf('Files') >= 0) return true;
  if(dt.items){
    for(const it of Array.from(dt.items)){ if(it.kind === 'file') return true; }
  }
  return false;
}
function droppedFiles(dt){
  const out = [];
  if(!dt) return out;
  if(dt.items && dt.items.length){
    for(const it of Array.from(dt.items)){
      if(it.kind === 'file'){ const f = it.getAsFile && it.getAsFile(); if(f) out.push(f); }
    }
  }
  if(!out.length && dt.files) out.push(...Array.from(dt.files));
  return out;
}
if(composerEl){
  let dragDepth = 0;
  const clearDrag = () => { dragDepth = 0; composerEl.classList.remove('dragover'); };
  window.addEventListener('dragover', e => { if(hasFileDrag(e)) e.preventDefault(); }, true);
  window.addEventListener('drop', e => { if(hasFileDrag(e)) e.preventDefault(); }, true);
  composerEl.addEventListener('dragenter', e => {
    if(!hasFileDrag(e)) return;
    e.preventDefault();
    dragDepth++;
    if(_modeMediaOk(worldMode) && Bridge.caps && Bridge.caps.imageSend) composerEl.classList.add('dragover');
  });
  composerEl.addEventListener('dragover', e => {
    if(!hasFileDrag(e)) return;
    e.preventDefault();
    if(e.dataTransfer) e.dataTransfer.dropEffect = (_modeMediaOk(worldMode) && Bridge.caps && Bridge.caps.imageSend) ? 'copy' : 'none';
  });
  composerEl.addEventListener('dragleave', e => {
    // 不判 hasFileDrag：部分情况下 dragleave 上 dataTransfer.types 已空，靠计数兜底收高亮
    dragDepth = Math.max(0, dragDepth - 1);
    if(dragDepth === 0) composerEl.classList.remove('dragover');
  });
  composerEl.addEventListener('drop', e => {
    if(!hasFileDrag(e)) return;
    e.preventDefault();
    e.stopPropagation();
    clearDrag();
    if(!_modeMediaOk(worldMode)){ toast('这会儿发不了图'); return; }
    if(!(Bridge.caps && Bridge.caps.imageSend)){ toast('这里暂不支持发图'); return; }
    const fs = droppedFiles(e.dataTransfer);
    if(!fs.length){ toast('没拿到拖进来的文件，再拖一次试试'); return; }
    addImageFiles(fs);
  });
  window.addEventListener('blur', clearDrag);   // 拖出窗口/失焦时收掉高亮
}

/* ---------- 表情面板（阶段2-1） ---------- */
let faces = null;
const facerecents = document.getElementById('facerecents');
function renderRecents(list){
  const all = Array.isArray(list) ? list : [];
  const arr = all.slice(0, 8);   // 常用栏固定 8 个，与下方主网格同列同行、不出横滚；底层仍存全量
  recentFaces = arr;
  const lab = document.getElementById('fpRecentLabel');
  if(lab) lab.style.display = arr.length ? '' : 'none';
  if(!arr.length){ facerecents.classList.remove('on'); facerecents.innerHTML=''; return; }
  const nameOf = id => { const f = (faces||[]).find(x => x.id === id); return f ? f.name : '表情'; };
  facerecents.innerHTML = arr.map(id =>
    `<div class="fc" title="${esc(nameOf(id))}" data-id="${esc(id)}"><img src="${Bridge.face_url(esc(id))}" alt=""></div>`
  ).join('');
  facerecents.classList.add('on');
}
function openFacePanel(){
  facepanel.classList.add('on');
  faceSel = -1; paintFaceSel();
  if(faces === null && Bridge.isReady()){
    Bridge.list_faces().then(list => {
      faces = list || [];
      facegrid.innerHTML = faces.map(f =>
        `<div class="fc" title="${esc(f.name)}" data-id="${esc(f.id)}"><img src="${Bridge.face_url(esc(f.id))}" alt="${esc(f.name)}"></div>`
      ).join('');
    }).catch(_bridgeFail);
    Bridge.get_recent_faces().then(renderRecents).catch(_bridgeFail);
  }
}
function closeFacePanel(){ facepanel.classList.remove('on'); faceSel = -1; paintFaceSel(); }
function toggleFacePanel(){
  facepanel.classList.contains('on') ? closeFacePanel() : openFacePanel();
}
/* 表情面板键盘导航（手感优化）：置顶(最近使用)横排优先，左右循环；置顶空时兜底主面板 */
let faceSel = -1;
let recentFaces = [];
function navList(){
  return (recentFaces && recentFaces.length) ? recentFaces : (faces || []);
}
function paintFaceSel(){
  const useRecent = recentFaces && recentFaces.length;
  const cont = useRecent ? facerecents : document.getElementById('facegrid');
  const items = cont ? cont.querySelectorAll('.fc') : [];
  items.forEach((el, i) => el.classList.toggle('sel', i === faceSel));
  const el = items[faceSel];
  if(el) el.scrollIntoView({block:'nearest'});
}
function moveFaceSel(dir){
  const arr = navList();
  if(!arr.length) return;
  if(faceSel < 0) faceSel = 0;
  else if(dir === 'ArrowRight') faceSel += 1;
  else if(dir === 'ArrowLeft') faceSel -= 1;
  // 上下键：单排/整排视图下忽略（不移动，但拦截照旧避免输入框光标乱动）
  const n = arr.length;
  faceSel = ((faceSel % n) + n) % n;   // 循环：右到头回第一个，左到头回最后一个
  paintFaceSel();
}
function insertSelectedFace(){
  const arr = navList();
  if(faceSel < 0 || faceSel >= arr.length) return;
  const item = arr[faceSel];
  insertFace(item && item.id ? item.id : item);
}
// 捕获阶段拦截：面板开着时方向键/Enter 不落到输入框（不移动光标、不发送）
document.addEventListener('keydown', e => {
  if(!facepanel.classList.contains('on')) return;
  if(e.key === 'Escape'){
    e.preventDefault(); e.stopPropagation(); closeFacePanel(); return;
  }
  if(e.key === 'ArrowUp' || e.key === 'ArrowDown' || e.key === 'ArrowLeft' || e.key === 'ArrowRight'){
    e.preventDefault(); e.stopPropagation(); moveFaceSel(e.key); return;
  }
  if(e.key === 'Enter' && faceSel >= 0){
    e.preventDefault(); e.stopPropagation(); insertSelectedFace();
  }
}, true);
function insertFace(id){
  const img = document.createElement('img');
  img.className = 'cedit'; img.src = Bridge.face_url(id);
  img.setAttribute('data-face', id); img.alt = '';
  inp.focus();
  const sel = window.getSelection();
  let node = inp, off = 0;
  if(sel && sel.rangeCount){
    const r = sel.getRangeAt(0);
    if(inp.contains(r.startContainer)){ node = r.startContainer; off = r.startOffset; }
  }
  const r2 = document.createRange();
  r2.setStart(node, off); r2.collapse(true);
  r2.insertNode(img);
  r2.setStartAfter(img); r2.collapse(true);
  sel.removeAllRanges(); sel.addRange(r2);
  inp.dispatchEvent(new Event('input'));   // 发送态 + 触发草稿防抖
}
bface.addEventListener('click', e => { e.stopPropagation(); toggleFacePanel(); });
facegrid.addEventListener('click', e => {
  const cell = e.target.closest('.fc');
  if(cell){ insertFace(cell.dataset.id); Bridge.push_recent_face(cell.dataset.id).then(renderRecents).catch(_bridgeFail); }
});
facerecents.addEventListener('click', e => {
  const cell = e.target.closest('.fc');
  if(cell){ insertFace(cell.dataset.id); Bridge.push_recent_face(cell.dataset.id).then(renderRecents).catch(_bridgeFail); }
});
document.addEventListener('mousedown', e => {
  if(!facepanel.classList.contains('on')) return;
  if(facepanel.contains(e.target) || bface.contains(e.target)) return;
  closeFacePanel();
});

/* ---------- 多选 / 右键菜单（阶段2-2） ---------- */
let msgItems = [];
let selMode = false, selAnchor = -1, selTipTimer = null;
const selected = new Set();

function enterSelectMode(idx){
  if(selMode) return;
  selMode = true;
  selected.clear(); selAnchor = -1;
  if(idx >= 0 && msgItems[idx]){ selected.add(idx); selAnchor = idx; }
  selbar.classList.add('on');
  updateSelBar(); refreshSelMarks();
}
function exitSelectMode(){
  if(!selMode) return;
  selMode = false;
  selected.clear(); selAnchor = -1;
  selbar.classList.remove('on');
  closeCtx(); refreshSelMarks();
}
function toggleOne(idx){
  if(!msgItems[idx]) return;
  if(selected.has(idx)) selected.delete(idx); else selected.add(idx);
  selAnchor = idx;
  updateSelBar(); refreshSelMarks();
}
function selectToHere(idx){
  if(!msgItems[idx]) return;
  let anchor = selAnchor;
  if(anchor < 0 || !msgItems[anchor]){
    if(selected.size) anchor = [...selected].reduce((a,b)=>Math.abs(a-idx)<Math.abs(b-idx)?a:b);
    else anchor = 0;
  }
  const lo = Math.min(anchor, idx), hi = Math.max(anchor, idx);
  for(let i=lo;i<=hi;i++) if(msgItems[i]) selected.add(i);
  updateSelBar(); refreshSelMarks();
}
function selectAll(){
  for(let i=0;i<msgItems.length;i++) selected.add(i);
  updateSelBar(); refreshSelMarks();
}
function closeCtx(){ ctxmenu.classList.remove('on'); ctxmenu._rows = null; }
function updateSelBar(){
  const n = selected.size;
  selcount.textContent = '已选 ' + n + ' 条 · 右键消息可「选择到此处」· Esc 退出';
  selcopy.textContent = n ? '复制分享 (' + n + ')' : '复制分享';
  selcopy.disabled = !n;
}
function refreshSelMarks(){
  for(let i=0;i<msgItems.length;i++){
    const el = msgItems[i].el;
    el.classList.toggle('sel', selected.has(i));
    let d = el.querySelector('.seldot');
    if(!selMode){ if(d) d.remove(); continue; }
    if(!d){ d = document.createElement('div'); d.className = 'seldot'; el.appendChild(d); }
    d.classList.toggle('on', selected.has(i));
  }
}
function fmtShareTime(ts){
  if(!ts) return '';
  const d = new Date(ts);
  if(isNaN(d)) return '';
  const now = new Date();
  const hm = String(d.getHours()).padStart(2,'0') + ':' + String(d.getMinutes()).padStart(2,'0');
  if(d.getFullYear() !== now.getFullYear())
    return d.getFullYear() + '年' + (d.getMonth()+1) + '月' + d.getDate() + '日 ' + hm;
  const today = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const that = new Date(d.getFullYear(), d.getMonth(), d.getDate());
  const diffDay = Math.round((today - that) / 86400000);
  if(diffDay === 0) return hm;
  if(diffDay === 1) return '昨天 ' + hm;
  return (d.getMonth()+1) + '月' + d.getDate() + '日 ' + hm;
}
function copySelected(){
  const idxs = [...selected].filter(i => msgItems[i]).sort((a,b)=>a-b);
  if(!idxs.length) return;
  const blocks = idxs.map(i => {
    const it = msgItems[i];
    const name = it.self ? NICK_ME : NICK_AI;
    const tstr = fmtShareTime(it.ts);
    return ((name + ' ' + tstr).trim()) + '\n' + it.text;
  });
  Bridge.copy_text(blocks.join('\n\n'));
  selcount.textContent = '已复制 ' + idxs.length + ' 条到剪贴板';
  clearTimeout(selTipTimer);
  selTipTimer = setTimeout(updateSelBar, 1600);
}
selcopy.addEventListener('click', copySelected);
let replyTarget = null;
const replybar = document.getElementById('replybar'), replylabel = document.getElementById('replylabel');
function setReply(idx){
  const it = msgItems[idx];
  if(!it) return;
  replyTarget = {who: it.self ? 'me' : 'ai', text: it.text};
  showReplyBar();
}
function showReplyBar(){
  if(!replyTarget){ replybar.style.display = 'none'; return; }
  replylabel.innerHTML = '<span class="rp-who">回复 ' + esc(replyTarget.who === 'me' ? NICK_ME : NICK_AI) + '</span>' + esc(replyTarget.text);
  replybar.style.display = 'flex';
}
function cancelReply(){ replyTarget = null; replybar.style.display = 'none'; }
document.getElementById('replycancel').addEventListener('click', cancelReply);
document.getElementById('selcancel').addEventListener('click', exitSelectMode);
document.getElementById('selall').addEventListener('click', selectAll);

/* 消息行交互 */
feed.addEventListener('click', e => {
  if(!selMode) return;
  const row = e.target.closest('.row');
  if(!row) return;
  const idx = msgItems.findIndex(m => m.el === row);
  if(idx < 0) return;
  if(e.shiftKey && selAnchor >= 0) selectToHere(idx);
  else toggleOne(idx);
});
document.addEventListener('contextmenu', e => {
  const row = e.target.closest('.row');
  if(!row) return;
  e.preventDefault();
  const idx = msgItems.findIndex(m => m.el === row);
  const rows = [];
  if(selMode && idx >= 0){
    const it = msgItems[idx];
    if(it && it.self && it.seq) rows.push({label:'撤回', act:()=>recallMsg(it.seq, row)});
    const canRange = selAnchor >= 0 && idx !== selAnchor;
    rows.push({label:'选择到此处', dis:!canRange, act:()=>selectToHere(idx)});
    rows.push({label: selected.has(idx) ? '取消勾选本条' : '勾选本条', act:()=>toggleOne(idx)});
    rows.push({sep:true});
    rows.push({label:'复制本条', act:()=>{ if(it) Bridge.copy_text(it.text); }});
  } else {
    const it = idx >= 0 ? msgItems[idx] : null;
    if(it && it.self && it.seq) rows.push({label:'撤回', act:()=>recallMsg(it.seq, row)});
    rows.push({label:'复制本条', act:()=>{ if(it) Bridge.copy_text(it.text); }});
    if(it && it.tokens && it.tokens.some(t => t && t[0] === 'audio'))
      rows.push({label:'转文字', act:()=>row.classList.toggle('show-text')});
    if(idx >= 0) rows.push({label:'回复', act:()=>setReply(idx)});
    if(idx >= 0) rows.push({label:'多选（以此条为起点）…', act:()=>enterSelectMode(idx)});
  }
  ctxmenu.innerHTML = rows.map((r,i) => r.sep ? '<div class="csep"></div>'
    : `<div class="cmi${r.dis?' dis':''}" data-i="${i}">${esc(r.label)}</div>`).join('');
  ctxmenu._rows = rows;
  ctxmenu.classList.add('on');
  const rc = ctxmenu.getBoundingClientRect();
  ctxmenu.style.left = Math.min(e.clientX, window.innerWidth - rc.width - 8) + 'px';
  ctxmenu.style.top  = Math.min(e.clientY, window.innerHeight - rc.height - 8) + 'px';
});
ctxmenu.addEventListener('click', e => {
  const cmi = e.target.closest('.cmi');
  if(!cmi || cmi.classList.contains('dis')) return;
  const rows = ctxmenu._rows || [];
  const r = rows[+cmi.dataset.i];
  if(r && r.act) r.act();
  ctxmenu.classList.remove('on');
});
document.addEventListener('mousedown', e => {
  if(ctxmenu.classList.contains('on') && !ctxmenu.contains(e.target)) ctxmenu.classList.remove('on');
});
document.addEventListener('keydown', e => {
  if(e.key === 'Escape'){
    if(phoneOpen){ exitPhone(); }
    else if(selMode){ exitSelectMode(); }
    else ctxmenu.classList.remove('on');
  }
});

/* ---------- 自绘标题栏：拖动 / 窗口控制 ---------- */
const tbar = document.getElementById('top');
let dg = false, d0x = 0, d0y = 0, w0x = 0, w0y = 0;
tbar.addEventListener('mousedown', e => {
  if(e.target.closest('button')) return;
  dg = true; d0x = e.screenX; d0y = e.screenY;
  Bridge.get_win_rect().then(r => { w0x = r.x; w0y = r.y; }).catch(_bridgeFail);
  e.preventDefault();
});
window.addEventListener('mousemove', e => {
  if(!dg) return;
  Bridge.move_to(w0x + e.screenX - d0x, w0y + e.screenY - d0y);
});
window.addEventListener('mouseup', ()=>{ dg = false; });
document.getElementById('bmin').addEventListener('click', ()=>{ Bridge.minimize(); });
document.getElementById('bclose').addEventListener('click', ()=>{
  Bridge.save_draft(inpText()).then(()=>Bridge.close()).catch(_bridgeFail);
});

/* ---------- 搜索聊天记录（Ctrl+F；纯内存索引，绝不读写 .jsonl） ---------- */
const sbar = document.getElementById('sbar');
const sinp = document.getElementById('sinp');
const scount = document.getElementById('scount');
let hitsByMsg = [];          // 与 msgItems 对齐：每条消息内命中的 <mark> 列表
let hitsFlat = [];           // 文档顺序的扁平命中列表
let hitCur = -1;             // 当前命中在 hitsFlat 中的下标
let curMi = -1, curOi = -1;  // 当前命中的定位（消息序号 + 条内第几个），重渲染后据此复原
let searchOpenFlag = false;
const hitCount = () => hitsFlat.length;

function clearMarks(){
  for(const m of hitsFlat){
    const p = m.parentNode; if(!p) continue;
    p.replaceChild(document.createTextNode(m.textContent), m);
    p.normalize();
  }
  hitsFlat = []; hitsByMsg = []; hitCur = -1;
}
/* 只走文本节点：<br> 保留、表情 <img> 与 [CQ:face,id=] 原文都不会被命中 */
function markText(root, q){
  const out = [], ql = q.toLowerCase();
  const walker = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
  const nodes = []; while(walker.nextNode()) nodes.push(walker.currentNode);
  for(const n of nodes){
    const t = n.nodeValue; if(!t) continue;
    const low = t.toLowerCase();
    let i = low.indexOf(ql); if(i < 0) continue;
    const frag = document.createDocumentFragment();
    let last = 0;
    while(i >= 0){
      if(i > last) frag.appendChild(document.createTextNode(t.slice(last, i)));
      const mk = document.createElement('mark');
      mk.className = 'hit'; mk.textContent = t.substr(i, q.length);
      frag.appendChild(mk); out.push(mk);
      last = i + q.length; i = low.indexOf(ql, last);
    }
    if(last < t.length) frag.appendChild(document.createTextNode(t.slice(last)));
    n.parentNode.replaceChild(frag, n);
  }
  return out;
}
function paintCur(scroll){
  for(const m of hitsFlat) m.classList.remove('cur');
  if(hitCur < 0){ scount.textContent = sinp.value.trim() ? '无结果' : '0/0'; return; }
  const m = hitsFlat[hitCur];
  m.classList.add('cur');
  for(let mi = 0; mi < hitsByMsg.length; mi++){
    const oi = hitsByMsg[mi].indexOf(m);
    if(oi >= 0){ curMi = mi; curOi = oi; break; }
  }
  scount.textContent = (hitCur + 1) + '/' + hitCount();
  if(scroll) m.scrollIntoView({block:'center'});
}
function searchRebuild(keep){
  clearMarks();
  const q = sinp.value.trim();
  if(q){
    for(let mi = 0; mi < msgItems.length; mi++){
      const el = msgItems[mi].el;
      const box = el ? el.querySelector('.txt') : null;
      const got = box ? markText(box, q) : [];
      hitsByMsg.push(got);
      for(const m of got) hitsFlat.push(m);
    }
  }
  let want = -1;
  if(keep && curMi >= 0 && hitsByMsg[curMi] && hitsByMsg[curMi][curOi])
    want = hitsFlat.indexOf(hitsByMsg[curMi][curOi]);
  if(want < 0 && keep && hitCur >= 0 && hitCur < hitsFlat.length) want = hitCur;
  hitCur = hitCount() ? (want >= 0 ? want : 0) : -1;
  paintCur(false);
}
let _srchT = null;   // 搜索输入防抖句柄：实测每次重建中位 6.6ms（千条 DOM），连打会掉帧
function searchAfterRender(){ if(searchOpenFlag) searchRebuild(true); }
function searchGo(delta){
  if(!hitCount()) return;
  hitCur = (hitCur + delta + hitCount()) % hitCount();
  paintCur(true);
}
function openSearch(){
  searchOpenFlag = true; sbar.classList.add('on');
  sinp.focus(); sinp.select(); searchRebuild(false);
}
function closeSearch(){
  searchOpenFlag = false; sbar.classList.remove('on');
  if(_srchT){ clearTimeout(_srchT); _srchT = null; }   // 防抖未落地就关，别让它在关闭后重建
  clearMarks(); curMi = -1; curOi = -1; scount.textContent = '0/0';
  if(inp) inp.focus();
}
(function bindSearch(){
  const bs = document.getElementById('bsearch');
  if(bs) bs.addEventListener('click', () => searchOpenFlag ? closeSearch() : openSearch());
  sinp.addEventListener('input', () => {
    clearTimeout(_srchT);
    _srchT = setTimeout(() => { _srchT = null; searchRebuild(false); }, 150);
  });
  document.getElementById('sprev').addEventListener('click', () => searchGo(-1));
  document.getElementById('snext').addEventListener('click', () => searchGo(1));
  document.getElementById('sclose').addEventListener('click', closeSearch);
  sinp.addEventListener('keydown', e => {
    if(e.key === 'Enter'){   // 回车立刻跳：先把手里的防抖冲掉，否则 hitsFlat 还是上一次的结果
      e.preventDefault();
      if(_srchT){ clearTimeout(_srchT); _srchT = null; searchRebuild(false); }
      searchGo(e.shiftKey ? -1 : 1);
    }
    else if(e.key === 'Escape'){ e.preventDefault(); closeSearch(); }
  });
  window.addEventListener('keydown', e => {
    if((e.ctrlKey || e.metaKey) && (e.key === 'f' || e.key === 'F')){
      e.preventDefault();
      if(searchOpenFlag){ sinp.focus(); sinp.select(); } else openSearch();
      return;
    }
    if(e.key === 'Escape' && searchOpenFlag){   // 搜索条打开时 Esc 优先关它
      e.preventDefault(); e.stopPropagation(); closeSearch();
    }
  }, true);
})();

/* ---------- 设置面板（阶段2-4） ---------- */
let zoom = 1.0, themePref = 'dark';
const FS_BASE = {hero:21,tname:15,body:14,msg:14.5,send:13.5,menu:13,
                 big:12.5,sm:12,xsm:11.5,xxsm:11,kbd:10.5,dot:10};
function applyZoom(z){
  zoom = z;
  const st = document.documentElement.style;
  for(const k in FS_BASE) st.setProperty('--fs-'+k, (FS_BASE[k]*z).toFixed(2)+'px');
  const lb = document.getElementById('zlb');
  if(lb) lb.textContent = Math.round(z*100) + '%';
}
function resolveTheme(pref){
  if(pref === 'light') return 'light';
  if(pref === 'dark') return 'dark';
  try{ return matchMedia('(prefers-color-scheme: light)').matches ? 'light' : 'dark'; }
  catch(e){ return 'dark'; }
}
function applyTheme(pref){
  themePref = pref;
  document.documentElement.setAttribute('data-theme', resolveTheme(pref));
  document.querySelectorAll('#setpanel .tbtn[data-pref]').forEach(b =>
    b.classList.toggle('on', b.dataset.pref === pref));
}
function applyAccent(c){
  document.documentElement.dataset.accent = c;
  document.querySelectorAll('#setpanel .cbtn').forEach(b =>
    b.classList.toggle('on', b.dataset.accent === c));
}
function applyTimeSep(m){
  document.querySelectorAll('#setpanel .tbtn[data-sep]').forEach(b =>
    b.classList.toggle('on', parseInt(b.dataset.sep,10) === m));
}
function applyAggMs(m){
  document.querySelectorAll('#setpanel .tbtn[data-agg]').forEach(b =>
    b.classList.toggle('on', parseInt(b.dataset.agg,10) === m));
}
const SET_PAGE_LABELS = {appearance:'外观', notify:'消息提醒', hotkeys:'快捷键',
                         voice:'语音', general:'通用', plugins:'插件管理'};
function showSetPage(name){
  const nav = document.getElementById('setnav');
  const back = document.getElementById('sback');
  const title = document.getElementById('settitle');
  document.querySelectorAll('#setpanel .setpage').forEach(p => p.style.display = 'none');
  if(nav) nav.style.display = 'grid';   // 2026-12-28：主菜单两列磁贴（原 flex 竖排）
  if(back) back.style.display = 'none';
  if(title) title.textContent = '设置';
  if(name){
    const page = document.getElementById('page-' + name);
    if(page) page.style.display = 'block';
    if(title) title.textContent = SET_PAGE_LABELS[name] || '设置';
    if(nav) nav.style.display = 'none';
    if(back) back.style.display = 'inline-flex';
    if(name === 'plugins'){ refreshPlg(); }   // 插件页：打开时拉一次列表（R-8 已去掉 5s 轮询：拖拽/滚动不再被打断）
    if(name === 'voice'){ loadVoiceForm(); }   // 语音页：打开时拉 voice 参数 + 运行态
  }
}
function openSettings(){ setpanel.classList.add('on'); showSetPage(null); }
function closeSettings(){ setpanel.classList.remove('on'); }
function toggleSettings(){ setpanel.classList.contains('on') ? closeSettings() : openSettings(); }
(function bindSettings(){
  const bs = document.getElementById('bset');
  const sp = document.getElementById('setpanel');
  bs.addEventListener('click', e => { e.stopPropagation(); toggleSettings(); });
  sp.querySelectorAll('.tbtn[data-pref]').forEach(b => b.addEventListener('click', () => {
    Bridge.set_theme(b.dataset.pref).then(()=>applyTheme(b.dataset.pref)).catch(_bridgeFail);
  }));
  sp.querySelectorAll('.tbtn[data-sep]').forEach(b => b.addEventListener('click', () => {
    const m = parseInt(b.dataset.sep,10);
    Bridge.set_time_sep(m).then(ok => { if(ok) applyTimeSep(m); }).catch(_bridgeFail);
  }));
  sp.querySelectorAll('.tbtn[data-agg]').forEach(b => b.addEventListener('click', () => {
    const m = parseInt(b.dataset.agg,10);
    Bridge.set_agg_ms(m).then(ok => { if(ok) applyAggMs(m); }).catch(_bridgeFail);
  }));
  sp.querySelectorAll('.cbtn').forEach(b => b.addEventListener('click', () => {
    Bridge.set_accent(b.dataset.accent).then(ok => { if(ok) applyAccent(b.dataset.accent); }).catch(_bridgeFail);
  }));
  document.getElementById('zminus').addEventListener('click', () => {
    Bridge.set_zoom(-1).then(z=>applyZoom(z)).catch(_bridgeFail);
  });
  document.getElementById('zplus').addEventListener('click', () => {
    Bridge.set_zoom(1).then(z=>applyZoom(z)).catch(_bridgeFail);
  });
  const fcb = document.getElementById('nflash'), scb = document.getElementById('nsound');
  const tcb = document.getElementById('ntoast');
  const syncNotify = () => { Bridge.set_notify(fcb.checked, scb.checked, tcb ? tcb.checked : null); };
  fcb.addEventListener('change', syncNotify);
  scb.addEventListener('change', syncNotify);
  if(tcb) tcb.addEventListener('change', syncNotify);
  const ssel = document.getElementById('sndsel'), sbtn = document.getElementById('sndprev');
  if(ssel){
    ssel.addEventListener('change', () => { Bridge.set_sound(ssel.value); });
    sbtn.addEventListener('click', () => { Bridge.preview_sound(ssel.value); });
    scb.addEventListener('change', syncSoundPick);
    syncSoundPick();
  }
  const nastart = document.getElementById('nastart'), ahint = document.getElementById('ahint');
  let ahintTimer = null;
  nastart.addEventListener('change', () => {
    Bridge.set_autostart(nastart.checked).then(r => {
      const en = (r && typeof r.enabled === 'boolean') ? r.enabled : nastart.checked;
      nastart.checked = en;
      if(ahint){
        ahint.className = 'sp-hint' + ((r && r.ok === false) ? '' : ' ok');
        ahint.textContent = (r && r.ok === false) ? '写入注册表失败，请以管理员身份重试'
                             : (en ? '已加入开机自启（HKCU Run）' : '已关闭开机自启');
      }
      clearTimeout(ahintTimer);
      if(r && r.ok !== false) ahintTimer = setTimeout(() => { if(ahint) ahint.textContent = ''; }, 3000);
    }).catch(_bridgeFail);
  });

  document.getElementById('sclose2').addEventListener('click', closeSettings);
  document.getElementById('blog').addEventListener('click', () => { Bridge.open_log(); });
  /* ---------- 软件更新（设置 → 通用「检查更新 / 立即更新」） ---------- */
  const upver = document.getElementById('upver'), upcheck = document.getElementById('upcheck'),
        upapply = document.getElementById('upapply'), upstatus = document.getElementById('upstatus');
  async function doUpdateCheck(){
    if(!upcheck || upcheck.disabled) return;
    if(typeof Bridge.update_check !== 'function'){ if(upstatus) upstatus.textContent = '当前端不支持软件更新'; return; }
    upcheck.disabled = true;
    if(upapply) upapply.style.display = 'none';
    if(upstatus){ upstatus.className = 'sp-hint'; upstatus.textContent = '正在检查更新…'; }
    try{
      const r = await Bridge.update_check();
      if(!r || r.ok === false){
        if(upstatus){ upstatus.className = 'sp-hint'; upstatus.textContent = '检查失败：' + ((r && r.error) || '未知错误'); }
        return;
      }
      if(upver && r.current_version) upver.textContent = 'v' + r.current_version;
      if(r.has_update){
        if(upstatus){ upstatus.className = 'sp-hint'; upstatus.textContent = '发现新版本 v' + r.latest_version + (r.notes ? '：' + r.notes : ''); }
        if(upapply){ upapply.style.display = ''; upapply.disabled = false; }
      }else{
        if(upstatus){ upstatus.className = 'sp-hint ok'; upstatus.textContent = '已是最新版本（v' + (r.latest_version || r.current_version || '') + '）'; }
      }
    }catch(e){
      if(upstatus){ upstatus.className = 'sp-hint'; upstatus.textContent = '检查失败：' + ((e && e.message) || e); }
    }finally{ upcheck.disabled = false; }
  }
  async function doUpdateApply(){
    if(!upapply || upapply.disabled) return;
    upapply.disabled = true;
    if(upcheck) upcheck.disabled = true;
    if(upstatus){ upstatus.className = 'sp-hint'; upstatus.textContent = '正在下载并更新…（请稍候）'; }
    try{
      let r = await Bridge.update_apply(false, false);
      if(r && r.ok !== false && r.needs_rule_confirm){
        const files = (r.rule_changes || []).map(x => String(x).replace('api_brain/rules/', ''));
        const shown = files.slice(0, 12).join('\n') + (files.length > 12 ? '\n…等 ' + files.length + ' 个文件' : '');
        if(window.confirm('本次更新会覆盖以下规则文件：\n' + shown + '\n\n覆盖前会自动备份旧文件。\n\n点【确定】：覆盖这些规则文件并继续更新\n点【取消】：选择保留本地规则、仅更新其他程序文件')){
          r = await Bridge.update_apply(true, false);
        }else{
          if(window.confirm('保留本地规则、只更新其他程序文件吗？\n\n点【确定】：跳过这些规则文件继续更新\n点【取消】：取消本次更新')){
            r = await Bridge.update_apply(false, true);
          }else{
            if(upstatus){ upstatus.className = 'sp-hint'; upstatus.textContent = '已取消更新，未修改任何文件'; }
            upapply.disabled = false;
            return;
          }
        }
      }
      if(!r || r.ok === false){
        if(upstatus){ upstatus.className = 'sp-hint'; upstatus.textContent = '更新失败：' + ((r && r.error) || '未知错误'); }
        upapply.disabled = false;
        return;
      }
      const keptRules = (r.skipped_rules && r.skipped_rules.length)
        ? '；已保留 ' + r.skipped_rules.length + ' 个本地规则文件（未覆盖）' : '';
      if(!r.count){
        if(upstatus){ upstatus.className = 'sp-hint'; upstatus.textContent = (r.message || '已是最新版本，无需更新') + keptRules; }
        if(r.applied_version && upver) upver.textContent = 'v' + r.applied_version;
        upapply.style.display = 'none';
        return;
      }
      if(upstatus){ upstatus.className = 'sp-hint ok'; upstatus.textContent = '已更新 ' + r.count + ' 个文件' + keptRules + (r.backup_dir ? '（旧文件已备份到「更新备份」）' : '') + '，重启聊天窗和大脑后生效'; }
      if(upver && r.applied_version) upver.textContent = 'v' + r.applied_version;
      upapply.style.display = 'none';
      if(typeof toast === 'function') toast('更新完成，重启后生效');
    }catch(e){
      if(upstatus){ upstatus.className = 'sp-hint'; upstatus.textContent = '更新失败：' + ((e && e.message) || e); }
      upapply.disabled = false;
    }finally{ if(upcheck) upcheck.disabled = false; }
  }
  if(upcheck) upcheck.addEventListener('click', doUpdateCheck);
  if(upapply) upapply.addEventListener('click', doUpdateApply);
  document.getElementById('clearrecents').addEventListener('click', () => {
    Bridge.clear_recent_faces().then(renderRecents).catch(_bridgeFail);
  });
  document.getElementById('hkreset').addEventListener('click', () => {
    Bridge.reset_hotkeys().then(r => { hotkeys = r; renderHkList(); refreshHotkeyTitles(); }).catch(_bridgeFail);
  });
  document.getElementById('setnav').addEventListener('click', e => {
    const b = e.target.closest('.snav');
    if(!b) return;
    if(b.dataset.page === 'guide'){ if(typeof window.openGuidePanel === 'function') window.openGuidePanel(); return; }
    showSetPage(b.dataset.page);
  });
  document.getElementById('sback').addEventListener('click', () => showSetPage(null));
  document.addEventListener('mousedown', e => {
    if(!sp.classList.contains('on')) return;
    if(sp.contains(e.target) || bs.contains(e.target)) return;
    closeSettings();
  });
  window.addEventListener('keydown', e => {
    if(e.key === 'Escape' && sp.classList.contains('on')){
      e.preventDefault(); e.stopPropagation(); closeSettings();
    }
  }, true);
  if(window.matchMedia){
    matchMedia('(prefers-color-scheme: light)').addEventListener('change', () => {
      if(themePref === 'system') applyTheme('system');
    });
  }
})();

function escMem(s){ return String(s == null ? '' : s).replace(/&/g,'&amp;').replace(/</g,'&lt;').replace(/>/g,'&gt;'); }
function syncSoundPick(){
  // 提示音开关关闭时，音效下拉与试听置灰（仍可见当前选中项）
  const scb0 = document.getElementById('nsound'), ssel0 = document.getElementById('sndsel'), sbtn0 = document.getElementById('sndprev');
  const dis = scb0 ? !scb0.checked : false;
  if(ssel0) ssel0.disabled = dis;
  if(sbtn0) sbtn0.disabled = dis;
}

/* ---------- 语音管理页（设置 · 语音，阶段4） ---------- */
function _vset(id, vid, val, suffix){
  const s = document.getElementById(id), v = document.getElementById(vid);
  if(s) s.value = val;
  if(v) v.textContent = val + (suffix || '');
}
let voiceSvc = '';
function _voiceSvcLabel(svc){
  return ({ready:'就绪', loading:'加载中', off:'未配置或未启动', occupied:'端口被占'})[svc] || '未就绪';
}
function _voiceWarnText(){
  const warn = document.getElementById('vwarn');
  if(!warn) return;
  const cb = document.getElementById('venabled');
  const enabled = !!(cb && cb.checked);
  if(voiceSvc === 'ready'){ warn.style.display = 'none'; warn.textContent = ''; return; }
  let txt = '⚠️ 语音后端' + _voiceSvcLabel(voiceSvc) + '，现在开启也只会在需要语音时回退为文字。';
  if(enabled) txt += ' 请先按《使用指南》语音章节配置并启动 TTS 服务。';
  warn.textContent = txt;
  warn.style.display = '';
}
function loadVoiceForm(){
  const vs = document.getElementById('vstate');
  if(vs) vs.textContent = '加载中…';
  voiceSvc = '';
  _voiceWarnText();
  Bridge.get_params().then(r => {
    if(!r || r.error || !r.cfg) return;
    const v = r.cfg.voice || {};
    document.getElementById('venabled').checked = !!v.enabled;
    _vset('vbase', 'vbasev', v.base == null ? 0.25 : v.base, '');
    _vset('vlo', 'vlov', v.clamp_lo == null ? 0.02 : v.clamp_lo, '');
    _vset('vhi', 'vhiv', v.clamp_hi == null ? 0.85 : v.clamp_hi, '');
    _voiceWarnText();
  }).catch(_bridgeFail);
  Bridge.get_voice_state().then(r => {
    const el = document.getElementById('vstate');
    if(!el) return;
    const st = (r && r.state) || null;
    voiceSvc = (r && r.svc) || 'off';
    const svc = _voiceSvcLabel(voiceSvc);
    if(!st){ el.textContent = '今日：还没有统计 · 服务：' + svc; _voiceWarnText(); return; }
    const blk = (st.block_scene || 0) + (st.block_disabled || 0) + (st.roll_block || 0);
    el.textContent = '今日：候选 ' + (st.cand || 0) + ' · 放行 ' + (st.allow || 0) + ' · 拦 ' + blk + ' · 服务：' + svc;
    _voiceWarnText();
  }).catch(_bridgeFail);
}
function saveVoice(){
  const g = id => document.getElementById(id);
  const num = id => parseFloat(g(id).value);
  const base = num('vbase'), lo = num('vlo'), hi = num('vhi');
  if(isNaN(base) || isNaN(lo) || isNaN(hi)){ toast('参数格式不对'); return; }
  if(hi < lo){ toast('概率上限不能小于下限'); return; }
  const enabled = g('venabled').checked;
  if(enabled && voiceSvc !== 'ready'){
    if(!window.confirm('语音后端' + _voiceSvcLabel(voiceSvc) + '，现在开启不会真的发出语音，只会回退为文字。\n\n请先按《使用指南》语音章节配置并启动 TTS 服务。\n仍要保存开启状态吗？')) return;
  }
  const voice = { enabled: enabled, base: base, clamp_lo: lo, clamp_hi: hi };
  const btn = g('vsave');
  btn.disabled = true; btn.textContent = '保存中…';
  Bridge.set_params({cfg: {voice: voice}}).then(r => {
    btn.disabled = false; btn.textContent = '保存并生效';
    if(!r || !r.ok){ toast('保存失败：' + escMem((r && r.error) || '未知')); return; }
    toast(enabled && voiceSvc !== 'ready' ? '已保存（语音后端未就绪，暂时只发文字）' : '已保存，大脑热重载生效');
    loadVoiceForm();
  }).catch(_bridgeFail);
}
['vbase','vlo','vhi'].forEach(id => {
  const s = document.getElementById(id);
  if(!s) return;
  const map = {vbase:'vbasev', vlo:'vlov', vhi:'vhiv'};
  s.addEventListener('input', () => {
    const v = document.getElementById(map[id]);
    if(v) v.textContent = s.value;
  });
});
(function bindVoice(){
  const sv = document.getElementById('vsave');
  if(sv) sv.addEventListener('click', saveVoice);
  const ve = document.getElementById('venabled');
  if(ve) ve.addEventListener('change', _voiceWarnText);
})();

/* ---------- 大脑参数面板（2026-09-18 方案） ---------- */
const parammask = document.getElementById('parammask');
const parampool = document.getElementById('parampool');
let pp = { cfg: null, prov: null, providers: [], status: null };
let ppPoll = null;
function openParam(){
  parampool.classList.add('on'); parammask.classList.add('on');
  const st = document.getElementById('ppstatus');
  st.innerHTML = '<span class="sk-line w60"></span><span class="sk-line w40"></span>';   /* 加载骨架（2026-12-28） */
  refreshParamStatus();
  Bridge.get_params().then(r => {
    if(!r || r.error){ st.innerHTML = '<span class="pp-stale">读取失败：' + escMem((r && r.error) || '未知') + '</span>'; return; }
    pp.cfg = r.cfg || {}; pp.prov = r.provider || {}; pp.providers = r.providers || [];
    renderParamForm();
  }).catch(_bridgeFail);
  startParamPoll();
}
function closeParam(){
  parampool.classList.remove('on'); parammask.classList.remove('on');
  stopParamPoll();
}
function refreshParamStatus(){
  Bridge.get_brain_status().then(r => {
    pp.status = (r && r.status) || null;
    const st = document.getElementById('ppstatus');
    if(!pp.status){ st.innerHTML = '<span class="pp-off"></span>大脑未运行（brain 启动后这里显示当前生效参数）'; return; }
    const s = pp.status;
    let h = '<span class="' + (s.need_restart ? 'pp-stale' : 'pp-live') + '"></span>';
    h += '<span class="pp-k">模型</span><b>' + escMem(s.model || 'auto') + '</b>' +
         ' · <span class="pp-k">温度</span><b>' + (s.temperature == null ? '—' : s.temperature) + '</b>' +
         ' · <span class="pp-k">tokens</span><b>' + (s.max_tokens == null ? '—' : s.max_tokens) + '</b>' +
         ' · <span class="pp-k">上下文</span><b>' + (s.history_tail == null ? '—' : s.history_tail) + '</b>';
    h += '<br><span class="pp-k">主动消息</span>' + (s.proactive_enabled ? '开' : '关') +
         ' · <span class="pp-k">进程</span>' + (s.pid || '?') +
         ' · <span class="pp-k">启动</span>' + escMem(s.started_at || '—');
    if(s.last_reload_at) h += '<br><span class="pp-k">最近生效</span>' + escMem(s.last_reload_at);
    if(s.need_restart) h += '<br><span class="pp-stale">⚠ 有改动需重启大脑才生效</span>';
    st.innerHTML = h;
    const pr = document.getElementById('pprestart');
    pr.style.display = s.need_restart ? '' : 'none';
  }).catch(_bridgeFail);
}
function renderParamForm(){
  const c = pp.cfg, p = pp.prov;
  const sel = document.getElementById('pprov');
  sel.innerHTML = pp.providers.map(n => '<option value="' + escMem(n) + '"' + (n === c.provider ? ' selected' : '') + '>' + escMem(n) + '</option>').join('');
  sel.addEventListener('change', () => { if(sel.value !== c.provider) sel.disabled = false; });
  document.getElementById('pmodel').value = p.model || '';
  const t = document.getElementById('ptemp');
  t.value = p.temperature == null ? 0.9 : p.temperature;
  const tv = document.getElementById('ptempv');
  tv.textContent = p.temperature == null ? '0.9' : p.temperature;
  t.addEventListener('input', () => { tv.textContent = t.value; });
  document.getElementById('ptoks').value = p.max_tokens == null ? 600 : p.max_tokens;
  document.getElementById('ptail').value = c.history_tail == null ? 40 : c.history_tail;
  document.getElementById('pside').value = c.side_history_tail == null ? 12 : c.side_history_tail;
  document.getElementById('pproactive').checked = !!(c.proactive && c.proactive.enabled);
  const pro = (c.proactive && typeof c.proactive === 'object') ? c.proactive : {};
  const g = id => document.getElementById(id);
  const put = (id, v) => { const e = g(id); if(e) e.value = (v == null ? '' : v); };
  /* — 什么时候可能开口 — */
  g('pwind0').value = pro.window_start || '09:00';
  g('pwind1').value = pro.window_end || '23:00';
  put('pidle',  pro.min_idle_minutes == null ? 15 : pro.min_idle_minutes);
  put('pboot',  pro.boot_cooldown_minutes == null ? 10 : pro.boot_cooldown_minutes);
  put('pgap',   pro.min_gap_minutes == null ? 40 : pro.min_gap_minutes);
  put('pmaxday', pro.max_per_day == null ? 5 : pro.max_per_day);
  put('pmaxrep', pro.max_replies == null ? 3 : pro.max_replies);
  put('pcheck', pro.check_interval_seconds == null ? 3 : +(pro.check_interval_seconds / 60).toFixed(2));
  put('prohist', pro.history_tail == null ? 30 : pro.history_tail);
  /* — 概率 — */
  put('pfloor', pro.p_floor == null ? 0.03 : pro.p_floor);
  put('pceil',  pro.p_ceil == null ? 0.85 : pro.p_ceil);
  put('ptau',   pro.ramp_tau == null ? 25 : pro.ramp_tau);
  /* — 续话 — */
  g('pfollow').checked = !!pro.followup_enabled;
  put('pfmin', pro.followup_min_silence == null ? 3 : pro.followup_min_silence);
  put('pfmax', pro.followup_max_silence == null ? 15 : pro.followup_max_silence);
  put('pfchance', pro.followup_chance == null ? 0.5 : pro.followup_chance);
  syncProBox(); updateCurveHint();
}
/* 主动消息细项：开关联动显隐 + 概率曲线实时预览 */
function syncProBox(){
  const on = document.getElementById('pproactive').checked;
  document.getElementById('probox').classList.toggle('on', !!on);
  const fo = document.getElementById('pfollow');
  const fb = document.getElementById('fobox');
  if(fo && fb) fb.classList.toggle('on', !!(fo.checked));
}
function updateCurveHint(){
  const g = id => document.getElementById(id);
  const el = g('pcurve'); if(!el) return;
  const idle0 = parseFloat(g('pidle').value) || 15;
  const pf = parseFloat(g('pfloor').value); const pc = parseFloat(g('pceil').value);
  const tau = parseFloat(g('ptau').value) || 25;
  if(isNaN(pf) || isNaN(pc)){ el.textContent = ''; return; }
  const P = m => Math.min(pc, pf + (pc - pf) * (1 - Math.exp(-Math.max(0, m - idle0) / Math.max(0.001, tau))));
  const q = x => (x * 100).toFixed(0) + '%';
  el.textContent = '沉默 ' + idle0 + ' 分 → ' + q(P(idle0)) +
                   ' · ' + (idle0 + 15) + ' 分 → ' + q(P(idle0 + 15)) +
                   ' · ' + (idle0 + 30) + ' 分 → ' + q(P(idle0 + 30)) +
                   ' · 1 小时 → ' + q(P(idle0 + 60));
}
['pidle','pfloor','pceil','ptau'].forEach(id => {
  const e = document.getElementById(id);
  if(e) e.addEventListener('input', updateCurveHint);
});
{
  const cb = document.getElementById('pproactive');
  if(cb) cb.addEventListener('change', syncProBox);
  const fb = document.getElementById('pfollow');
  if(fb) fb.addEventListener('change', syncProBox);
}
function saveParam(){
  if(!pp.cfg) return;
  const c = pp.cfg, p = pp.prov;
  const nprov = document.getElementById('pprov').value;
  const model = document.getElementById('pmodel').value.trim();
  const t = parseFloat(document.getElementById('ptemp').value);
  const toks = parseInt(document.getElementById('ptoks').value, 10);
  const tail = parseInt(document.getElementById('ptail').value, 10);
  const side = parseInt(document.getElementById('pside').value, 10);
  if(isNaN(t) || t < 0 || t > 2){ toast('温度需在 0–2 之间'); return; }
  if(isNaN(toks) || toks < 1 || toks > 8192){ toast('tokens 需在 1–8192 之间'); return; }
  if(isNaN(tail) || tail < 1 || tail > 200){ toast('上下文条数需在 1–200 之间'); return; }
  if(isNaN(side) || side < 0 || side > 50){ toast('副线注入条数需在 0–50 之间'); return; }
  const pro = (c.proactive && typeof c.proactive === 'object') ? JSON.parse(JSON.stringify(c.proactive)) : {};
  pro.enabled = document.getElementById('pproactive').checked;
  const g2 = id => document.getElementById(id);
  const vnum = id => parseFloat(g2(id).value);
  const vint = id => parseInt(g2(id).value, 10);
  const w0 = g2('pwind0').value.trim(), w1 = g2('pwind1').value.trim();
  const reT = /^\d{1,2}:\d{2}$/;
  if(!reT.test(w0) || !reT.test(w1)){ toast('开口时间窗格式要像 09:00 / 23:00'); return; }
  const chk = [
    ['pidle',   vnum, 1, 1440, '沉默门槛需在 1–1440 分钟'],
    ['pboot',   vnum, 0, 120,  '"开机后先安静"需在 0–120 分钟'],
    ['pgap',    vnum, 1, 1440, '"两次主动最少间隔"需在 1–1440 分钟'],
    ['pmaxday', vint, 0, 20,   '"每天最多"需在 0–20 条'],
    ['pmaxrep', vint, 1, 8,    '"一次最多连发"需在 1–8 条'],
    ['pcheck',  vnum, 0.5, 60, '"抽签频率"需在 0.5–60 分钟'],
    ['prohist', vint, 5, 200,  '"参考聊天记录条数"需在 5–200'],
    ['pfloor',  vnum, 0, 1,    '概率下限需在 0–1'],
    ['pceil',   vnum, 0, 1,    '概率上限需在 0–1'],
    ['ptau',    vnum, 1, 240,  '"爬升速度"需在 1–240 分钟'],
    ['pfmin',   vnum, 1, 60,   '续话沉默下限需在 1–60 分钟'],
    ['pfmax',   vnum, 1, 240,  '续话沉默上限需在 1–240 分钟'],
    ['pfchance',vnum, 0, 1,    '续话概率需在 0–1']
  ];
  for(const [id, f, lo, hi, msg] of chk){
    const v = f(id);
    if(isNaN(v) || v < lo || v > hi){ toast(msg); return; }
  }
  const pf2 = vnum('pfloor'), pc2 = vnum('pceil');
  if(pc2 < pf2){ toast('概率上限不能小于下限'); return; }
  const pfm = vnum('pfmin'), pfx = vnum('pfmax');
  if(pfx < pfm){ toast('续话的沉默上限不能小于下限'); return; }
  /* 写回（全部中文标签对应的配置键） */
  pro.window_start = w0;   pro.window_end = w1;
  pro.min_idle_minutes = vnum('pidle');
  pro.boot_cooldown_minutes = vnum('pboot');
  pro.min_gap_minutes = vnum('pgap');
  pro.max_per_day = vint('pmaxday');
  pro.max_replies = vint('pmaxrep');
  pro.check_interval_seconds = Math.round(vnum('pcheck') * 60);
  pro.history_tail = vint('prohist');
  pro.p_floor = pf2;  pro.p_ceil = pc2;  pro.ramp_tau = vnum('ptau');
  pro.followup_enabled = g2('pfollow').checked;
  pro.followup_min_silence = pfm;
  pro.followup_max_silence = pfx;
  pro.followup_chance = vnum('pfchance');
  delete pro.chance;   // 固定概率已被概率曲线取代，清掉避免配置里留孤儿键
  const payload = {
    cfg: { provider: nprov, history_tail: tail, side_history_tail: side, proactive: pro },
    provider: { model: model, temperature: t, max_tokens: toks }
  };
  const btn = document.getElementById('ppsave');
  btn.disabled = true; btn.textContent = '保存中…';
  Bridge.set_params(payload).then(r => {
    btn.disabled = false; btn.textContent = '保存并生效';
    if(!r || !r.ok){ toast('保存失败：' + escMem((r && r.error) || '未知')); return; }
    toast('已保存，大脑热重载生效');
    // 刷新表单与生效状态（provider 切换后面板跟着变）
    Bridge.get_params().then(r2 => {
      if(r2 && r2.ok){ pp.cfg = r2.cfg; pp.prov = r2.provider; pp.providers = r2.providers || []; renderParamForm(); }
    }).catch(_bridgeFail);
    refreshParamStatus();
  }).catch(_bridgeFail);
}
function restoreParam(){
  const btn = document.getElementById('pprestore');
  btn.disabled = true; btn.textContent = '恢复中…';
  Bridge.restore_backup('cfg').then(r1 => {
    let chain = Promise.resolve(r1);
    if(r1 && r1.ok) chain = chain.then(() => Bridge.restore_backup('provider'));
    chain.then(r2 => {
      btn.disabled = false; btn.textContent = '恢复上次备份';
      if(r1 && r1.error){ toast('恢复失败：' + escMem(r1.error)); return; }
      toast('已恢复上次备份' + ((r2 && r2.ok) ? '' : '（provider 无备份）'));
      Bridge.get_params().then(r3 => {
        if(r3 && r3.ok){ pp.cfg = r3.cfg; pp.prov = r3.provider; pp.providers = r3.providers || []; renderParamForm(); }
      }).catch(_bridgeFail);
      refreshParamStatus();
    });
  }).catch(_bridgeFail);
}
function startParamPoll(){ stopParamPoll(); ppPoll = setInterval(refreshParamStatus, 3000); }
function stopParamPoll(){ if(ppPoll){ clearInterval(ppPoll); ppPoll = null; } }
(function bindParam(){
  document.getElementById('paramclose').addEventListener('click', closeParam);
  parammask.addEventListener('click', closeParam);
  document.getElementById('ppsave').addEventListener('click', saveParam);
  document.getElementById('pprestore').addEventListener('click', restoreParam);
  document.getElementById('ppstart').addEventListener('click', () => Bridge.start_brain());
  window.addEventListener('keydown', e => {
    if(e.key === 'Escape' && parampool.classList.contains('on')){
      e.preventDefault(); e.stopPropagation(); closeParam();
    }
  }, true);
})();

/* ---------- 鼠标缩放拖拽（物理像素直通） ---------- */
const rz = document.getElementById('rz');
let rzState = null, rzPending = null;
function rzStart(e, d){
  if(e.button !== 0) return;
  e.preventDefault();
  if(!Bridge.isReady()) return;
  // get_win_size 是异步的：等待期间鼠标已移动的话，把基线跟到最新位置，否则首帧会跳一段
  rzPending = { d, sx: e.screenX, sy: e.screenY };
  Bridge.get_win_size().then(sz => {
    if(!rzPending) return;                       // 期间已松手
    if(!sz || !sz.width){ rzPending = null; return; }
    const p = rzPending; rzPending = null;
    rzState = { d, sx: p.sx, sy: p.sy,
                x: sz.x || 0, y: sz.y || 0, w: sz.width, h: sz.height, raf: 0 };
    document.body.classList.add('rz-ing');
  }).catch(_bridgeFail);
}
function rzMove(e){
  if(rzPending){ rzPending.sx = e.screenX; rzPending.sy = e.screenY; return; }
  if(!rzState) return;
  e.preventDefault();
  const dx = e.screenX - rzState.sx, dy = e.screenY - rzState.sy;
  const d = rzState.d;
  let nw = rzState.w, nh = rzState.h, nx = rzState.x, ny = rzState.y;
  if(d.indexOf('e') >= 0) nw = rzState.w + dx;
  if(d.indexOf('s') >= 0) nh = rzState.h + dy;
  if(d.indexOf('w') >= 0){ nw = rzState.w - dx; nx = rzState.x + dx; }
  if(d.indexOf('n') >= 0){ nh = rzState.h - dy; ny = rzState.y + dy; }
  nw = Math.round(nw); nh = Math.round(nh);
  // 左/上边夹到最小值时，位置必须同步停在原地（锚住右/下边缘）。
  // 只夹尺寸不夹位置 → 宽度到底后继续拖会变成「移动窗口」（只在左侧出现）。
  if(d.indexOf('w') >= 0 && nw < 560){ nw = 560; nx = rzState.x + (rzState.w - nw); }
  if(d.indexOf('n') >= 0 && nh < 620){ nh = 620; ny = rzState.y + (rzState.h - nh); }
  const cur = { x: Math.round(nx), y: Math.round(ny), w: nw, h: nh };
  if(!rzState.raf){
    const s = rzState;
    rzState.raf = requestAnimationFrame(() => {
      if(rzState !== s) return;   // 松手后 rzEnd 已清空 rzState，跳过本帧
      rzState.raf = 0;
      if(!Bridge.isReady()) return;
      // 一次原子调用同时设位置+尺寸；不再「先 move_to 再 resize_win」（两步之间互相覆盖 → 窗口被拖走）
      if(Bridge.set_rect) Bridge.set_rect(cur.x, cur.y, cur.w, cur.h);
      else {
        if(d.indexOf('w') >= 0 || d.indexOf('n') >= 0) Bridge.move_to(cur.x, cur.y);
        Bridge.resize_win(cur.w, cur.h);
      }
    });
  }
}
function rzEnd(){ rzPending = null; if(!rzState) return; rzState = null; document.body.classList.remove('rz-ing'); }
rz.addEventListener('mousedown', e => {
  const h = e.target.closest('.rz-h');
  if(h) rzStart(e, h.getAttribute('d'));
});
window.addEventListener('mousemove', rzMove);
window.addEventListener('mouseup', rzEnd);

/* ============ 界面插件化 · 地基：插件表 + 装载器 + 插件管理面板 ============ */
/* ---------- 插件表（开关/文案来自 brain_config.json 的 plugins 键；SVG 与搬迁前逐字符一致） ---------- */
const PLUGINS = {};
const HERO_ACTIONS = {};
const HERO_BTN_IDS = {};   // 兜底空表：renderHeroBtn / removeHeroBtn 仍读它（04-warp-qq R-1）
function renderHeroBtn(id, p){
  const box = document.getElementById('hcbtns');
  if(!box) return;
  const bid = (p && p.btnId) || HERO_BTN_IDS[id];
  if(document.getElementById(bid)) return;                     // 幂等：已在就返回，不重复渲染
  const b = document.createElement('button');
  b.className = 'hc-mem';
  b.id = bid;
  b.title = (p && p.title) || (p && p.label) || id;
  b.innerHTML = ((p && p.svg) || '') + escMem((p && p.label) || id) + '<span class="arr">›</span>';
  b.addEventListener('click', e => {
    e.stopPropagation();
    const act = HERO_ACTIONS[id];
    if(act) act();
  });
  box.appendChild(b);
}
function removeHeroBtn(id){
  const bid = (PLUGINS[id] && PLUGINS[id].btnId) || HERO_BTN_IDS[id];
  const el = document.getElementById(bid);
  if(el) el.remove();                                          // DOM 移除 = 事件随元素解绑
}
/* ---------- 顺序热加载（R-10）---------- */
/* 把人物卡入口按钮按新 order 重排：只移动 DOM 节点。
   ⛔ 绝不许用 unmount()+install() 重排 —— phone/qq 的 unmount 是"真关"（会停 19078 / 拦 QQ / mode 切回 online）。 */
function syncHeroOrder(order){
  const box = document.getElementById('hcbtns');
  if(!box || !Array.isArray(order)) return;
  order.forEach(id => {
    const P = PLUGINS[id];
    const bid = (P && P.btnId) || HERO_BTN_IDS[id];
    const el = bid && document.getElementById(bid);
    if(el) box.appendChild(el);          /* appendChild 对已存在节点 = 移到末尾 ⇒ 依次 append 即完成重排 */
  });
}
/* ---------- 装载器补全（R-6）：外部插件注册 + entry 动态注入 ---------- */
function registerPlugin(def){
  if(!def || !def.id) return;
  PLUGINS[def.id] = def;                    // ★ 与内置表同源 ⇒ 渲染/热切换/unmount 一行不改
}
window.registerPlugin = registerPlugin;
const PLUGIN_LOADED = {};                   // id -> true（已注入过）；幂等由装载器自己判
function loadExternalPlugin(id, entry){
  return new Promise(res => {
    if(PLUGIN_LOADED[id]) return res(!!PLUGINS[id]);          // 幂等：已注入过
    const s = document.createElement('script');
    s.src = entry;                                            // 相对 ui/，如 "plugins/memory/memory.js"
    let done = false;
    const finish = ok => { if(done) return; done = true; res(ok); };
    const timer = setTimeout(() => finish(false), 3000);      // 3s 超时兜底（file:// onerror 偶发不触发）
    s.onload  = () => { clearTimeout(timer); PLUGIN_LOADED[id] = true; finish(!!PLUGINS[id]); };
    s.onerror = () => { clearTimeout(timer); finish(false); };
    document.body.appendChild(s);
  });
}
async function mountPlugins(){
  /* 装载循环：按 order 遍历，enabled 才 install；拉表失败/抛错 ⇒ 降级默认全开，不许白屏 */
  let data = null;
  try{
    const plg = await Bridge.get_plugins();
    data = (plg && (plg.plugins || plg)) || null;
  }catch(_){ data = null; }
  if(!data || !data.items || !Array.isArray(data.order)){
    /* R-2：拉表失败 ⇒ 按默认表直接注入，别退化成"一个按钮都没有"（04-warp-qq R-2） */
    /* ⚠️ 加新插件时这几张降级表也要同步。
       否则「拉表失败」这个兜底路径下新插件不会出现。 */
    const DEF_ORDER = ['memory','qq','warp','phone','background'];
    const DEF_ENTRY = { memory:'plugins/memory/memory.js', qq:'plugins/qq/qq.js',
                        warp:'plugins/warp/warp.js', phone:'plugins/phone/phone.js',
                        background:'plugins/background/background.js' };
    for(const id of DEF_ORDER){
      if(!PLUGINS[id] && DEF_ENTRY[id]){ try{ await loadExternalPlugin(id, DEF_ENTRY[id]); }catch(e){ console.warn('[app] 加载外部插件失败 ' + id + '：', e); } }
    }
    Object.keys(PLUGINS).forEach(id => { try{ PLUGINS[id].install(); }catch(e){ console.warn('[app] 插件 install 失败 ' + id + '：', e); } });
    return;
  }
  for(const id of data.order){
    const it = data.items[id];
    if(it && it.enabled === false) continue;                   // 关掉 ⇒ 不渲染
    const entry = (it && it.entry) || null;
    if(entry){
      /* 外部插件：先注入注册，成功才 install；失败/超时 ⇒ 跳过 + warn，不阻断启动 */
      try{
        const ok = await loadExternalPlugin(id, entry);
        if(!ok){ console.warn('外部插件装载失败，已跳过：' + id + ' (' + entry + ')'); continue; }
      }catch(err){ console.warn('外部插件装载异常，已跳过：' + id, err); continue; }
    }
    const P = PLUGINS[id];
    if(!P) continue;
    try{ await P.install(); }catch(err){ console.warn('插件装载失败：' + id, err); }
  }
}
/* ---------- 插件管理面板（设置页第 7 页） ---------- */
let plgBusy = false;
function refreshPlg(){
  if(!Bridge.get_plugins) return;
  Bridge.get_plugins().then(r => {
    const data = (r && (r.plugins || r)) || null;
    if(!data || !data.items || !Array.isArray(data.order)) return;
    renderPlg(data);
  }).catch(_bridgeFail);
}
function renderPlg(data){
  const list = document.getElementById('plglist');
  if(!list) return;
  list.innerHTML = (data.order || []).map(id => {
    const it = data.items[id] || {};
    const P = PLUGINS[id];
    const on = it.enabled !== false;
    const hint = (on || !it.off_hint) ? '' : '<div class="plg-hint">' + escMem(it.off_hint) + '</div>';
    return '<div class="plg-row" data-id="' + escMem(id) + '">'
      + '<span class="plg-handle" title="拖拽排序"><svg viewBox="0 0 10 16" width="10" height="16" fill="currentColor" aria-hidden="true"><circle cx="2.5" cy="3" r="1.5"/><circle cx="7.5" cy="3" r="1.5"/><circle cx="2.5" cy="8" r="1.5"/><circle cx="7.5" cy="8" r="1.5"/><circle cx="2.5" cy="13" r="1.5"/><circle cx="7.5" cy="13" r="1.5"/></svg></span>'
      + '<div class="plg-name"><div class="plg-label">' + escMem(it.label || (P && P.label) || id) + '</div>'
      + '<div class="plg-desc">' + escMem(it.desc || '') + '</div>' + hint + '</div>'
      + '<label class="plg-switch"><input type="checkbox" data-id="' + escMem(id) + '"' + (on ? ' checked' : '') + '><span></span></label>'
      + '</div>';
  }).join('');
  bindPlgRow(list, data);
}
function bindPlgRow(list, data){
  list.querySelectorAll('.plg-switch input').forEach(chk => {
    chk.addEventListener('change', async () => {
      if(plgBusy){ chk.checked = !chk.checked; return; }
      const id = chk.dataset.id;
      const want = chk.checked;
      const it = (data.items && data.items[id]) || {};
      let P = PLUGINS[id];
      plgBusy = true;
      const rollback = msg => { chk.checked = !want; plgBusy = false; toast(msg || '操作失败，已回滚'); refreshPlg(); };
      if(want){
        /* 开启：外部插件先注入注册（幂等）→ install() 成功 → 再落盘 */
        let installed = true;
        if(!P && it.entry){
          try{ installed = await loadExternalPlugin(id, it.entry); }catch(_){ installed = false; }
        }
        P = PLUGINS[id];
        if(P){ try{ await P.install(); }catch(_){ installed = false; } }
        if(!installed){ rollback('开启失败'); return; }
      } else {
        /* 关闭：先 unmount() 成功 → 再落盘（铁律一）；失败回滚开关（铁律二） */
        let unmounted = true;
        if(P){ try{ await P.unmount(); }catch(_){ unmounted = false; } }
        if(!unmounted){ rollback('关闭失败：无法卸载'); return; }
      }
      Bridge.set_plugin_enabled(id, want).then(r => {
        plgBusy = false;
        if(!r || r.ok !== true){ chk.checked = !want; toast('配置写入失败，已回滚'); refreshPlg(); return; }
        toast(want ? '已开启「' + (PLUGINS[id] ? PLUGINS[id].label : id) + '」' : '已关闭「' + (PLUGINS[id] ? PLUGINS[id].label : id) + '」');
        refreshPlg();
      }).catch(_bridgeFail);
    });
  });
  /* 拖拽排序（R-9）：pointer 事件实现 —— WebView2 不支持 HTML5 DnD（实测两次失败），
     改用本窗口已验证可用的 mousedown/mousemove/mouseup（顶栏拖窗、窗口缩放用的同一套）。
     抓取区 = 整行（开关区除外）；移动 ≥4px 才算拖；实时跟随；Esc / 失焦 取消。 */
  let dragRow = null, dragY0 = 0, dragMoved = false, dragOrig = null;
  const plgRows = () => [...list.querySelectorAll('.plg-row')];
  function plgEndDrag(commit){
    if(!dragRow){ plgCleanup(); return; }
    const ids = plgRows().map(r => r.dataset.id);
    const changed = dragMoved && ids.join() !== (dragOrig || []).join();
    if(commit && changed && Bridge.set_plugin_order){
      Bridge.set_plugin_order(ids).then(r => {
        if(r && r.ok){ data.order = ids; syncHeroOrder(ids); toast('顺序已更新'); refreshPlg(); }
        else { refreshPlg(); toast('排序保存失败'); }
      }).catch(_bridgeFail);
    } else {
      refreshPlg();                     /* 取消 / 没变化：按原顺序重渲染 */
    }
    plgCleanup();
  }
  function plgCleanup(){
    dragRow = null; dragMoved = false; dragOrig = null;
    document.body.classList.remove('plg-dragging');
    plgRows().forEach(r => r.classList.remove('dragging'));
    window.removeEventListener('mousemove', plgMove);
    window.removeEventListener('mouseup', plgUp);
    window.removeEventListener('blur', plgBlur);
    window.removeEventListener('keydown', plgKey);
  }
  function plgMove(e){
    if(!dragRow) return;
    if(!dragMoved){
      if(Math.abs(e.clientY - dragY0) < 4) return;          /* 4px 阈值：轻点不算拖 */
      dragMoved = true;
      dragRow.classList.add('dragging');
      document.body.classList.add('plg-dragging');
    }
    e.preventDefault();
    const others = plgRows().filter(r => r !== dragRow);
    const after = others.find(r => e.clientY < r.getBoundingClientRect().top + r.offsetHeight / 2);
    if(after) list.insertBefore(dragRow, after); else list.appendChild(dragRow);
  }
  function plgUp(){ plgEndDrag(true); }
  function plgBlur(){ plgEndDrag(false); }
  function plgKey(e){ if(e.key === 'Escape') plgEndDrag(false); }
  list.querySelectorAll('.plg-row').forEach(row => {
    row.addEventListener('mousedown', e => {
      if(e.button !== 0) return;                            /* 只左键 */
      if(e.target.closest('.plg-switch')) return;           /* 开关区不拖（防误点） */
      if(plgBusy) return;
      dragRow = row; dragY0 = e.clientY; dragMoved = false;
      dragOrig = plgRows().map(r => r.dataset.id);
      window.addEventListener('mousemove', plgMove);
      window.addEventListener('mouseup', plgUp);
      window.addEventListener('blur', plgBlur);
      window.addEventListener('keydown', plgKey);
      e.preventDefault();                                   /* 防拖拽时选中文字 */
    });
  });
}
async function resetPlg(){
  /* 一键恢复默认：全部启用 + 默认顺序（立即生效，不重启窗口） */
  if(!Bridge.set_plugin_order || !Bridge.set_plugin_enabled){ toast('当前环境不支持'); return; }
  /* R-7 修补（04-warp-qq 授权例外）：启动时被禁用的外部插件脚本没注入 ⇒ 不在 PLUGINS ⇒ 先补注入，否则"恢复默认"是假成功 */
  let items = null;
  try{
    const r = await Bridge.get_plugins();
    const d = (r && (r.plugins || r)) || null;
    if(d && d.items) items = d.items;
  }catch(e){ console.warn('[app] 读取插件清单失败（继续用默认）：', e); }
  for(const id of ['memory','qq','warp','phone','background']){
    const it = (items && items[id]) || {};
    if(it.entry && !PLUGINS[id]){ try{ await loadExternalPlugin(id, it.entry); }catch(e){ console.warn('[app] 恢复默认时加载插件失败 ' + id + '：', e); } }
  }
  Bridge.set_plugin_enabled('memory', true)
    .then(() => Bridge.set_plugin_enabled('qq', true))
    .then(() => Bridge.set_plugin_enabled('warp', true))
    .then(() => Bridge.set_plugin_enabled('phone', true))
    .then(() => Bridge.set_plugin_enabled('background', true))
    .then(() => Bridge.set_plugin_order(['memory', 'qq', 'warp', 'phone', 'background']))
    .then(() => {
      Object.keys(PLUGINS).forEach(id => { try{ PLUGINS[id].install(); }catch(e){ console.warn('[app] 恢复默认时 install 失败 ' + id + '：', e); } });
      syncHeroOrder(['memory', 'qq', 'warp', 'phone', 'background']);   /* R-10：新出现的按钮也要落到默认位置 */
      refreshPlg();
      toast('已恢复默认（全部启用）');
    }).catch(_bridgeFail);
}
(function bindPlgPanel(){
  const rs = document.getElementById('plgreset');
  if(rs) rs.addEventListener('click', resetPlg);
})();

/* ---------- 能力适配（caps）：隐藏桌面专有控件（手机端生效） ---------- */
function applyCaps(caps){
  if(!caps) return;
  const hide = id => { const el = document.getElementById(id); if(el) el.style.display = 'none'; };
  if(!caps.winControls){ hide('bmin'); hide('bclose'); }
  if(!caps.aggregate){ hide('aggrow'); hide('flash'); }
  if(!caps.autostart){ hide('nastart'); hide('nastartrow'); }
  if(!caps.statusPill) hide('pill');
  if(!caps.memPanel) hide('hcmem');
  if(!caps.paramPanel) hide('bstart');
  if(!caps.warp) hide('hcwarp');
  if(!caps.qqPanel) hide('hcqq');
  if(!caps.soundPicker) hide('sndpick');
  if(!caps.mobileSwitch) hide('hcphone');
  if(caps.update === false){ ['upsec','uprow','upver','upcheck','upapply','upstatus'].forEach(hide); }
  if(!caps.resize) document.body.classList.add('no-resize');
}

/* ---------- 初始化 ---------- */
async function init(){
  try{
    applyCaps(Bridge.caps);
    await Bridge.page_ready();
    const initData = await Bridge.get_init();
    /* 2026-12-27 世界形态先于 mountPlugins：插件（去那边/见面）注册时要按形态取文案与显隐 */
    if(initData && initData.world){
      WORLD_CFG = Object.assign({}, WORLD_FALLBACK, initData.world);
      if(!Array.isArray(WORLD_CFG.allowed_modes) || !WORLD_CFG.allowed_modes.length) WORLD_CFG.allowed_modes = WORLD_FALLBACK.allowed_modes;
      if(!WORLD_CFG.default_mode) WORLD_CFG.default_mode = (WORLD_CFG.mode === 'one' ? 'sim_phone' : 'online');
    }
    worldMode = _defaultMode();
    document.body.classList.toggle('world-one', _isOneWorld());
    document.body.classList.toggle('world-sim', worldMode !== 'online');
    document.body.classList.toggle('world-warm', _isOneWorld() ? (worldMode === 'sim_face') : (worldMode !== 'online'));
    document.body.classList.toggle('mode-phone', worldMode === 'sim_phone');
    await mountPlugins();          // 插件装载（地基）：按表渲染人物卡入口；拉表失败降级默认全开
    applyCaps(Bridge.caps);        // 动态按钮渲染后再按 caps 隐藏（手机端生效）
    if(initData && initData.draft){ inp.innerHTML = renderDraftToEdit(initData.draft); sync(); }
    if(initData){
      if(initData.theme) applyTheme(initData.theme);
      if(initData.accent_color) applyAccent(initData.accent_color);
      if(initData.time_sep != null) applyTimeSep(initData.time_sep);
      if(initData.agg_ms != null) applyAggMs(Math.round(initData.agg_ms/1000));
      if(initData.agg_ms != null) applyAggMs(Math.round(initData.agg_ms/1000));
      if(initData.zoom) applyZoom(initData.zoom);
      const fcb = document.getElementById('nflash'), scb = document.getElementById('nsound');
      const tcb = document.getElementById('ntoast');
      if(typeof initData.notify_flash === 'boolean') fcb.checked = initData.notify_flash;
      if(typeof initData.notify_sound === 'boolean') scb.checked = initData.notify_sound;
      if(tcb && typeof initData.notify_toast === 'boolean') tcb.checked = initData.notify_toast;
      if(initData.sounds && initData.sounds.length){
        const ssel2 = document.getElementById('sndsel');
        if(ssel2){
          ssel2.innerHTML = initData.sounds.map(s => '<option value="' + escMem(s) + '">' + escMem(s) + '</option>').join('');
          if(initData.sound_name) ssel2.value = initData.sound_name;
        }
      }
      syncSoundPick();
      if(typeof initData.autostart === 'boolean') document.getElementById('nastart').checked = initData.autostart;
      if(initData.app_version){ const _uv = document.getElementById('upver'); if(_uv) _uv.textContent = 'v' + initData.app_version; }
      if(initData.nick_me) NICK_ME = initData.nick_me;
      if(initData.nick_ai) NICK_AI = initData.nick_ai;
      PROFILE = initData.profile || '';
      const pgName = document.getElementById('pgName');
      if(pgName) pgName.textContent = NICK_AI;
      if(initData.ava) AVA = initData.ava;   // 开源解耦 W4：实例头像/人物卡副标题由服务端下发
      document.querySelectorAll('img[data-ava]').forEach(im => { im.src = AVA; });
      if(tname) tname.textContent = NICK_AI;
      if(hcName) hcName.textContent = NICK_AI;
      document.title = NICK_AI;
      const pfTitle = document.getElementById('pfTitle');
      if(pfTitle) pfTitle.textContent = NICK_AI + ' · 小手机';
      const hcsb = document.getElementById('hcsb');
      if(hcsb) hcsb.textContent = initData.profile || '';
      if(inp) inp.setAttribute('placeholder', '跟' + NICK_AI + '说点什么…');
    }
    /* 减弱视觉效果开关（本地偏好，不依赖 Python 桥） */
    const rfx = document.getElementById('nofx');
    if(rfx){
      let on = false; try{ on = localStorage.getItem('sim_reduce_fx') === '1'; }catch(_){}
      rfx.checked = on;
      document.body.classList.toggle('reduce-fx', on);
      rfx.addEventListener('change', () => {
        document.body.classList.toggle('reduce-fx', rfx.checked);
        try{ localStorage.setItem('sim_reduce_fx', rfx.checked ? '1' : '0'); }catch(_){}
      });
    }
    if(Bridge.get_ui_mode){                     // 世界状态：启动恢复上次世界 + 续心跳（非法/不允许 → 当前形态默认态）
      const m = await Bridge.get_ui_mode();
      const target = (m && _allowedModes().includes(m)) ? m : _defaultMode();
      if(target !== worldMode || target !== 'online') setWorld(target, true);
    }
    if(Bridge.get_hotkeys){
      const hkr = await Bridge.get_hotkeys();
      if(hkr){ hotkeys = Object.assign({}, DEFAULT_HOTKEYS, hkr); renderHkList(); refreshHotkeyTitles(); }
    }
    const hist = await Bridge.load_history();
    renderItems(hist.items || hist);
    if(Bridge.start_poll){
      const onNew = it => {
        if(it.t === 'msg') App.appendMsg(it.who, it.tokens, it.ts, null, it.text, it.seq, it.name);   // P0-1b：bridge 回调补 replyTo/text/seq/name，否则经 bridge 推送的配角气泡名字栏会退回主角色
        else if(it.t === 'sys') App.appendSys(it.text, !!it.err);
      };
      Bridge.start_poll(hist.last_seq || 0, onNew);
    }
    if(Bridge.caps && !Bridge.caps.aggregate) App.setSendEnabled(true);  // 手机直连：初始化即启用发送
    await Bridge.request_status();
  }catch(err){
    renderItems([{t:'sys', text:'初始化失败：' + err, err:true}]);
  }
}
/* 桥就绪后初始化；2 秒未就绪则降级为只读预览 */
Bridge.ready(() => { init(); });
setTimeout(() => {
  if(Bridge.isReady()) return;
  renderItems([{t:'sys', text:'当前为纯预览模式（未连接 Python 桥），请通过 sim_chat_web.pyw 启动。', err:true}]);
  pill.className = 'pill st-err';
  pilltext.textContent = '未连接 Python 桥';
  tstatus.textContent = '未连接 Python 桥';
}, 2000);

/* ---------- 参数面板·标签页切换（2026-09-20） ---------- */
(function(){
  const tabs = document.querySelectorAll('.pp-tab');
  tabs.forEach(b => b.addEventListener('click', () => {
    tabs.forEach(x => x.classList.toggle('on', x === b));
    const id = 'ppane-' + b.dataset.pptab;
    document.querySelectorAll('#parampool .pp-pane').forEach(pn => pn.classList.toggle('on', pn.id === id));
  }));
})();

/* ================================================================
   使用指南助手（设置 → 使用指南）
   ================================================================ */
(function initGuidePanel(){
  const panel = document.getElementById('guidepanel');
  if(!panel) return;
  const mask = document.getElementById('guidemask');
  const chatEl = document.getElementById('guidChat');
  const chapterList = document.getElementById('guidChapterList');
  const side = document.getElementById('guidSide');
  const metaEl = document.getElementById('guidMeta');
  const input = document.getElementById('guidInput');
  const sendBtn = document.getElementById('guidSend');
  const src = document.getElementById('guidesrc');
  const srcTitle = document.getElementById('guideSrcTitle');
  const srcPath = document.getElementById('guideSrcPath');
  const srcBody = document.getElementById('guideSrcBody');
  const srcMask = document.getElementById('guidesrcmask');
  const srcClose = document.getElementById('guideSrcClose');
  const srcPrev = document.getElementById('guideSrcPrev');
  const srcNext = document.getElementById('guideSrcNext');
  const srcBackChat = document.getElementById('guideSrcBackChat');
  const chapterSearch = document.getElementById('guidChapterSearch');

  let sections = [];
  let sectionMap = {};
  let loaded = false;
  let busy = false;
  let history = [];
  let expanded = new Set();
  let chapterQuery = '';
  let currentSourceId = '';

  function gdEsc(s){
    return String(s == null ? '' : s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
  }
  function gdInline(s){
    const codes = [];
    s = s.replace(/`([^`\n]+)`/g, (m, c) => {
      codes.push('<code>' + c + '</code>');
      return '\u0000C' + (codes.length - 1) + '\u0000';
    });
    s = s.replace(/\*\*([^*\n]+)\*\*/g, '<strong>$1</strong>');
    s = s.replace(/\[([^\]\n]+)\]\((https?:\/\/[^\s)]+)\)/g, '<a href="$2" target="_blank" rel="noopener noreferrer">$1</a>');
    s = s.replace(/\u0000C(\d+)\u0000/g, (m, i) => codes[+i] || '');
    return s;
  }
  function gdSplitRow(line){
    let t = String(line || '').trim();
    if(t.startsWith('|')) t = t.slice(1);
    if(t.endsWith('|')) t = t.slice(0, -1);
    return t.split('|').map(x => x.trim());
  }
  function gdMd(srcText){
    let text = gdEsc(String(srcText || '').replace(/\r\n/g, '\n'));
    const fences = [];
    text = text.replace(/```[^\n]*\n([\s\S]*?)```/g, (m, code) => {
      fences.push('<pre><code>' + code.replace(/\n$/, '') + '</code></pre>');
      return '\u0000F' + (fences.length - 1) + '\u0000';
    });
    const lines = text.split('\n');
    const out = [];
    let i = 0;
    const isBlockStart = ln => /^\s*(#{1,5}\s+|[-*+]\s+|\d+[.)]\s+|>\s?|```)/.test(ln) || /^\s*(---+|\*\*\*+)\s*$/.test(ln);
    while(i < lines.length){
      const line = lines[i];
      if(!line.trim()){ i++; continue; }
      const fm = line.trim().match(/^\u0000F(\d+)\u0000$/);
      if(fm){ out.push(fences[+fm[1]] || ''); i++; continue; }
      if(/^\s*(---+|\*\*\*+)\s*$/.test(line)){ out.push('<hr>'); i++; continue; }
      const hm = line.match(/^\s*(#{1,5})\s+(.+?)\s*$/);
      if(hm){ out.push('<h' + (hm[1].length <= 2 ? '4' : '5') + '>' + gdInline(hm[2]) + '</h' + (hm[1].length <= 2 ? '4' : '5') + '>'); i++; continue; }
      // 表格：当前行含 |，下一行是 |---|---| 分隔行
      if(line.includes('|') && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1])){
        const head = gdSplitRow(line);
        const aligns = gdSplitRow(lines[i + 1]);
        i += 2;
        const body = [];
        while(i < lines.length && lines[i].includes('|') && lines[i].trim()){ body.push(gdSplitRow(lines[i])); i++; }
        let html = '<table><thead><tr>';
        head.forEach(c => { html += '<th>' + gdInline(c) + '</th>'; });
        html += '</tr></thead><tbody>';
        body.forEach(row => {
          html += '<tr>';
          for(let k = 0; k < head.length; k++) html += '<td>' + gdInline(row[k] || '') + '</td>';
          html += '</tr>';
        });
        html += '</tbody></table>';
        out.push(html); continue;
      }
      // 引用
      if(/^\s*>\s?/.test(line)){
        const q = [];
        while(i < lines.length && /^\s*>\s?/.test(lines[i])){ q.push(lines[i].replace(/^\s*>\s?/, '')); i++; }
        out.push('<blockquote>' + gdInline(q.join('<br>')) + '</blockquote>'); continue;
      }
      // 列表（有序 / 无序）
      const lm = line.match(/^\s*([-*+]|\d+[.)])\s+(.+)$/);
      if(lm){
        const ordered = /^\d/.test(lm[1]);
        const tag = ordered ? 'ol' : 'ul';
        let html = '<' + tag + '>';
        while(i < lines.length){
          const m = lines[i].match(/^\s*([-*+]|\d+[.)])\s+(.+)$/);
          if(!m || /^\d/.test(m[1]) !== ordered) break;
          let item = m[2];
          i++;
          // 缩进延续行并入上一项
          while(i < lines.length && lines[i].trim() && !/^\s*([-*+]|\d+[.)])\s+/.test(lines[i]) && !isBlockStart(lines[i]) && !lines[i].includes('|')){
            item += '<br>' + lines[i].trim(); i++;
          }
          html += '<li>' + gdInline(item) + '</li>';
        }
        html += '</' + tag + '>';
        out.push(html); continue;
      }
      // 普通段落
      const para = [];
      while(i < lines.length && lines[i].trim() && !isBlockStart(lines[i]) && !(lines[i].includes('|') && i + 1 < lines.length && /^\s*\|?\s*:?-{2,}/.test(lines[i + 1]))){
        para.push(lines[i].trim()); i++;
      }
      if(para.length) out.push('<p>' + gdInline(para.join('<br>')) + '</p>');
      else { out.push('<p>' + gdInline(line.trim()) + '</p>'); i++; }
    }
    return out.join('');
  }

  const WELCOME_HTML = `
    <div class="gd-welcome" id="guidWelcome">
      <div class="gd-wbadge">本地知识库 · 《使用指南》</div>
      <div class="gd-wtitle">有操作问题，直接问我就好</div>
      <div class="gd-wdesc">我会从《使用指南》里跨章节找答案，整理成能照着做的步骤，并标明出处。指南里没写到的内容我会直说，不瞎编；也可以直接点左侧章节看原文。</div>
      <div class="gd-welcome-label">常见问题</div>
      <div class="gd-welcome-sugs">
        <button class="gd-sug" type="button" data-ask="QQ 怎么连？">QQ 怎么连？</button>
        <button class="gd-sug" type="button" data-ask="语音开了没声音怎么办？">语音开了没声音怎么办？</button>
        <button class="gd-sug" type="button" data-ask="怎么换模型？">怎么换模型？</button>
        <button class="gd-sug" type="button" data-ask="初始化到一半关掉了怎么办？">初始化到一半关掉了怎么办？</button>
        <button class="gd-sug" type="button" data-ask="怎么重置数据？">怎么重置数据？</button>
      </div>
    </div>`;

  function scrollBottom(){ try{ chatEl.scrollTop = chatEl.scrollHeight; }catch(_){} }
  function hideWelcome(){ const w = document.getElementById('guidWelcome'); if(w) w.style.display = 'none'; }

  function flashGuideTarget(selector){
    if(!selector) return;
    selector = String(selector);
    if(!/^[#.\[]/.test(selector)) selector = '#' + selector;
    let el = null;
    try{ el = document.querySelector(selector); }catch(_){ el = null; }
    if(!el) return;
    try{ el.scrollIntoView({block: 'center', behavior: 'smooth'}); }
    catch(_){ try{ el.scrollIntoView(); }catch(__){} }
    el.classList.remove('guide-action-flash');
    void el.offsetWidth;
    el.classList.add('guide-action-flash');
    setTimeout(() => { try{ el.classList.remove('guide-action-flash'); }catch(_){} }, 2300);
  }
  function copyGuideText(text){
    const fallback = () => {
      try{
        if(navigator.clipboard && navigator.clipboard.writeText){
          return navigator.clipboard.writeText(text).then(() => true).catch(() => false);
        }
      }catch(_){}
      return Promise.resolve(false);
    };
    try{
      if(typeof Bridge.copy_text === 'function'){
        return Promise.resolve(Bridge.copy_text(text)).then(ok => (ok === true) ? true : fallback());
      }
    }catch(_){}
    return fallback();
  }
  function handleGuideAction(a, btn){
    if(!a) return;
    if(a.kind === 'copy_prompt'){
      const text = String(a.copy_text || '');
      if(!text){
        if(typeof toast === 'function') toast('提示词读取失败，请打开原文手动复制');
        return;
      }
      copyGuideText(text).then(ok => {
        if(ok){
          if(typeof toast === 'function') toast('已复制改程序提示词');
          if(btn){
            const lab = btn.querySelector('.gd-action-label');
            if(lab){
              const orig = lab.textContent;
              lab.textContent = '已复制 ✓ 去粘贴给外部 AI';
              setTimeout(() => { try{ lab.textContent = orig; }catch(_){} }, 2200);
            }
          }
        }else if(typeof toast === 'function'){
          toast('复制失败，请打开原文手动复制');
        }
      }).catch(() => { if(typeof toast === 'function') toast('复制失败，请打开原文手动复制'); });
      return;
    }
    if(a.kind === 'admin'){
      const openAdmin = () => {
        if(typeof Bridge.mem_open_viz !== 'function'){
          if(typeof toast === 'function') toast('请在电脑端打开开发者管理台');
          return;
        }
        Promise.resolve(Bridge.mem_open_viz()).then(r => {
          if(r && r.ok !== false){
            if(typeof toast === 'function') toast('已打开开发者管理台');
          }else if(typeof toast === 'function'){
            toast('请在电脑端打开开发者管理台');
          }
        }).catch(() => { if(typeof toast === 'function') toast('打开开发者管理台失败'); });
      };
      openAdmin();
      return;
    }
    if(a.kind === 'settings'){
      const page = a.page || '';
      const selector = a.focus || (page ? '#page-' + page : '');
      closeGuidePanel();
      if(typeof window.openSettings === 'function') window.openSettings();
      if(page && typeof showSetPage === 'function') showSetPage(page);
      if(typeof toast === 'function') toast('已打开对应设置');
      setTimeout(() => flashGuideTarget(selector), 80);
    }
  }

  function addMsg(role, html, opts){
    opts = opts || {};
    hideWelcome();
    const el = document.createElement('div');
    el.className = 'gd-msg ' + role + (opts.error ? ' error' : '');
    const ava = role === 'user' ? '你' : '?';
    el.innerHTML = `<div class="gd-ava">${ava}</div><div class="gd-msg-body">
      <div class="gd-bubble">${html}</div>
      ${opts.actions && opts.actions.length ? `<div class="gd-actions"></div>` : ''}
      ${opts.sources && opts.sources.length ? `<div class="gd-sources"></div>` : ''}
      ${opts.suggestions && opts.suggestions.length ? `<div class="gd-follow"><span class="gd-follow-label">接着问</span></div>` : ''}
      ${opts.retry ? `<button type="button" class="gd-retry">重试</button>` : ''}
      ${role === 'user' ? '' : '<div class="gd-meta">指南助手 · 基于《使用指南》</div>'}
    </div>`;
    if(opts.actions && opts.actions.length){
      const box = el.querySelector('.gd-actions');
      opts.actions.forEach(a => {
        if(!a) return;
        const b = document.createElement('button');
        b.type = 'button'; b.className = 'gd-action';
        const label = document.createElement('span');
        label.className = 'gd-action-label';
        label.textContent = a.label || '打开';
        b.appendChild(label);
        if(a.hint){
          const hint = document.createElement('span');
          hint.className = 'gd-action-hint';
          hint.textContent = a.hint;
          b.appendChild(hint);
        }
        b.addEventListener('click', () => handleGuideAction(a, b));
        box.appendChild(b);
      });
    }
    if(opts.sources && opts.sources.length){
      const box = el.querySelector('.gd-sources');
      opts.sources.forEach(s => {
        const b = document.createElement('button');
        b.type = 'button'; b.className = 'gd-src';
        b.textContent = '原文：' + (s.title || s.id || '章节');
        b.addEventListener('click', () => showSource(s.id));
        box.appendChild(b);
      });
    }
    if(opts.suggestions && opts.suggestions.length){
      const box = el.querySelector('.gd-follow');
      opts.suggestions.forEach(q => {
        const s = String(q || '').trim();
        if(!s) return;
        const b = document.createElement('button');
        b.type = 'button'; b.className = 'gd-sug gd-follow-btn';
        b.dataset.ask = s;
        b.textContent = s;
        b.title = s;
        box.appendChild(b);
      });
    }
    if(opts.retry){
      el.querySelector('.gd-retry').addEventListener('click', () => askGuide(opts.retry));
    }
    chatEl.appendChild(el);
    scrollBottom();
    return el;
  }
  function addTyping(){
    const el = document.createElement('div');
    el.className = 'gd-msg assistant'; el.id = 'guidTyping';
    el.innerHTML = '<div class="gd-ava">?</div><div class="gd-msg-body"><div class="gd-bubble"><span class="gd-typing"><i></i><i></i><i></i></span> 正在查阅指南并整理步骤…</div></div>';
    chatEl.appendChild(el); scrollBottom();
  }
  function removeTyping(){ const t = document.getElementById('guidTyping'); if(t) t.remove(); }

  function initExpanded(){
    expanded = new Set();
    sections.forEach(s => {
      if((s.level === 2 || s.level === 3) && (s.children || []).length) expanded.add(s.id);
    });
  }
  function sectionMatches(sec, q){
    if(!q) return true;
    const hay = [
      sec.title || '',
      sec.content || '',
      (sec.path || []).map(p => p.title || '').join(' '),
    ].join('\n').toLowerCase();
    return q.split(/\s+/).every(w => !w || hay.includes(w));
  }
  function computeVisible(q){
    if(!q) return null;
    const vis = new Set();
    sections.forEach(s => {
      if(!sectionMatches(s, q)) return;
      vis.add(s.id);
      let pid = s.parent || '';
      while(pid && sectionMap[pid]){
        vis.add(pid);
        pid = sectionMap[pid].parent || '';
      }
    });
    return vis;
  }
  function renderChapters(){
    chapterList.innerHTML = '';
    if(!sections.length){
      chapterList.innerHTML = '<div class="gd-loading">没有可显示的章节</div>';
      return;
    }
    const q = chapterQuery.trim().toLowerCase();
    const visible = computeVisible(q);
    let shown = 0;
    function renderNode(sec, depth){
      if(visible && !visible.has(sec.id)) return;
      const kids = (sec.children || []).map(id => sectionMap[id]).filter(Boolean);
      const hasChild = kids.length > 0;
      const isExpanded = q ? true : expanded.has(sec.id);
      const row = document.createElement('div');
      row.className = 'gd-ch-node';
      row.style.paddingLeft = (6 + depth * 12) + 'px';
      const caret = document.createElement('button');
      caret.type = 'button';
      caret.className = 'gd-ch-caret' + (hasChild ? '' : ' empty');
      caret.textContent = hasChild ? (isExpanded ? '▾' : '▸') : '·';
      caret.tabIndex = hasChild ? 0 : -1;
      if(hasChild){
        caret.title = isExpanded ? '收起' : '展开';
        caret.addEventListener('click', ev => {
          ev.stopPropagation();
          if(expanded.has(sec.id)) expanded.delete(sec.id); else expanded.add(sec.id);
          renderChapters();
        });
      }
      row.appendChild(caret);
      const b = document.createElement('button');
      b.type = 'button';
      b.dataset.sid = sec.id;
      b.className = 'gd-ch-item lv' + Math.min(5, Math.max(2, sec.level || 2)) + (currentSourceId === sec.id ? ' active' : '');
      b.textContent = sec.title || sec.id;
      b.title = sec.title || sec.id;
      b.addEventListener('click', () => {
        showSource(sec.id);
        if(side.classList.contains('side-open')) side.classList.remove('side-open');
      });
      row.appendChild(b);
      chapterList.appendChild(row);
      shown++;
      if(hasChild && isExpanded) kids.forEach(k => renderNode(k, depth + 1));
    }
    sections.filter(s => !s.parent).forEach(s => renderNode(s, 0));
    if(q && !shown) chapterList.innerHTML = '<div class="gd-loading">没有匹配的章节</div>';
  }
  function loadChapters(){
    if(typeof Bridge.guide_chapters !== 'function'){
      chapterList.innerHTML = '<div class="gd-loading">当前端不支持指南</div>';
      return;
    }
    Promise.resolve(Bridge.guide_chapters()).then(res => {
      if(!res || res.ok === false){
        chapterList.innerHTML = '<div class="gd-loading">' + gdEsc((res && res.error) || '指南读取失败') + '</div>';
        return;
      }
      sections = Array.isArray(res.sections) ? res.sections : [];
      sectionMap = {};
      sections.forEach(s => { sectionMap[s.id] = s; });
      initExpanded();
      loaded = true;
      renderChapters();
      metaEl.textContent = 'AI 指南助手 · 基于《使用指南》' + (res.version ? ' v' + res.version : '');
    }).catch(e => {
      chapterList.innerHTML = '<div class="gd-loading">指南读取失败：' + gdEsc((e && e.message) || e) + '</div>';
    });
  }

  function updateSourceNav(){
    const idx = sections.findIndex(s => s.id === currentSourceId);
    const prev = idx > 0 ? sections[idx - 1] : null;
    const next = idx >= 0 && idx + 1 < sections.length ? sections[idx + 1] : null;
    srcPrev.disabled = !prev;
    srcNext.disabled = !next;
    srcPrev.dataset.sid = prev ? prev.id : '';
    srcNext.dataset.sid = next ? next.id : '';
    srcPrev.title = prev ? prev.title : '';
    srcNext.title = next ? next.title : '';
  }
  function showSource(id){
    const sec = sectionMap[id];
    if(!sec){
      // 章节还没加载完时兜底拉一次
      if(!loaded && typeof Bridge.guide_chapters === 'function'){
        Promise.resolve(Bridge.guide_chapters()).then(res => {
          if(res && res.ok !== false){
            sections = res.sections || [];
            sectionMap = {}; sections.forEach(s => sectionMap[s.id] = s);
            initExpanded();
            loaded = true; renderChapters();
            if(sectionMap[id]) showSource(id);
          }
        }).catch(()=>{});
      }
      return;
    }
    currentSourceId = id;
    srcTitle.textContent = sec.title || ('章节 ' + id);
    const parents = (sec.path || []).slice(0, -1).map(p => p.title || '').filter(Boolean);
    srcPath.textContent = parents.join(' › ');
    srcPath.style.display = parents.length ? '' : 'none';
    const kids = (sec.children || []).map(cid => sectionMap[cid]).filter(Boolean);
    let html = '';
    if(kids.length){
      html += '<div class="gs-toc"><div class="gs-toc-title">本节目录</div><div class="gs-toc-list">' +
        kids.map(k => '<button type="button" class="gs-toc-item" data-sid="' + gdEsc(k.id) + '">' + gdEsc(k.title || k.id) + '</button>').join('') +
        '</div></div>';
    }
    html += gdMd(sec.content || '（本章节暂无额外文字）');
    srcBody.innerHTML = html;
    srcBody.querySelectorAll('.gs-toc-item').forEach(b => {
      b.addEventListener('click', () => showSource(b.dataset.sid));
    });
    src.classList.add('on'); src.setAttribute('aria-hidden', 'false');
    try{ srcBody.scrollTop = 0; }catch(_){}
    updateSourceNav();
    chapterList.querySelectorAll('.gd-ch-item').forEach(el => {
      el.classList.toggle('active', el.dataset.sid === id);
    });
  }
  function closeSource(){
    src.classList.remove('on'); src.setAttribute('aria-hidden', 'true');
    currentSourceId = '';
    chapterList.querySelectorAll('.gd-ch-item.active').forEach(el => el.classList.remove('active'));
  }

  function askGuide(question){
    const q = String(question == null ? '' : question).trim();
    if(!q || busy) return;
    if(typeof Bridge.guide_ask !== 'function'){
      addMsg('assistant', gdEsc('当前端暂不支持指南助手。'), {error: true});
      return;
    }
    busy = true;
    input.disabled = true; sendBtn.disabled = true;
    addMsg('user', gdEsc(q), {});
    const histToSend = history.slice(-8);
    addTyping();
    Promise.resolve(Bridge.guide_ask(q, histToSend)).then(res => {
      removeTyping();
      if(res && res.ok){
        addMsg('assistant', gdMd(res.answer || ''), {
          sources: res.sources || [],
          suggestions: Array.isArray(res.suggestions) ? res.suggestions : [],
          actions: Array.isArray(res.actions) ? res.actions : [],
        });
        history.push({role: 'user', content: q});
        history.push({role: 'assistant', content: String(res.answer || '')});
        if(history.length > 12) history = history.slice(-12);
      }else{
        const msg = (res && res.error) || '指南助手暂时无法回答，请稍后重试。';
        addMsg('assistant', gdEsc(msg), {
          error: true,
          retry: (res && res.no_match) ? null : q,
          actions: (res && Array.isArray(res.actions)) ? res.actions : [],
        });
      }
    }).catch(e => {
      removeTyping();
      addMsg('assistant', gdEsc('指南助手暂时无法回答：' + ((e && e.message) || e)), {error: true, retry: q});
    }).finally(() => {
      busy = false; input.disabled = false; sendBtn.disabled = false;
      try{ input.focus(); }catch(_){}
    });
  }
  function resetChat(){
    if(busy) return;
    history = [];
    chatEl.innerHTML = WELCOME_HTML;
    try{ input.focus(); }catch(_){}
  }
  function openGuidePanel(){
    const sp = document.getElementById('setpanel');
    if(sp) sp.classList.remove('on');
    panel.classList.add('on'); panel.setAttribute('aria-hidden', 'false');
    if(!chatEl.children.length) chatEl.innerHTML = WELCOME_HTML;
    if(!loaded) loadChapters();
    try{ input.focus(); }catch(_){}
  }
  function closeGuidePanel(){
    closeSource();
    side.classList.remove('side-open');
    panel.classList.remove('on'); panel.setAttribute('aria-hidden', 'true');
  }
  window.openGuidePanel = openGuidePanel;

  document.getElementById('guidback').addEventListener('click', () => {
    closeGuidePanel();
    if(typeof window.openSettings === 'function') window.openSettings();
  });
  document.getElementById('guidclose').addEventListener('click', closeGuidePanel);
  mask.addEventListener('click', closeGuidePanel);
  document.getElementById('guidchapters').addEventListener('click', () => side.classList.toggle('side-open'));
  document.getElementById('guidnew').addEventListener('click', resetChat);
  document.getElementById('guideSrcClose').addEventListener('click', closeSource);
  srcMask.addEventListener('click', closeSource);
  srcBackChat.addEventListener('click', () => {
    closeSource();
    scrollBottom();
    try{ input.focus(); }catch(_){}
  });
  srcPrev.addEventListener('click', () => { if(srcPrev.dataset.sid) showSource(srcPrev.dataset.sid); });
  srcNext.addEventListener('click', () => { if(srcNext.dataset.sid) showSource(srcNext.dataset.sid); });
  chapterSearch.addEventListener('input', () => {
    chapterQuery = chapterSearch.value || '';
    renderChapters();
  });
  sendBtn.addEventListener('click', () => { const v = input.value; input.value = ''; askGuide(v); });
  input.addEventListener('keydown', e => { if(e.key === 'Enter' && !e.isComposing){ e.preventDefault(); const v = input.value; input.value = ''; askGuide(v); } });
  chatEl.addEventListener('click', e => {
    const b = e.target.closest('[data-ask]');
    if(!b) return;
    e.preventDefault();
    const q = b.dataset.ask || b.textContent || '';
    if(q.trim()) askGuide(q);
  });
  document.addEventListener('keydown', e => {
    if(e.key !== 'Escape') return;
    if(src.classList.contains('on')){
      e.preventDefault(); e.stopPropagation(); closeSource(); return;
    }
    if(panel.classList.contains('on')){
      e.preventDefault(); e.stopPropagation(); closeGuidePanel();
    }
  }, true);
})();
