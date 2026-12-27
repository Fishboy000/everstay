/* ============================================================
 * 手机端插件（档 2 拆出 · 2026-10-03）
 * 拆自 app.js（refreshMobileHint / 面板常量 / loadPhone / openPhone /
 *   closePhone / drawQr / bindPhone）+ index.html L279-299 + style.css L697-734。
 * 函数体一行未改；仅两处结构适配：
 *   1) phonemask/phonepool 由顶层 const 改为 let，install() 注入 DOM 后赋值
 *   2) bindPhone 由立即执行改为 install() 内调用，ESC 监听与延迟刷新存句柄
 * 由装载器按 entry 动态注入；关闭时 unmount() 真移除 DOM + 停 19078 服务。
 * ============================================================ */
(function(){
let escHandler = null;      /* window 级 ESC 监听（unmount 要能解绑） */
let refreshTimer = null;    /* set_mobile 后那次延迟刷新（unmount 要能清） */
let phoneBound = false;     /* bindPhone 幂等标记 */
let phonemask = null, phonepool = null;   /* injectDom 成功后才可取 */

/* 手机端开关状态提示（弹层 #phonestatus + 地址行 #qrurl；install 时预热一次） */
function refreshMobileHint(){
  if(!Bridge.get_mobile) return;
  Bridge.get_mobile().then(r => {
    const ps = document.getElementById('phonestatus');
    if(r && ps){
      if(r.on && r.running) ps.innerHTML = '<span class="pp-live"></span>状态：运行中';
      else if(r.on) ps.innerHTML = '<span class="pp-live"></span>状态：启动中…';
      else ps.innerHTML = '<span class="pp-off"></span>状态：未运行';
    }
    const url = document.getElementById('qrurl');
    if(r && url) url.textContent = r.url || 'http://<电脑IP>:19078/ui/';
    const pv = document.getElementById('pinval');
    if(r && pv) pv.textContent = r.pin || '未生成';
  }).catch(e => console.warn('[phone] 状态刷新失败：', e));
}

function loadPhone(){
  if(!Bridge.get_mobile) return;
  Bridge.get_mobile().then(r => {
    const chk = document.getElementById('pmmobile');
    if(chk && r && typeof r.on === 'boolean') chk.checked = r.on;
    refreshMobileHint();          // 状态行 + 地址行
    drawQr(r);
  }).catch(e => console.warn('[phone] 二维码状态加载失败：', e));
}
function openPhone(){
  phonepool.classList.add('on'); phonemask.classList.add('on');
  loadPhone();
}
function closePhone(){
  phonepool.classList.remove('on'); phonemask.classList.remove('on');
}
function drawQr(r){
  const qb = document.getElementById('qrbox');
  if(!qb) return;
  const url = (r && r.url) || '';
  qb.innerHTML = '';
  if(!url){ qb.innerHTML = '<span class="qr-empty">地址不可用</span>'; return; }
  try{
    new QRCode(qb, { text: url, width: 180, height: 180, correctLevel: QRCode.CorrectLevel.M });
  }catch(e){
    qb.innerHTML = '<span class="qr-empty">二维码生成失败</span>';
  }
}
function bindPhone(){
  if(phoneBound) return;                    // 幂等：不重复绑
  phoneBound = true;
  const pc = document.getElementById('phoneclose');
  if(pc) pc.addEventListener('click', closePhone);
  phonemask.addEventListener('click', closePhone);
  escHandler = e => {
    if(e.key === 'Escape' && phonepool.classList.contains('on')){
      e.preventDefault(); e.stopPropagation(); closePhone();
    }
  };
  window.addEventListener('keydown', escHandler, true);
  const chk = document.getElementById('pmmobile');
  if(chk) chk.addEventListener('change', () => {
    if(!Bridge.set_mobile){ chk.checked = !chk.checked; return; }
    Bridge.set_mobile(chk.checked).then(r => {
      if(r && typeof r.on === 'boolean') chk.checked = r.on;
      refreshTimer = setTimeout(loadPhone, 1500);   // 等服务实际起来后再刷一次状态/二维码
    }).catch(e => console.warn('[phone] 开关失败：', e));
  });
  const pr = document.getElementById('phonerefresh');
  if(pr) pr.addEventListener('click', loadPhone);
  const po = document.getElementById('phoneopen');
  if(po) po.addEventListener('click', () => {
    if(Bridge.get_mobile) Bridge.get_mobile().then(r => { if(r && r.url) window.open(r.url, '_blank'); }).catch(e => console.warn('[phone] 取地址失败：', e));
  });
  const cp = document.getElementById('qrcopy');
  if(cp) cp.addEventListener('click', () => {
    const u = document.getElementById('qrurl');
    if(!u || !u.textContent || u.textContent.indexOf('http') !== 0) return;
    if(navigator.clipboard && navigator.clipboard.writeText){
      navigator.clipboard.writeText(u.textContent).then(() => toast('地址已复制')).catch(() => {});
    }
  });
  const pk = document.getElementById('pincopy');
  if(pk) pk.addEventListener('click', () => {
    const v = document.getElementById('pinval');
    const t = (v && v.textContent) || '';
    if(!/^\d{6}$/.test(t)) return;   // 只有 6 位数字才复制
    if(navigator.clipboard && navigator.clipboard.writeText){
      navigator.clipboard.writeText(t).then(() => toast('PIN 已复制')).catch(() => {});
    }
  });
}

function injectCss(){
  if(document.getElementById('phoneCss')) return;            // 幂等
  const l = document.createElement('link');
  l.id = 'phoneCss'; l.rel = 'stylesheet'; l.href = 'plugins/phone/phone.css';
  document.head.appendChild(l);
}
async function injectDom(){
  if(document.getElementById('phonepool')) return;            // 幂等
  const r = await fetch('plugins/phone/phone.html');
  const box = document.createElement('div');
  box.id = 'phoneMount';
  box.innerHTML = await r.text();
  document.body.appendChild(box);
  phonemask = document.getElementById('phonemask');
  phonepool = document.getElementById('phonepool');
}

registerPlugin({
  id: 'phone',
  btnId: 'hcphone',
  label: '手机端', title: '手机端',
  svg: '<svg viewBox="0 0 24 24"><path d="M17 1H7a2 2 0 0 0-2 2v18a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V3a2 2 0 0 0-2-2zm0 15H7V4h10v12zM9 17.5h6v1.5H9z"/></svg>',
  async install(){
    if(document.getElementById('phonepool')) return;          // 幂等：已在就返回
    injectCss();
    await injectDom();                                        // 注入失败 ⇒ 抛错 ⇒ 装载器降级，不渲染入口
    renderHeroBtn('phone', this);
    const hcb = document.getElementById('hcphone');           // 人物卡按钮点击：主程序不分发，由插件自绑
    if(hcb) hcb.addEventListener('click', () => { closeHero(); openPhone(); });
    bindPhone();
    refreshMobileHint();
  },
  async unmount(){
    if(refreshTimer){ clearTimeout(refreshTimer); refreshTimer = null; }
    if(escHandler){ window.removeEventListener('keydown', escHandler, true); escHandler = null; }
    const m = document.getElementById('phoneMount'); if(m) m.remove();
    const c = document.getElementById('phoneCss');   if(c) c.remove();
    removeHeroBtn('phone');
    phoneBound = false;
    /* 真关（B 类）：停 19078；失败 ⇒ 抛错 ⇒ 开关回弹、配置不落盘 */
    if(Bridge.set_mobile){
      const r = await Bridge.set_mobile(false);
      if(!r || r.on !== false) throw new Error('停止手机端服务失败');
    }
  },
});
})();
