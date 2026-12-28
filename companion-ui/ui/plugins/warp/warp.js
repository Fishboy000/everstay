(function(){
/* 去那边插件（世界切换；2026-10-03 拆出）
 * 拆自 app.js 穿越模式段（bphone/phonefloat 元素 + L233-240 绑定 + L435-444 phoneFire）
 * + index.html L40-41 / L294-306 + style.css L653-708 + 新增穿越面板。
 * 函数体一行未改；结构适配（按 04 施工单 §2 接口定稿）：
 *   1) worldMode/phoneOpen/uiHeartbeat + setWorld/enterSim/exitSim/enterPhone/exitPhone
 *      **全部留主程序**（消息段在读 worldMode）；本插件只负责"跟世界有关的界面控件"
 *   2) 控件显隐走 window.WarpUI.applyMode(mode) 钩子（主程序不持有本插件元素）
 *   3) pffeed 镜像改惰性查找（元素由本插件注入）
 *   4) 面板型：#hcwarp → 开"穿越面板"；按钮随世界变（前往那边 / 返回）
 *   5) #bphone 插回顶栏 #top（.ibtn 全局样式，但 flex 排布依赖 #top）
 * B 类（真关）：unmount() 把世界复位 setWorld('online') + 拔掉全部控件。
 * ⛔ 不碰后端多线机制（SIM_HISTORY_FILE 分流 / Api.set_ui_mode / brain 载体选择）。 */
let warpmask = null, warppool = null, phonefloat = null, bphone = null;
let escHandler = null;   /* window 级 ESC 监听（capture:true，unmount 要能解绑） */
let bound = false;       /* bindWarp 幂等标记 */

function injectCss(){
  if(document.getElementById('warpCss')) return;           // 幂等
  const l = document.createElement('link');
  l.id = 'warpCss'; l.rel = 'stylesheet'; l.href = 'plugins/warp/warp.css';
  document.head.appendChild(l);
}
async function injectDom(){
  if(document.getElementById('phonefloat')) return;       // 幂等
  const r = await fetch('plugins/warp/warp.html');
  const tmp = document.createElement('template');
  tmp.innerHTML = await r.text();
  /* #bphone 是顶栏按钮（.ibtn 有全局样式，但 flex 排布依赖 #top 容器）—— 插回顶栏原位（bmin 前） */
  const bp = tmp.content.querySelector('#bphone');
  const top = document.getElementById('top');
  if(bp && top){
    const bmin = document.getElementById('bmin');
    top.insertBefore(bp, bmin || null);
  }
  /* 其余（warpmask / warppool / phonefloat）挂 body */
  const box = document.createElement('div');
  box.id = 'warpMount';
  box.appendChild(tmp.content);
  document.body.appendChild(box);
  bphone = bp || null;
  warpmask = document.getElementById('warpmask');
  warppool = document.getElementById('warppool');
  phonefloat = document.getElementById('phonefloat');
}

/* ---------- 世界面板 ----------
   两界：去那边/返回（online ↔ sim_face）；线上=这边，穿越线=那边。
   一界（2026-12-28）：两条线叫「线上 / 线下」，sim_phone=线上（手机聊天）/ sim_face=线下（见面当面互动）。 */
function _isOne(){ return !!(window.WORLD_API && WORLD_API.isOne && WORLD_API.isOne()); }
/* 人物卡菜单按钮文案按当前状态取「要去的那一边」：线上时显示线下，线下时显示线上。 */
function _heroLabel(){
  if(!_isOne()) return '去那边';
  return worldMode === 'sim_face' ? '线上' : '线下';
}
function _updateHeroBtnLabel(){
  if(!_isOne()) return;
  const hcb = document.getElementById('hcwarp');
  if(!hcb) return;
  const lbl = _heroLabel();
  const svg = hcb.querySelector('svg');
  hcb.innerHTML = (svg ? svg.outerHTML : '') + lbl + '<span class="arr">›</span>';
  hcb.title = lbl;
  hcb.setAttribute('aria-label', lbl);
}
function openWarp(){
  warppool.classList.add('on'); warpmask.classList.add('on');
  const st = document.getElementById('warpstatus');
  const go = document.getElementById('warpgo');
  const title = warppool.querySelector('.mp-title');
  if(_isOne()){
    const offline = (worldMode === 'sim_face');
    if(title) title.textContent = '线上 / 线下';
    if(st) st.textContent = offline ? '当前：线下（见面了，当面互动）' : '当前：线上（没见面，手机线上聊天）';
    if(go) go.textContent = offline ? '切到线上' : '切到线下';
  } else {
    if(title) title.textContent = '去那边';
    if(st) st.textContent = '当前：' + (worldMode === 'online' ? '这边' : '那边');
    if(go) go.textContent = (worldMode === 'online') ? '前往那边' : '返回';
  }
}
function closeWarp(){
  warppool.classList.remove('on'); warpmask.classList.remove('on');
}
/* 小手机浮层发送：同一通道（聚合→brain），输入走浮层自己的框 */
function phoneFire(){
  const pin = document.getElementById('pfinp');
  const t = textOf(pin).trim();
  if(!t || !canSend) return;
  pin.innerHTML = '';
  Bridge.send_text(t, null);
}
function bindWarp(){
  if(bound) return;                    // 幂等：不重复绑
  bound = true;
  if(bphone) bphone.addEventListener('click', enterPhone);          // 顶栏小手机 → enterPhone()（主程序）
  document.getElementById('pfclose').addEventListener('click', exitPhone);
  document.getElementById('pffeed').addEventListener('click', e => {
    const rb = e.target.closest('.recall');
    if(rb){ e.stopPropagation(); recallMsg(rb.dataset.seq, rb); return; }
    const av = e.target.closest('.av'); if(av) openHero();
  });
  const pin = document.getElementById('pfinp');
  if(pin) pin.addEventListener('keydown', e => {
    if(e.key === 'Enter' && !e.shiftKey && !e.ctrlKey && !e.altKey){ e.preventDefault(); phoneFire(); }
  });
  const ps = document.getElementById('pfsend');
  if(ps) ps.addEventListener('click', phoneFire);
  document.getElementById('warpclose').addEventListener('click', closeWarp);
  document.getElementById('warpgo').addEventListener('click', () => {
    if(_isOne()){
      if(window.WORLD_API && WORLD_API.toggleMeet) WORLD_API.toggleMeet();
    } else if(worldMode === 'online'){ enterSim(); }
    else { exitSim(); }
    closeWarp();
  });
  warpmask.addEventListener('click', closeWarp);
  escHandler = e => {
    if(e.key === 'Escape' && warppool.classList.contains('on')){
      e.preventDefault(); e.stopPropagation(); closeWarp();
    }
  };
  window.addEventListener('keydown', escHandler, true);
}

/* ---------- 主程序 ↔ 插件接口（04 施工单 §2.1）：控件显隐归插件自己 ---------- */
window.WarpUI = {
  applyMode(mode){
    _updateHeroBtnLabel();                         // 人物卡入口文案跟随当前线上/线下状态
    if(!bphone || !phonefloat) return;             // 未 install 时其余什么都不做
    if(_isOne()){                                  // 一界：不弹小手机浮层（sim_phone 就在主窗口聊），顶栏小手机按钮也收起
      bphone.style.display = 'none';
      phonefloat.style.display = 'none';
      return;
    }
    const inSim = mode !== 'online';
    bphone.style.display = inSim ? 'inline-flex' : 'none';
    phonefloat.style.display = (mode === 'sim_phone') ? 'flex' : 'none';
  }
};

const _oneLabel = _isOne();
registerPlugin({
  id: 'warp', label: _heroLabel(), title: _heroLabel(), btnId: 'hcwarp',
  svg: '<svg viewBox="0 0 24 24"><path d="M12 2l2.4 7.6L22 12l-7.6 2.4L12 22l-2.4-7.6L2 12l7.6-2.4z"/></svg>',
  async install(){
    if(document.getElementById('phonefloat')) return;       // 幂等：已在就返回
    injectCss();
    await injectDom();                                     // 注入失败 ⇒ 抛错 ⇒ 装载器降级，不渲染入口
    renderHeroBtn('warp', this);
    const hcb = document.getElementById('hcwarp');         // 人物卡按钮点击：主程序不分发，由插件自绑
    if(hcb) hcb.addEventListener('click', () => { closeHero(); openWarp(); });
    bindWarp();
    if(window.WarpUI && WarpUI.applyMode) WarpUI.applyMode(worldMode);   // 按当前世界刷一次显隐
  },
  unmount(){
    if(escHandler){ window.removeEventListener('keydown', escHandler, true); escHandler = null; }
    if(bphone){ bphone.remove(); bphone = null; }
    const m = document.getElementById('warpMount'); if(m) m.remove();
    const c = document.getElementById('warpCss');   if(c) c.remove();
    setWorld('online');                            // ⭐ 关掉 = 真关：世界复位（WarpUI 钩子隐藏控件）
    removeHeroBtn('warp');
    delete window.WarpUI;
    bound = false;
    warpmask = warppool = phonefloat = null;
  },
});
})();
