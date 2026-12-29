(function(){
/* QQ 链路插件（档 2 拆出 · 2026-10-03 · 04-warp-qq）
 * 拆自 app.js L1222-1307（openQq / closeQq / refreshQq / renderQq / bindQq）
 * + index.html L223-247 + style.css L587-628。函数体一行未改；
 * 仅两处结构适配：
 *   1) qqmask/qqpool 由顶层 const 改为 let，install() 注入 DOM 后赋值
 *   2) bindQq 由立即执行改为 install() 内调用（具名 + 幂等），ESC 监听存句柄
 * B 类（真关）：unmount() 先查 bridge —— 在跑则 throw（短路后窗口不再让位，
 *   两边同时聊会双开）；面板"先卸载成功再落盘"的铁律自动接住抛错。
 * ⛔ 不碰后端链路（QQ分身\、NapCat\、start_qq_chain.py）。 */
let qqmask = null, qqpool = null;
let qqPoll = null;
let qqBusy = false;      // 启动/停止过渡态：避免刚点完"启动"立刻要求变绿（§4.5-2）
let escHandler = null;   /* window 级 ESC 监听（unmount 要能解绑） */
let bound = false;       /* bindQq 幂等标记 */
let qrPoll = null, qrTs = 0, qrSince = 0, qrDeadline = 0, qrAutoTried = false;   /* 二维码：3s 轮询状态 */
let qqLane = 'napcat';   /* 当前子页（2026-10-17 双入口 S6）：'napcat' 大号 / 'bot' 小号。
                            这是**用户正在看哪一页**，不一定等于 state.active —— 后者是 qq_status 返回的真值，
                            renderQQ 里按 state 校正 tab 高亮，不做强制跳页（否则轮询 5s 一次会把用户手动
                            翻到另一页的动作弹回去）。 */

function injectCss(){
  if(document.getElementById('qqCss')) return;            // 幂等
  const l = document.createElement('link');
  l.id = 'qqCss'; l.rel = 'stylesheet'; l.href = 'plugins/qq/qq.css';
  document.head.appendChild(l);
}
async function injectDom(){
  if(document.getElementById('qqpool')) return;          // 幂等
  const r = await fetch('plugins/qq/qq.html');
  const box = document.createElement('div');
  box.id = 'qqMount';
  box.innerHTML = await r.text();
  document.body.appendChild(box);
  qqmask = document.getElementById('qqmask');
  qqpool = document.getElementById('qqpool');
}

/* ---------- QQ 链路面板（2026-09-25）：状态轮询仅弹层打开时进行（5s） ---------- */
function openQq(){
  qqpool.classList.add('on'); qqmask.classList.add('on');
  qrAutoTried = false; refreshQq();   /* 每次开面板重置「自动出码」闸，让 refreshQq 有机会补挂轮询 */
  if(qqPoll){ clearInterval(qqPoll); qqPoll = null; }
  qqPoll = setInterval(refreshQq, 5000);
}
/* ---------- 双入口子页切换（2026-10-17 S6）---------- */
function setQqLane(lane){
  qqLane = (lane === 'bot') ? 'bot' : 'napcat';
  const pages = {napcat: document.getElementById('qqpage-napcat'), bot: document.getElementById('qqpage-bot')};
  Object.keys(pages).forEach(k => { if(pages[k]) pages[k].style.display = (k === qqLane ? '' : 'none'); });
  ['napcat','bot'].forEach(k => {
    const b = document.getElementById('qlanebtn-' + k);
    if(b) b.classList.toggle('on', k === qqLane);
  });
  /* 大号子页才谈二维码；切到小号时把码收起来（不然停在半屏白块） */
  if(qqLane === 'bot'){ const w = document.getElementById('qqqr'); if(w) w.style.display = 'none'; }
  const sb = document.getElementById('qqstart');
  if(sb) sb.textContent = (qqLane === 'bot' ? '启动小号（官方 QQBot）' : '启动大号（NapCat）');
}
function closeQq(){
  qqpool.classList.remove('on'); qqmask.classList.remove('on');
  if(qqPoll){ clearInterval(qqPoll); qqPoll = null; }
  stopQrPoll(); qrAutoTried = false;
}
/* ---------- 二维码：启动后出现 / 换码重画 / 登录成功收起 ---------- */
function stopQrPoll(){ if(qrPoll){ clearInterval(qrPoll); qrPoll = null; } }
function drawQrUrl(url){
  const box = document.getElementById('qqqrbox');
  if(!box) return;
  box.innerHTML = '';
  try{ new QRCode(box, { text: url, width: 180, height: 180, correctLevel: QRCode.CorrectLevel.M }); }
  catch(e){ box.innerHTML = '<span class="qq-qr-empty">二维码生成失败</span>'; }
}
function refreshQr(){
  const wrap = document.getElementById('qqqr');
  if(!wrap || !Bridge.qq_qr) return;
  if(qqLane === 'bot'){ stopQrPoll(); return; }                              /* 小号线没有二维码 */
  if(qrDeadline && Date.now() > qrDeadline){ stopQrPoll(); return; }        /* 6 分钟没扫上就不刷了 */
  Bridge.qq_qr().then(r => {
    if(!r || r.ok !== true || !r.url || !r.ts || r.ts < qrSince) return;    /* 拿不到 / 是旧码 ⇒ 不显示 */
    if(r.ts !== qrTs){                                                      /* 新码（NapCat 会定期换） */
      qrTs = r.ts;
      drawQrUrl(r.url);
      const h = document.getElementById('qqqrhint');
      if(h) h.textContent = '用手机 QQ 扫这个码登录（' + new Date(r.ts * 1000).toLocaleTimeString() + ' 生成）';
    }
    wrap.style.display = '';
    const qb = document.getElementById('qqqrbox'); if(qb) qb.style.display = '';   /* 空闲提示可能藏过盒子，出码前必须还原 */
    Bridge.qq_status().then(s => {                                          /* 只有 NapCat 真登录上（3002 在听）才收码 */
      if(s && s.nap_logged){ stopQrPoll(); wrap.style.display = 'none'; }
    }).catch(_bridgeFail);
  }).catch(_bridgeFail);
}
function startQrPoll(acceptCurrent){   /* 点「启动」⇒ 只认启动后新码；面板自动出码 ⇒ 接受当前有效码 */
  const wrap = document.getElementById('qqqr');
  qrTs = 0;
  qrSince = Date.now() / 1000 - (acceptCurrent ? 600 : 5);   /* 自动出码：认 10 分钟内的当前码（NapCat 等扫码时会定期换码）；点启动：只认此后 5s 内新码 */
  qrDeadline = Date.now() + 6 * 60 * 1000;
  if(wrap) wrap.style.display = 'none';
  stopQrPoll();
  refreshQr();
  qrPoll = setInterval(refreshQr, 3000);
}
function refreshQq(){
  if(!Bridge.qq_status) return;
  Bridge.qq_status().then(s => {
    const st = document.getElementById('qqstatus');
    if(!s || s.unsupported){ if(st) st.innerHTML = '<span class="pp-stale">QQ 链路管理仅桌面端可用</span>'; return; }
    if(s.error){ if(st) st.innerHTML = '<span class="pp-stale">查询失败：' + escMem(s.error) + '</span>'; return; }
    renderQq(s);
    /* NapCat 在跑但没登录 ⇒ 主动出码。⚠️ 只在大号子页做：小号线不会有 NapCat，出码闸也不能被浪费
       （否则从大号切过来时 qrAutoTried 已被置 true，回到大号就再也不自动出码了） */
    if(qqLane !== 'bot' && s.nap && !s.nap_logged && !qrPoll && !qrAutoTried){
      qrAutoTried = true; startQrPoll(true);
    }
  }).catch(_bridgeFail);
}
function renderQq(s){
  const set = (id, txt, on) => {
    const el = document.getElementById(id);
    if(!el) return;
    el.classList.toggle('is-on', !!on);
    el.innerHTML = (on ? '<span class="qq-dot on"></span>' : '<span class="qq-dot"></span>') + escMem(txt);
  };
  /* ---- 顶部状态行：真在跑哪条线 ---- */
  const active = (s.lane === 'napcat' || s.lane === 'bot') ? s.lane : null;
  const running = !!(s.bridge || s.nap || s.qq);
  const laneLabel = {napcat: '大号 · NapCat', bot: '小号 · 官方 QQBot'};
  const st = document.getElementById('qqstatus');
  if(st){
    const label = s.lane_label || (active ? laneLabel[active] : '') || (running ? '线路未知' : 'QQ 链路');
    st.innerHTML = '<span class="qq-state-dot' + (running ? ' on' : '') + '"></span>' +
      '<span class="qq-state-text">' + (running ? '运行中 · ' : '未运行 · ') + escMem(label) + '</span>' +
      (running ? '<span class="qq-state-side">端口 3002</span>' : '');
  }

  /* ---- 双入口公共头：state 真值 → tab 高亮 + 说明文案 ---- */
  ['napcat','bot'].forEach(k => {
    const b = document.getElementById('qlanebtn-' + k);
    if(!b) return;
    b.classList.toggle('on', k === qqLane);          /* 高亮跟「用户在看哪页」，不跟 state（见 qqLane 注释） */
    b.classList.toggle('live', k === active);        /* 圆点＝这条线真在跑 */
  });
  const ln = document.getElementById('qlanenote');
  if(ln){
    if(!active && s.bridge) ln.textContent = '桥在跑，但没读到有效的线路标记；请刷新或重新启停一次。';
    else ln.textContent = '';
  }

  /* ---- 消息聚合等待（两条线共用）：下拉选择，s.agg_window 来自 qq_status ---- */
  const aggCur = Number(s.agg_window);
  const aggSel = document.getElementById('qqaggselect');
  if(aggSel){
    if(aggCur > 0){
      if(!Array.from(aggSel.options).some(o => Number(o.value) === aggCur)){
        const opt = document.createElement('option');
        opt.value = String(aggCur); opt.textContent = aggCur + ' 秒';
        aggSel.appendChild(opt);
      }
      aggSel.value = String(aggCur);
    }
    aggSel.disabled = false;
  }

  /* ---- 子页 1：大号 NapCat ---- */
  const t = document.getElementById('qqtarget');
  if(t) t.innerHTML = (s.target === 'QQ 链' ? '<b class="qq-live">QQ 链 ✓</b>' : '<b>本机窗口</b>');
  set('qqproc', s.qq ? '运行中' : '未运行', !!s.qq);
  set('qqnap', s.nap ? '运行中' : '未运行', !!s.nap);
  /* bridge 进程在跑 ≠ 已登录（它起手就写锁、连不上 3002 只无限重连）⇒ 只有 3002 在听才算「已连接」 */
  set('qqbridge', s.nap_logged ? '已连接'
      : (s.bridge ? '进程在跑（未登录）' : '未连接'),
      !!(s.bridge && s.nap_logged));
  set('qqwatchdog', s.watchdog ? '运行中' : '未运行', !!s.watchdog);
  const m = document.getElementById('qqmode');
  if(m) m.textContent = '当前模式：' + (s.mode || 'online');
  const _qqBlocked = (s.qq_blocked != null) ? !!s.qq_blocked : !!s.in_sim;
  const _blockReason = s.block_reason || (s.world_mode === 'one'
    ? '线下见面时不能开 QQ：QQ 消息会按「线上聊天」处理，角色会以为你们不在一处，和面对面的场景对不上。请先在界面切回「线上」再启动 QQ。'
    : '在穿越线/那边时不能开 QQ：QQ 消息会按线上状态处理，角色会以为你不在身边，和当前场景对不上。请先在界面回到「这边」再启动 QQ。');
  const w = document.getElementById('qqwarn');
  if(w){ w.style.display = _qqBlocked ? '' : 'none'; if(_qqBlocked) w.textContent = _blockReason; }

  /* ---- 子页 2：小号 官方 API ----
     ⚠️ 语义差异（后端 qq_status 注释同款）：大号 3002 = OneBot WS，登录后才听；
        小号 3002 = 官方桥自己起的空 listener ⇒ **在听 ≠ 已连上官方**，别拿 nap_logged 说「已连接」。 */
  const bt = document.getElementById('qqbtarget');
  if(bt) bt.innerHTML = (s.target === 'QQ 链' ? '<b class="qq-live">QQ 链 ✓</b>' : '<b>本机窗口</b>');
  set('qqbbridge', s.bridge ? '进程在跑' : '未运行', !!s.bridge);
  set('qqbconn', active === 'bot'
      ? (s.bridge ? '桥在跑（未确认连接）' : '未连接')
      : '未启用（当前不是小号线）',
      active === 'bot' && !!s.bridge);
  set('qqbwatchdog', s.watchdog ? '运行中' : '未运行', !!s.watchdog);
  set('qqbport', s.nap_logged ? '在听' : '未监听', !!s.nap_logged);
  const bm = document.getElementById('qqbmode');
  if(bm) bm.textContent = '当前模式：' + (s.mode || 'online');
  const bw = document.getElementById('qqbwarn');
  if(bw){ bw.style.display = _qqBlocked ? '' : 'none'; if(_qqBlocked) bw.textContent = _blockReason; }

  /* 没码时说明为什么（消除「没码=坏了」的歧义）；出码轮询进行中提示归 refreshQr 管，不抢 */
  const qr = document.getElementById('qqqr');
  if(qr && !qrPoll && qqLane !== 'bot'){
    const qb = document.getElementById('qqqrbox'), qh = document.getElementById('qqqrhint');
    if(qh){
      if(s.nap && s.nap_logged){ if(qb) qb.style.display = 'none'; qh.textContent = '✓ QQ 已登录，无需扫码'; qr.style.display = ''; }
      else if(!s.nap){ if(qb) qb.style.display = 'none'; qh.textContent = 'NapCat 未运行，暂无二维码'; qr.style.display = ''; }
      else if(qb) qb.style.display = '';
    }
  }

  /* ---- 底部唯一主操作：运行时显示停止，未运行时显示启动 ---- */
  const startBtn = document.getElementById('qqstart');
  const stopBtn = document.getElementById('qqstop');
  if(startBtn){
    startBtn.style.display = running ? 'none' : '';
    if(_qqBlocked){ startBtn.disabled = true; startBtn.title = _blockReason; }
    else { startBtn.disabled = qqBusy; startBtn.title = ''; }
  }
  if(stopBtn){
    stopBtn.style.display = running ? '' : 'none';
    stopBtn.disabled = qqBusy;
  }
}
function bindQq(){
  if(bound) return;                    // 幂等：不重复绑
  bound = true;
  document.getElementById('qqclose').addEventListener('click', closeQq);
  qqmask.addEventListener('click', closeQq);
  escHandler = e => {
    if(e.key === 'Escape' && qqpool.classList.contains('on')){
      e.preventDefault(); e.stopPropagation(); closeQq();
    }
  };
  window.addEventListener('keydown', escHandler, true);
  document.getElementById('qqrefresh').addEventListener('click', refreshQq);
  /* 双入口 tab 切换（2026-10-17 S6）：只切页面，⚠️ 不触发任何启停、也不改 state
     （state 由 start_*_chain.py 写；前端"翻页"如果顺手改 state，就会和启停器抢同一个状态机） */
  ['napcat','bot'].forEach(k => {
    const b = document.getElementById('qlanebtn-' + k);
    if(b) b.addEventListener('click', () => setQqLane(k));
  });
  /* 消息聚合等待：下拉选择 → qq_set_agg 写 brain_config.json，桥热读即生效 */
  const aggSel = document.getElementById('qqaggselect');
  if(aggSel) aggSel.addEventListener('change', () => {
    if(!Bridge.qq_set_agg) return;
    const sec = Number(aggSel.value);
    aggSel.disabled = true;
    Bridge.qq_set_agg(sec).then(r => {
      aggSel.disabled = false;
      if(r && r.ok) refreshQq();
      else alert((r && r.error) || '保存失败');
    }).catch(e => { aggSel.disabled = false; _bridgeFail(e); });
  });

  document.getElementById('qqstart').addEventListener('click', () => {
    const bot = (qqLane === 'bot');
    const tip = bot
      ? '启动小号（QQBot 官方）会自动停掉大号（NapCat + QQ 客户端）。\n启动约需 10 秒，无需扫码。\n确定启动？'
      : '启动大号（NapCat）约需 35 秒，完成后若 QQ 未登录需扫码登录。\n（会先停掉小号）\n确定启动？';
    if(!confirm(tip)) return;
    qqBusy = true;
    document.getElementById('qqstart').disabled = true;
    const st = document.getElementById('qqstatus');
    if(st) st.innerHTML = '<span class="pp-live"></span>启动中…（' + (bot ? '小号 约 10 秒' : '大号 约 35 秒') + '）';
    Bridge.qq_start(qqLane).then(r => {
      qqBusy = false;
      if(r && r.ok){ setTimeout(refreshQq, 1200); setTimeout(refreshQq, 5000); if(!bot) startQrPoll(); }
      else { refreshQq(); alert((r && r.error) || '启动失败'); }
    }).catch(e => { qqBusy = false; refreshQq(); _bridgeFail(e); });
  });
  document.getElementById('qqstop').addEventListener('click', () => {
    if(!confirm('确定停止 QQ 链路？（两条线一起停）')) return;
    qqBusy = true;
    const stopBtn = document.getElementById('qqstop');
    if(stopBtn) stopBtn.disabled = true;
    const st = document.getElementById('qqstatus');
    if(st) st.innerHTML = '<span class="pp-live"></span>停止中…';
    Bridge.qq_stop().then(r => {
      qqBusy = false;
      if(r && r.ok){ setTimeout(refreshQq, 1000); setTimeout(refreshQq, 3500); }
      else { refreshQq(); alert((r && r.error) || '停止失败'); }
    }).catch(e => { qqBusy = false; refreshQq(); _bridgeFail(e); });
  });
  const qa = document.getElementById('qqadmin');
  if(qa) qa.addEventListener('click', () => {
    if(Bridge.open_qq_admin) Bridge.open_qq_admin();
  });
}

registerPlugin({
  id: 'qq', label: 'QQ 链路', title: 'QQ 链路', btnId: 'hcqq',
  svg: '<svg viewBox="0 0 24 24"><path d="M7 2h10a2 2 0 0 1 2 2v16a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2zm0 2v16h10V4H7zm4 12.5h2v1.5h-2z"/></svg>',
  async install(){
    if(document.getElementById('qqpool')) return;        // 幂等：已在就返回
    injectCss();
    await injectDom();                                  // 注入失败 ⇒ 抛错 ⇒ 装载器降级，不渲染入口
    renderHeroBtn('qq', this);
    setQqLane('napcat');                                /* 默认落在大号子页（历史默认，2026-10-17 S6） */
    const hcb = document.getElementById('hcqq');        // 人物卡按钮点击：主程序不分发，由插件自绑
    if(hcb) hcb.addEventListener('click', () => { closeHero(); openQq(); });
    bindQq();
  },
  async unmount(){
    /* ⛔ B 类真关：bridge 在跑必须拦住（短路后窗口不再"让位"给 QQ 链，两边同时聊 = 双开） */
    const s = await Bridge.qq_status();
    if(s && s.bridge) throw new Error('QQ 链路正在运行，请先停止');
    if(escHandler){ window.removeEventListener('keydown', escHandler, true); escHandler = null; }
    if(qqPoll){ clearInterval(qqPoll); qqPoll = null; }
    stopQrPoll();
    const m = document.getElementById('qqMount'); if(m) m.remove();
    const c = document.getElementById('qqCss');   if(c) c.remove();
    removeHeroBtn('qq');
    bound = false;
    qqmask = qqpool = null;
  },
});
})();
