(function(){
/* 记忆管理工具插件（档 2 拆出 · 2026-10-03）
 * 拆自 app.js（openMem / closeMem / renderMemRecall / doMemRecall / refreshMemSum /
 *   renderMemCand / loadMemCand / renderMemBrowse / loadMemBrowse / openMemCard /
 *   closeMemCard / bindMem）+ index.html L139-167 + style.css 4 段。
 * 函数体一行未改；仅两处结构适配：
 *   1) memmask/mempool/... 由顶层 const 改为 let，install() 注入 DOM 后赋值
 *   2) bindMem 由立即执行改为 install() 内调用（具名 + 幂等），ESC 监听存句柄
 * 由装载器按 entry 动态注入；关闭时 unmount() 真移除 DOM / ESC / 动态 .memcard。
 * 类别 A（藏入口）：⛔ 不碰 memory.enabled、⛔ 不碰 18977 服务。 */
let escHandler = null;      /* window 级 ESC 监听（unmount 要能解绑） */
let bound = false;          /* bindMem 幂等标记 */
let memmask = null, mempool = null, mpsum = null, mpres = null, mpinp = null;
let mpbrowse = null, mpboard = null, memCard = null;
let memLoading = false, browseLoaded = false, boardLoaded = false, memBusy = false;
let memEntries = [];
let mpOpenTimer = null;      /* A：mpopen 中间态延时句柄（unmount 要能取消） */
let mpOpenLabel = null;      /* A：mpopen 原始文案（恢复用，不硬编码） */
const WHO_LABEL = {he: '他', she: '她', both: '我们'};

/* escMem 不在本文件里 —— 它是全窗口共享的，仍在 app.js；这里直接用 */

function injectCss(){
  if(document.getElementById('memoryCss')) return;            // 幂等
  const l = document.createElement('link');
  l.id = 'memoryCss'; l.rel = 'stylesheet'; l.href = 'plugins/memory/memory.css';
  document.head.appendChild(l);
}
async function injectDom(){
  if(document.getElementById('mempool')) return;            // 幂等
  const r = await fetch('plugins/memory/memory.html');
  const box = document.createElement('div');
  box.id = 'memoryMount';
  box.innerHTML = await r.text();
  document.body.appendChild(box);
  memmask  = document.getElementById('memmask');
  mempool  = document.getElementById('mempool');
  mpsum    = document.getElementById('mpsum');
  mpres    = document.getElementById('mpres');
  mpinp    = document.getElementById('mpinp');
  mpbrowse = document.getElementById('mpbrowse');
  mpboard  = document.getElementById('mpboard');
}

/* ---------- 记忆面板（记忆面板嵌入方案 阶段1：只读） ---------- */
function openMem(){
  mempool.classList.add('on'); memmask.classList.add('on');
  mpsum.textContent = '加载中…';
  mpres.innerHTML = '';
  mpinp.value = '';
  Bridge.mem_get_overview().then(o => {
    if(!o){ mpsum.textContent = '记忆面板仅桌面端可用'; return; }
    if(o.error){ mpsum.textContent = '记忆服务未就绪'; return; }
    let h = '<span class="mp-k">主库</span><b>' + o.entries + '</b> 条';
    if(o.recent && o.recent.length) h += ' · <span class="mp-k">最近</span>' + o.recent.map(escMem).join('、');
    mpsum.innerHTML = h;
  }).catch(e => console.warn('[memory] 概览加载失败：', e));
  setTimeout(() => mpinp.focus(), 60);
}
function closeMem(){
  mempool.classList.remove('on'); memmask.classList.remove('on');
}
function renderMemRecall(r){
  if(!r || r.error){ mpres.innerHTML = '<div class="mp-empty">' + escMem((r && r.error) || '召回失败') + '</div>'; return; }
  const all = r.all_scored || [];
  if(!all.length){
    mpres.innerHTML = '<div class="mp-empty">没有命中任何记忆（输入里可能没有记忆关键词）</div>';
    return;
  }
  let h = '';
  if(r.prefix_text) h += '<div class="mp-prefix">实际注入：<code>' + escMem(r.prefix_text) + '</code></div>';
  const strong = r.strong || [], warmed = r.warmed || [], nbs = r.neighbors || [];
  h += '<div class="mp-sec">强命中 <span class="mp-cnt">' + strong.length + '</span></div>';
  if(strong.length){
    h += '<div class="mp-list">' + strong.map(m => '<div class="mp-item hi"><span class="mp-t">' + escMem(m.title) + '</span><span class="mp-s">' + m.score + '</span></div>').join('') + '</div>';
  } else {
    h += '<div class="mp-note">得分未达门槛（' + r.threshold + '），本轮不注入</div>';
  }
  if(warmed.length){
    h += '<div class="mp-sec">温候选 <span class="mp-cnt">' + warmed.length + '</span></div>';
    h += '<div class="mp-list">' + warmed.map(m => '<div class="mp-item"><span class="mp-t">' + escMem(m.title) + '</span><span class="mp-s">' + m.score + '</span></div>').join('') + '</div>';
  }
  if(nbs.length){
    h += '<div class="mp-sec">词缘邻居 <span class="mp-cnt">' + nbs.length + '</span></div>';
    h += '<div class="mp-list">' + nbs.map(m => '<div class="mp-item"><span class="mp-t">' + escMem(m.title) + '</span><span class="mp-s">' + m.score + '</span></div>').join('') + '</div>';
  }
  h += '<div class="mp-sec">全部打分 <span class="mp-cnt">' + all.length + '</span></div>';
  h += '<div class="mp-list tall">' + all.map(m =>
    '<div class="mp-item"><span class="mp-t">' + escMem(m.title) +
    ((m.matched && m.matched.length) ? ' <span class="mp-m">' + m.matched.map(escMem).join(' ') + '</span>' : '') +
    '</span><span class="mp-s">' + m.score + '</span></div>').join('') + '</div>';
  mpres.innerHTML = h;
}
function doMemRecall(){
  const t = (mpinp.value || '').trim();
  if(!t || memLoading) return;
  memLoading = true;
  mpres.innerHTML = '<div class="mp-empty">召回中…</div>';
  Bridge.mem_recall(t).then(r => { memLoading = false; renderMemRecall(r || {}); })
    .catch(() => { memLoading = false; mpres.innerHTML = '<div class="mp-empty">召回失败（记忆服务无响应）</div>'; });
}

/* 条目浏览（阶段2：改条目走 viz，写前备份+回读由 Python 桥保证） */
function refreshMemSum(){
  Bridge.mem_get_overview().then(o => {
    if(!o || o.error) return;
    let h = '<span class="mp-k">主库</span><b>' + o.entries + '</b> 条';
    if(o.recent && o.recent.length) h += ' · <span class="mp-k">最近</span>' + o.recent.map(escMem).join('、');
    mpsum.innerHTML = h;
  }).catch(e => console.warn('[memory] 概览刷新失败：', e));
}
function renderMemBrowse(r){
  if(!r || r.error){ mpbrowse.innerHTML = '<div class="mp-empty">' + escMem((r && r.error) || '加载失败') + '</div>'; return; }
  const es = r.entries || [];
  if(!es.length){ mpbrowse.innerHTML = '<div class="mp-empty">主库为空</div>'; return; }
  memEntries = es;
  mpbrowse.innerHTML = '<div class="mp-note">主库 ' + es.length + ' 条记忆（点击条目查看详情）</div>' +
    '<div class="mp-list tall">' + es.map(m => {
      const meta = [WHO_LABEL[m.who] || m.who, (Array.isArray(m.mood) ? m.mood.join('、') : m.mood)].filter(Boolean).join(' · ');
      return '<div class="mp-item mp-brow" data-mid="' + escMem(m.id || '') + '">' +
        '<span class="mp-t">' + escMem(m.title || m.id || '') + '</span>' +
        (meta ? '<span class="mp-cand-meta">' + escMem(meta) + '</span>' : '') +
        '<span class="mp-more">›</span></div>';
    }).join('') + '</div>';
  mpbrowse.querySelectorAll('.mp-brow').forEach(el => {
    el.addEventListener('click', e => { e.stopPropagation(); openMemCard(el.dataset.mid); });
  });
}
function loadMemBrowse(){
  mpbrowse.innerHTML = '<div class="mp-empty">加载中…</div>';
  Bridge.mem_entries().then(r => { browseLoaded = true; renderMemBrowse(r || {}); }).catch(e => console.warn('[memory] 主库加载失败：', e));
}

/* 待固化 · 拍板（第五页 · 2026-10-15）：本地文件只读（不依赖 viz），提交由 brain 执行 */
function loadMemBoard(){
  mpboard.innerHTML = '<div class="mp-empty">加载中…</div>';
  Bridge.mem_board().then(r => { boardLoaded = true; renderMemBoard(r || {}); })
    .catch(e => console.warn('[memory] 拍板加载失败：', e));
}
function renderMemBoard(r){
  if(!r || r.error){ mpboard.innerHTML = '<div class="mp-empty">' + escMem((r && r.error) || '加载失败') + '</div>'; return; }
  const habits = r.habits || [], impressions = r.impressions || [];
  let h = '<div class="mp-board-cols">';
  /* 左栏：习惯候选（全部可勾入选/丢弃；未达门槛标灰徽标提示，不再禁用） */
  h += '<div class="mp-board-col"><div class="mp-sec">习惯候选 <span class="mp-cnt">' + habits.length + '</span></div>';
  if(!habits.length){
    h += '<div class="mp-empty">候选区为空</div>';
  } else {
    h += '<div class="mp-list">' + habits.map(it => {
      const fixed = !!it.fixed;
      const txt = String(it.text || '');
      return '<div class="mp-item mp-board-item' + (fixed ? '' : ' mp-board-dim') + '">' +
        '<input type="checkbox" class="mp-board-check" data-kind="promote_habit" data-key="' + escMem(txt.slice(0, 20)) + '">' +
        '<span class="mp-t" title="' + escMem(txt) + '">' + escMem(txt) + '</span>' +
        (fixed ? '<span class="mp-tag ok">[待固化]</span>' : '<span class="mp-tag mp-dim">未达门槛</span>') +
        '<span class="mp-board-drop" data-kind="drop_candidate" data-key="' + escMem(txt.slice(0, 20)) + '" title="丢弃（从候选区移除，不进地基）">✕</span>' +
        '</div>';
    }).join('') + '</div>';
  }
  h += '</div>';
  /* 右栏：印象候选（全部可勾入选/丢弃） */
  h += '<div class="mp-board-col"><div class="mp-sec">印象候选 <span class="mp-cnt">' + impressions.length + '</span></div>';
  if(!impressions.length){
    h += '<div class="mp-empty">待固化区为空</div>';
  } else {
    h += '<div class="mp-list">' + impressions.map(it => {
      const txt = String(it.text || '');
      return '<div class="mp-item mp-board-item">' +
        '<input type="checkbox" class="mp-board-check" data-kind="promote_impression" data-key="' + escMem(txt.slice(0, 20)) + '">' +
        '<span class="mp-t" title="' + escMem(txt) + '">' + escMem(txt) + '</span>' +
        '<span class="mp-tag ok">[待固化]</span>' +
        '<span class="mp-board-drop" data-kind="drop_impression" data-key="' + escMem(txt.slice(0, 20)) + '" title="丢弃（从待固化区移除，不进固定区）">✕</span>' +
        '</div>';
    }).join('') + '</div>';
  }
  h += '</div>';
  h += '</div>';
  /* 底部：提示 + 按钮（入选勾中项 / 丢弃勾中项） */
  h += '<div class="mp-board-foot">';
  h += '<div class="mp-note">已落盘 · 她下次重拼后生效（沉淀节拍 ≈6h 或重启）· 每行 ✕ = 单条丢弃</div>';
  h += '<div class="mp-board-btns">';
  h += '<button class="mp-btn ok" id="mpboardapply" disabled>搬进地基（勾中的 0 条）</button>';
  h += '<button class="mp-btn danger" id="mpboarddrop" disabled>丢弃勾中项（0 条）</button>';
  h += '</div>';
  h += '</div>';
  mpboard.innerHTML = h;

  const applyBtn = document.getElementById('mpboardapply');
  const dropBtn = document.getElementById('mpboarddrop');
  const updateBtn = () => {
    const n = mpboard.querySelectorAll('.mp-board-check:checked').length;
    applyBtn.textContent = '搬进地基（勾中的 ' + n + ' 条）';
    applyBtn.disabled = n === 0 || memBusy;
    dropBtn.textContent = '丢弃勾中项（' + n + ' 条）';
    dropBtn.disabled = n === 0 || memBusy;
  };
  mpboard.querySelectorAll('.mp-board-check').forEach(cb => cb.addEventListener('change', updateBtn));
  /* 点文本 = 展开/收起全文（灰显条目同样可看；label 已拆，不会误触勾选） */
  mpboard.querySelectorAll('.mp-board-item .mp-t').forEach(el => {
    el.addEventListener('click', () => el.classList.toggle('exp'));
  });
  updateBtn();

  /* 提交 ops 并轮询 brain 消费回执（apply/drop 共用） */
  const submitBoardOps = (ops, btn, doingText) => {
    if(!ops.length || memBusy) return;
    const beforeTs = (r.last && r.last.ts) || null;
    memBusy = true;
    applyBtn.disabled = true; dropBtn.disabled = true;
    btn.textContent = doingText;
    Bridge.mem_board_apply(ops).then(res => {
      if(!res || !res.ok){
        memBusy = false;
        alert((res && res.error) || '提交失败');
        updateBtn();
        return;
      }
      /* 轮询 last.ts 变化 ⇒ brain 已处理（≤15s 超时） */
      const pollStart = Date.now();
      const poll = () => {
        Bridge.mem_board().then(r2 => {
          const lastTs = (r2 && r2.last && r2.last.ts) || null;
          const elapsed = Date.now() - pollStart;
          if(lastTs && lastTs !== beforeTs){
            memBusy = false;
            boardLoaded = false;   /* 下次切页重拉；本次立即用 r2 重渲染 */
            renderMemBoard(r2);
          } else if(elapsed > 15000){
            memBusy = false;
            btn.textContent = '超时 · 请手动刷新';
          } else {
            setTimeout(poll, 800);
          }
        }).catch(() => {
          memBusy = false;
          btn.textContent = '轮询失败 · 请手动刷新';
        });
      };
      setTimeout(poll, 800);
    }).catch(e => {
      memBusy = false;
      console.warn('[memory] 拍板提交失败：', e);
      alert('提交失败');
      updateBtn();
    });
  };

  applyBtn.addEventListener('click', () => {
    const ops = [];
    mpboard.querySelectorAll('.mp-board-check:checked').forEach(cb => {
      ops.push({op: cb.dataset.kind, key: cb.dataset.key});
    });
    submitBoardOps(ops, applyBtn, '已提交 · 等 brain 处理…');
  });
  dropBtn.addEventListener('click', () => {
    const ops = [];
    mpboard.querySelectorAll('.mp-board-check:checked').forEach(cb => {
      /* promote_habit→drop_candidate、promote_impression→drop_impression */
      ops.push({op: cb.dataset.kind === 'promote_impression' ? 'drop_impression' : 'drop_candidate',
                key: cb.dataset.key});
    });
    if(ops.length && !confirm('确认丢弃勾中的 ' + ops.length + ' 条？\n仅从候选区/待固化区移除，不进地基（brain 写前自动备份）。')) return;
    submitBoardOps(ops, dropBtn, '已提交 · 等 brain 丢弃…');
  });
  /* 行尾 ✕ = 单条丢弃（与勾选无关） */
  mpboard.querySelectorAll('.mp-board-drop').forEach(el => {
    el.addEventListener('click', ev => {
      ev.stopPropagation();
      if(memBusy) return;
      const tEl = el.parentElement && el.parentElement.querySelector('.mp-t');
      const txt = tEl ? tEl.textContent : '';
      if(!confirm('确认丢弃这条？\n「' + txt.slice(0, 40) + (txt.length > 40 ? '…' : '') + '」\n仅从候选区/待固化区移除，不进地基。')) return;
      submitBoardOps([{op: el.dataset.kind, key: el.dataset.key}], dropBtn, '已提交 · 等 brain 丢弃…');
    });
  });
}

/* 条目详情小卡片：点击条目弹出，点击空白/✕/Esc 收起 */
function openMemCard(mid){
  closeMemCard();
  const m = (memEntries || []).find(x => String(x.id) === String(mid));
  if(!m) return;
  mpbrowse.querySelectorAll('.mp-brow').forEach(el => el.classList.toggle('cur', el.dataset.mid === String(mid)));
  const who = WHO_LABEL[m.who] || m.who || '—';
  const mood = Array.isArray(m.mood) ? m.mood : (m.mood ? [m.mood] : []);
  const tags = Array.isArray(m.tags) ? m.tags : [];
  const keys = Array.isArray(m.keys) ? m.keys : [];
  const chips = (m.type ? '<span class="mc-chip">' + escMem(String(m.type)) + '</span>' : '') +
    '<span class="mc-chip">' + escMem(String(who)) + '</span>' +
    mood.map(x => '<span class="mc-chip mood">' + escMem(String(x)) + '</span>').join('');
  const tagHtml = tags.length ? '<div class="mc-tags">' + tags.map(t => '<span class="mc-tag">#' + escMem(String(t)) + '</span>').join('') + '</div>' : '';
  const keyHtml = keys.length ? '<div class="mc-keys">关键词：' + keys.map(escMem).join(' · ') + '</div>' : '';
  memCard = document.createElement('div');
  memCard.className = 'memcard';
  memCard.innerHTML =
    '<div class="mc-head"><span class="mc-title">' + escMem(m.title || m.id || '') + '</span>' +
    '<button class="mc-x" title="收起">✕</button></div>' +
    '<div class="mc-note">' + escMem(m.note || '（无详情）') + '</div>' +
    (chips ? '<div class="mc-chips">' + chips + '</div>' : '') +
    tagHtml + keyHtml;
  memCard.addEventListener('click', e => e.stopPropagation());
  memCard.querySelector('.mc-x').addEventListener('click', e => { e.stopPropagation(); closeMemCard(); });
  mpbrowse.appendChild(memCard);
}
function closeMemCard(){
  if(memCard){ memCard.remove(); memCard = null; }
  if(mpbrowse) mpbrowse.querySelectorAll('.mp-brow').forEach(el => el.classList.remove('cur'));
}
function bindMem(){
  if(bound) return;                    // 幂等：不重复绑
  bound = true;
  document.getElementById('mpclose').addEventListener('click', closeMem);
  memmask.addEventListener('click', closeMem);
  document.getElementById('mpgo').addEventListener('click', doMemRecall);
  mpinp.addEventListener('keydown', e => { if(e.key === 'Enter'){ e.preventDefault(); doMemRecall(); } });
  const mpopenEl = document.getElementById('mpopen');
  if(mpopenEl){
  mpOpenLabel = mpopenEl.textContent;                       // 记住原始文案（恢复用）
  mpopenEl.addEventListener('click', () => {
    if(mpopenEl.disabled) return;                           // 防连点：中间态期间不再触发
    mpopenEl.disabled = true;                               // 点击即刻禁用
    clearTimeout(mpOpenTimer);
    mpOpenTimer = setTimeout(() => {                        // ≤300ms 返回则不显示中间态
      mpOpenTimer = null;
      mpopenEl.textContent = '正在启动开发者管理台…';
    }, 300);
    const restore = () => {
      clearTimeout(mpOpenTimer); mpOpenTimer = null;
      mpopenEl.disabled = false;
      mpopenEl.textContent = mpOpenLabel;
    };
    try { Bridge.mem_open_viz().then(restore, restore); }   // 异常也恢复，别让按钮永久禁用
    catch(e){ restore(); }
  });
  }
  if(mpbrowse) mpbrowse.addEventListener('click', () => { if(memCard) closeMemCard(); });
  document.querySelectorAll('#mempool .mptab').forEach(bt => {
    bt.addEventListener('click', () => {
      document.querySelectorAll('#mempool .mptab').forEach(x => x.classList.remove('on'));
      bt.classList.add('on');
      document.querySelectorAll('#mempool .mp-page').forEach(p => p.style.display = 'none');
      const pg = document.getElementById('mp-' + bt.dataset.mtab);
      if(pg) pg.style.display = 'flex';   // 必须 flex：.mp-page 限高滚动依赖 flex 链
      if(bt.dataset.mtab === 'browse' && !browseLoaded) loadMemBrowse();
      if(bt.dataset.mtab === 'board' && !boardLoaded) loadMemBoard();
    });
  });
  escHandler = e => {
    if(e.key === 'Escape' && mempool.classList.contains('on')){
      e.preventDefault(); e.stopPropagation();
      if(memCard){ closeMemCard(); return; }
      closeMem();
    }
  };
  window.addEventListener('keydown', escHandler, true);
}

/* 2026-12-28：入口改为「开发者管理」——人物卡按钮直接打开开发者管理平台（记忆网络只是平台里的一个板块） */
let devOpening = false;
function openDevAdmin(){
  if(devOpening) return;
  devOpening = true;
  try{ if(typeof toast === 'function') toast('正在打开开发者管理平台…'); }catch(_){}
  const done = () => { setTimeout(() => { devOpening = false; }, 800); };
  try{
    const p = Bridge.mem_open_viz();
    if(p && p.then) p.then(done, done); else done();
  }catch(e){ devOpening = false; }
}
registerPlugin({
  id: 'memory', label: '开发者管理', title: '开发者管理平台', btnId: 'hcmem',
  svg: '<svg viewBox="0 0 24 24"><path d="M12 8a4 4 0 1 0 0 8 4 4 0 0 0 0-8zm9.4 4a7.4 7.4 0 0 0-.1-1.1l2-1.5-2-3.4-2.3 1a7.5 7.5 0 0 0-1.9-1.1L16.7 3h-4l-.4 2.4a7.5 7.5 0 0 0-1.9 1.1l-2.3-1-2 3.4 2 1.5a7.4 7.4 0 0 0 0 2.2l-2 1.5 2 3.4 2.3-1a7.5 7.5 0 0 0 1.9 1.1L12.7 21h4l.4-2.4a7.5 7.5 0 0 0 1.9-1.1l2.3 1 2-3.4-2-1.5c.07-.36.1-.73.1-1.1z"/></svg>',
  async install(){
    if(document.getElementById('mempool')) return;      // 幂等：已在就返回
    injectCss();
    await injectDom();                                  // 注入失败 ⇒ 抛错 ⇒ 装载器降级，不渲染入口
    renderHeroBtn('memory', this);
    const hcb = document.getElementById('hcmem');       // 人物卡按钮：直接打开开发者管理平台
    if(hcb) hcb.addEventListener('click', () => { closeHero(); openDevAdmin(); });
    bindMem();
  },
  unmount(){
    if(mpOpenTimer){ clearTimeout(mpOpenTimer); mpOpenTimer = null; }   // A：取消中间态延时
    { const _b = document.getElementById('mpopen');                      // A：仍在中间态则复位
      if(_b && mpOpenLabel !== null){ _b.disabled = false; _b.textContent = mpOpenLabel; } }
    mpOpenLabel = null;
    if(escHandler){ window.removeEventListener('keydown', escHandler, true); escHandler = null; }
    if(memCard){ memCard.remove(); memCard = null; }
    const m = document.getElementById('memoryMount'); if(m) m.remove();
    const c = document.getElementById('memoryCss');   if(c) c.remove();
    removeHeroBtn('memory');
    bound = false;
    memLoading = false; browseLoaded = false; boardLoaded = false; memBusy = false;
    memEntries = [];
    memmask = mempool = mpsum = mpres = mpinp = mpbrowse = mpboard = null;
    /* A 类：⛔ 不碰 18977、⛔ 不碰 memory.enabled */
  },
});
})();
