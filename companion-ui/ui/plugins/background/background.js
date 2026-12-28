(function(){
/* ===========================================================================
 * 聊天背景插件（id=background）· P6 自定义上传 + 自动配色
 * ---------------------------------------------------------------------------
 * 在 P3 背景层 / P4 持久化 / P5 编辑器之上新增：
 *   · 上传：FileReader 原图 dataURL → save_plugin_asset 落盘 assets/user_<线>_<ts>.<ext>
 *           （重新上传 old_name 删旧）；Canvas 120×160 仅用于本地提色，不回传。
 *     配置只存相对路径字符串，base64 绝不进 brain_config.json。
 *   · 提色：门限 L .06–.85 / S≤.55 过滤 → 色相聚类(k≤4) → 向暗 L .08–.13、S .08–.20
 *     柔化，产出一组中性 token（A 档，不动 --accent 全套=品牌绿）。
 *   · autoAccent（B 档）：另在 S .5–.7 / L .45–.6 中找强调色，真算 WCAG，
 *     白字压强调色≥4.5 且强调色在暗底≥3 才可用，否则 autoAccent 强制回退 false。
 *   · override：固定 <style id="bg-palette-override">，选择器
 *     :root:not([data-theme="light"])（只落深色 root，浅色物理不匹配、零污染）；
 *     随当前线重建；还原默认 / 取消 / unmount 必删。
 * 视觉算法/mask/veil 仍逐字复刻 %TEMP%\xc_bg_demo2.html。
 * ===========================================================================*/

/* ---------------- 默认配置 ---------------- */
/* ⚠️ offline 的语义是「穿越线」，不是「离线」（键名有误导，别被带跑）。 */
const LINE_KEYS = ['online', 'offline'];
const DEFAULT_IMG = { online:'assets/online.png', offline:'assets/offline.png' };
const LIMITS = { peak:[0.40, 1.00], start:[0.00, 0.55], veil:[0.00, 1.00], brightness:[0.60, 1.00] };
const PLUGIN_ID = 'background';
const URL_PREFIX = 'plugins/background/';
const OVERRIDE_ID = 'bg-palette-override';
const DEPS_POLL_MS = 1500;
const SW_W = 120, SW_H = 160;

function defaultLine(img){
  return { source:'builtin', image:img,
    peak:0.82, start:0.18, veil:1.0, vmask:true, brightness:0.85,
    autoAccent:false, palette:null };
}
function defaultConfig(){
  return { online:defaultLine(DEFAULT_IMG.online), offline:defaultLine(DEFAULT_IMG.offline) };
}

/* ---------------- 规范化 ---------------- */
function clampNum(v, lo, hi, dft){
  const n = Number(v);
  if(!isFinite(n)) return dft;
  return Math.min(hi, Math.max(lo, n));
}
function normalizeLine(saved, img){
  const D = defaultLine(img);
  if(!saved || typeof saved !== 'object') return D;
  return {
    source: saved.source === 'custom' ? 'custom' : 'builtin',
    image: (typeof saved.image === 'string' && saved.image) ? saved.image : D.image,
    peak: clampNum(saved.peak, ...LIMITS.peak, D.peak),
    start: clampNum(saved.start, ...LIMITS.start, D.start),
    veil: clampNum(saved.veil, ...LIMITS.veil, D.veil),
    vmask: typeof saved.vmask === 'boolean' ? saved.vmask : D.vmask,
    brightness: clampNum(saved.brightness, ...LIMITS.brightness, D.brightness),
    autoAccent: typeof saved.autoAccent === 'boolean' ? saved.autoAccent : false,
    palette: (saved.palette && typeof saved.palette === 'object') ? saved.palette : null,
  };
}
function normalizeConfig(saved){
  return {
    online:  normalizeLine(saved && saved.online,  DEFAULT_IMG.online),
    offline: normalizeLine(saved && saved.offline, DEFAULT_IMG.offline),
  };
}

/* ---------------- 颜色：parse / HSL / WCAG ---------------- */
function parseColor(v){
  if(!v) return null;
  v = String(v).trim();
  let m = v.match(/^#([0-9a-f]{3}|[0-9a-f]{6})$/i);
  if(m){
    let h = m[1];
    if(h.length === 3) h = h.split('').map(c => c + c).join('');
    return { r:parseInt(h.slice(0,2),16), g:parseInt(h.slice(2,4),16), b:parseInt(h.slice(4,6),16) };
  }
  m = v.match(/rgba?\(\s*(\d+)[,\s]+(\d+)[,\s]+(\d+)/i);
  if(m) return { r:+m[1], g:+m[2], b:+m[3] };
  return null;
}
function readBgRgb(){
  let raw = '';
  try{ raw = getComputedStyle(document.documentElement).getPropertyValue('--bg') || ''; }catch(_){ raw = ''; }
  return parseColor(raw) || { r:21, g:22, b:26 };
}
function clamp255(n){ return Math.max(0, Math.min(255, Math.round(n))); }
function rgbToHsl(r, g, b){
  r /= 255; g /= 255; b /= 255;
  const mx = Math.max(r,g,b), mn = Math.min(r,g,b);
  let h = 0, s = 0; const l = (mx + mn) / 2;
  const d = mx - mn;
  if(d !== 0){
    s = l > 0.5 ? d / (2 - mx - mn) : d / (mx + mn);
    switch(mx){
      case r: h = (g - b) / d + (g < b ? 6 : 0); break;
      case g: h = (b - r) / d + 2; break;
      default: h = (r - g) / d + 4;
    }
    h *= 60;
  }
  return { h, s, l };
}
function hslToRgb(h, s, l){
  h = ((h % 360) + 360) % 360;
  const c = (1 - Math.abs(2 * l - 1)) * s;
  const x = c * (1 - Math.abs(((h / 60) % 2) - 1));
  const m = l - c / 2;
  let r=0, g=0, b=0;
  if(h < 60){ r=c; g=x; b=0; } else if(h < 120){ r=x; g=c; b=0; }
  else if(h < 180){ r=0; g=c; b=x; } else if(h < 240){ r=0; g=x; b=c; }
  else if(h < 300){ r=x; g=0; b=c; } else { r=c; g=0; b=x; }
  return [clamp255((r+m)*255), clamp255((g+m)*255), clamp255((b+m)*255)];
}
function hex(h, s, l){ const [r,g,b] = hslToRgb(h,s,l); return '#' + [r,g,b].map(v => v.toString(16).padStart(2,'0')).join(''); }
function rgbaHsl(h, s, l, a){ const [r,g,b] = hslToRgb(h,s,l); return 'rgba(' + r + ',' + g + ',' + b + ',' + a + ')'; }
function rgbaRgb(rgb, a){ return 'rgba(' + rgb[0] + ',' + rgb[1] + ',' + rgb[2] + ',' + a + ')'; }
/* sRGB 相对亮度（WCAG 2.x）*/
function chanLin(c){ c /= 255; return c <= 0.03928 ? c / 12.92 : Math.pow((c + 0.055) / 1.055, 2.4); }
function relLum(rgb){ return 0.2126 * chanLin(rgb[0]) + 0.7152 * chanLin(rgb[1]) + 0.0722 * chanLin(rgb[2]); }
function contrast(rgbA, rgbB){
  const la = relLum(rgbA), lb = relLum(rgbB);
  const hi = Math.max(la, lb), lo = Math.min(la, lb);
  return (hi + 0.05) / (lo + 0.05);
}

/* ---------------- 提色（纯像素 → palette，可单测）---------------- */
/* data: Uint8ClampedArray RGBA；返回 {neutral:{--var:val,...}, accent:{...}|null, meta} 或 null */
function analyzePixels(data){
  const BINS = 24;                       /* 每 15° 一桶 */
  const neut = new Array(BINS).fill(0);  /* 门限后中性像素的色相计数 */
  const acc  = new Array(BINS).fill(0);  /* 候选强调色像素计数（全图，S .5–.7/L .45–.6）*/
  let nNeut = 0, satSum = 0;
  for(let i = 0; i + 3 < data.length; i += 4){
    const a = data[i+3];
    if(a < 125) continue;
    const { h, s, l } = rgbToHsl(data[i], data[i+1], data[i+2]);
    if(l > 0.06 && l < 0.85 && s <= 0.55){
      const b = Math.min(BINS - 1, Math.floor(((h % 360) / 360) * BINS));
      neut[b]++; nNeut++; satSum += s;
    }
    if(l >= 0.45 && l <= 0.60 && s >= 0.50 && s <= 0.70){
      const b = Math.min(BINS - 1, Math.floor(((h % 360) / 360) * BINS));
      acc[b]++;
    }
  }
  if(nNeut < 32) return null;            /* 有效像素太少：交上层走兜底 */

  const topBin = arr => { let bi = 0; for(let i=1;i<arr.length;i++) if(arr[i] > arr[bi]) bi = i; return bi; };
  const hb = topBin(neut);
  const hue = (hb + 0.5) * (360 / BINS);
  const baseSat = satSum / nNeut;
  const S0 = Math.min(0.20, Math.max(0.08, baseSat * 0.55 + 0.06));  /* 向中性压低到 .08–.20 */
  const L0 = 0.105;                                                  /* 背景暗区 .08–.13 取中 */

  /* A 档中性 token（对齐 cyan/purple/orange 预设结构；绝不写任何 --accent*）*/
  const Lpanel = Math.min(0.18, L0 + 0.05);
  const Lp2 = Lpanel + 0.03, Lraise = Lp2 + 0.04, Lhover = Lraise + 0.05;
  const bgRgb = hslToRgb(hue, S0, L0);
  const neutral = {
    '--bg': hex(hue, S0, L0),
    '--panel': hex(hue, S0, Lpanel),
    '--panel2': hex(hue, S0, Lp2),
    '--raise': hex(hue, S0, Lraise),
    '--hover': hex(hue, S0, Lhover),
    '--line': rgbaHsl(hue, Math.min(0.30, S0 + 0.10), 0.80, 0.075),
    '--line2': rgbaHsl(hue, Math.min(0.34, S0 + 0.14), 0.82, 0.12),
    '--sys-bg': rgbaHsl(hue, Math.min(0.40, S0 + 0.20), 0.80, 0.04),
    '--top-bg': rgbaRgb(bgRgb, 0.70),
    '--sbar-bg': rgbaRgb(bgRgb, 0.86),
    '--composer-bg': rgbaRgb(bgRgb, 0.72),
    '--side-bg': 'linear-gradient(180deg,' + hex(hue,S0,Lpanel) + ',' + hex(hue,S0,L0) + ')',
  };
  /* 文字三档：确保主文字对 --bg 真达 4.5:1，不达标就加亮 */
  let lText = 0.91;
  const floor = () => contrast(hslToRgb(hue, Math.min(0.12, S0), lText), bgRgb);
  for(let k = 0; k < 12 && floor() < 4.5; k++) lText = Math.min(0.98, lText + 0.02);
  neutral['--text'] = hex(hue, Math.min(0.12, S0), lText);
  neutral['--dim']  = hex(hue, Math.min(0.10, S0), 0.70);
  neutral['--dim2'] = hex(hue, Math.min(0.08, S0), 0.54);

  /* B 档强调色：找主色相后在明度窗口内搜一个同时过两道对比度的色 */
  let accentBlock = null;
  const accTotal = acc.reduce((a,b) => a + b, 0);
  if(accTotal >= 16){
    const ab = topBin(acc);
    const ah = (ab + 0.5) * (360 / BINS);
    let pick = null;
    for(let li = 0.60; li >= 0.45 - 1e-9; li -= 0.02){
      for(let si = 0.70; si >= 0.50 - 1e-9; si -= 0.05){
        const cand = hslToRgb(ah, si, li);
        if(contrast([255,255,255], cand) >= 4.5 && contrast(cand, bgRgb) >= 3.0){ pick = { rgb:cand, h:ah, s:si, l:li }; break; }
      }
      if(pick) break;
    }
    if(pick){
      const { h:H, s:S, l:L } = pick;
      const rgbA = pick.rgb;
      accentBlock = {
        '--accent': hex(H,S,L),
        '--accent2': hex(H, Math.max(0,S-0.08), Math.min(0.78,L+0.09)),
        '--accent-deep': hex(H,S,Math.max(0.18,L-0.16)),
        '--accent-soft': rgbaRgb(rgbA,0.10),
        '--accent-line': rgbaRgb(rgbA,0.24),
        '--accent-text': (function(){ let lt=0.78; for(let k=0;k<10 && contrast(hslToRgb(H,Math.min(0.6,S+0.05),lt),bgRgb)<4.5;k++) lt=Math.min(0.9,lt+0.02); return hex(H,Math.min(0.6,S+0.05),lt); })(),
        '--accent-glow': rgbaRgb(hslToRgb(H,Math.max(0,S-0.08),Math.min(0.78,L+0.09)),0.9),
        '--accent-ring-glow': rgbaRgb(rgbA,0.22),
        '--accent-grad2': hex(H,S,Math.max(0.2,L-0.07)),
        '--accent-btn-soft': rgbaRgb(rgbA,0.14),
        '--accent-btn-line': rgbaRgb(rgbA,0.5),
        '--accent-check': hex(H,S,L),
        '--accent-text-deep': hex(H,S,Math.max(0.16,L-0.2)),
        '--accent-lite': hex(H,Math.max(0,S-0.12),Math.min(0.86,L+0.22)),
        '--accent-lite2': hex(H,Math.max(0,S-0.10),Math.min(0.82,L+0.16)),
        '--bub-me-fg': '#ffffff',
      };
    }
  }
  return { neutral, accent: accentBlock, meta:{ hue, sat:S0, nNeut } };
}

/* 生成 override CSS：选择器只匹配深色 root；浅色下 :not 不成立 → 物理不污染 */
function buildOverrideCss(palette, autoAccent){
  if(!palette || !palette.neutral) return '';
  const sel = ':root:not([data-theme="light"])';
  const decls = Object.assign({}, palette.neutral);
  if(autoAccent && palette.accent) Object.assign(decls, palette.accent);
  const body = Object.keys(decls).map(k => k + ':' + decls[k]).join(';');
  return sel + '{' + body + '}';
}

/* ---------------- mask / veil（逐字复刻 demo2）---------------- */
function buildH(p, st){
  const a = f => 'rgba(0,0,0,' + (p * f).toFixed(3) + ')';
  return 'linear-gradient(90deg,' +
    'rgba(0,0,0,0) 0%,' +
    a(.05) + ' ' + st + '%,' +
    a(.22) + ' ' + (st + (100 - st) * .30).toFixed(1) + '%,' +
    a(.50) + ' ' + (st + (100 - st) * .55).toFixed(1) + '%,' +
    a(.78) + ' ' + (st + (100 - st) * .80).toFixed(1) + '%,' +
    a(1) + ' 100%)';
}
function buildV(vmask){
  return vmask
    ? 'linear-gradient(0deg,rgba(0,0,0,0) 0%,rgba(0,0,0,.9) 9%,#000 18%,#000 82%,rgba(0,0,0,.9) 91%,rgba(0,0,0,0) 100%)'
    : 'linear-gradient(0deg,#000,#000)';
}

/* ---------------- 状态 ---------------- */
let cfg = defaultConfig();
let curKey = 'online';
let view = cfg.online;
let mount = null, imgEl = null, veilEl = null;
let themeObs = null, lifted = [];
let P = null, panelReady = false, panelBound = false, panelOn = false;
let editKey = 'online', warpOn = true, snapshot = null;
let pollTimer = null, escHandler = null;

/* 世界 → 线路。 */
function modeKey(mode){
  /* 一界（2026-12-28）：线上聊天=online 背景 / 线下见面=offline 背景；两界：穿越相关都用 offline */
  if(window.WORLD_API && WORLD_API.isOne && WORLD_API.isOne())
    return (mode === 'sim_phone' || mode === 'online') ? 'online' : 'offline';
  return (mode === 'sim_face' || mode === 'sim_phone') ? 'offline' : 'online';
}
function resolveImg(src){
  if(!src) return '';
  if(/^(https?:|data:|file:|plugins\b)/i.test(src)) return src;
  return URL_PREFIX + String(src).replace(/^\.?\//, '');
}
const $ = id => document.getElementById(id);

function applyMask(){
  if(!imgEl) return;
  const st = Math.round(view.start * 100);
  const hg = buildH(view.peak, st), vg = buildV(view.vmask);
  imgEl.style.webkitMaskImage = hg + ',' + vg;
  imgEl.style.maskImage = hg + ',' + vg;
  imgEl.style.webkitMaskComposite = 'source-in';
  imgEl.style.maskComposite = 'intersect';
}
function applyBrightness(){ if(imgEl) imgEl.style.filter = 'brightness(' + view.brightness + ')'; }
function applyImage(){ if(imgEl) imgEl.style.backgroundImage = 'url("' + resolveImg(view.image) + '")'; }
function applyVeil(){
  if(!veilEl) return;
  const { r, g, b } = readBgRgb();
  const a = view.veil;
  const rgb = x => 'rgba(' + r + ',' + g + ',' + b + ',' + (a * x).toFixed(3) + ')';
  veilEl.style.background =
    'linear-gradient(90deg,' +
    rgb(1) + ' 0%,' + rgb(.92) + ' 16%,' + rgb(.62) + ' 34%,' + rgb(.28) + ' 52%,' +
    'rgba(' + r + ',' + g + ',' + b + ',0) 70%)';
}
/* palette override 生命周期：随当前线重建；无 palette（内置/未开 autoAccent）即删节点 */
function applyOverride(){
  let node = document.getElementById(OVERRIDE_ID);
  const css = buildOverrideCss(view.palette, !!view.autoAccent);
  if(!css){ if(node) node.remove(); return; }
  if(!node){
    node = document.createElement('style');
    node.id = OVERRIDE_ID;
    document.head.appendChild(node);
  }
  node.textContent = css;
}
function removeOverride(){ const n = document.getElementById(OVERRIDE_ID); if(n) n.remove(); }

/* ---------------- 持久化 ---------------- */
async function loadConfig(){
  let saved = null;
  try{
    const rr = (window.Bridge && Bridge.get_plugin_config) ? await Bridge.get_plugin_config(PLUGIN_ID) : null;
    if(rr && rr.ok && rr.config) saved = rr.config;
  }catch(_){ saved = null; }
  cfg = normalizeConfig(saved);
}
async function saveConfig(){
  try{
    if(!window.Bridge || !Bridge.set_plugin_config) return false;
    const rr = await Bridge.set_plugin_config(PLUGIN_ID, cfg);
    return !!(rr && rr.ok);
  }catch(_){ return false; }
}

/* ---------------- 按线渲染 ---------------- */
function renderLine(){ applyImage(); applyMask(); applyBrightness(); applyVeil(); applyOverride(); }
function applyLine(key){
  if(!LINE_KEYS.includes(key)) key = 'online';
  curKey = key; view = cfg[key]; renderLine();
}
function isLight(){
  try{ return document.documentElement.getAttribute('data-theme') === 'light'; }catch(_){ return false; }
}
function refreshVisibility(){ if(mount) mount.classList.toggle('xc-light', isLight()); }
function syncLockState(){
  if(!P) return;
  const light = isLight();
  P.body.classList.toggle('xbg-locked', light);
  P.lightHint.hidden = !light;
}
function refresh(){ refreshVisibility(); applyVeil(); syncLockState(); }

/* ---------------- 层叠提升 ---------------- */
function liftStacking(){
  if(lifted.length) return;
  ['msgs', 'composer'].forEach(id => {
    const el = document.getElementById(id);
    if(!el) return;
    lifted.push({ el, position:el.style.position || '', zIndex:el.style.zIndex || '' });
    el.style.position = 'relative'; el.style.zIndex = '2';
  });
}
function restoreStacking(){
  lifted.forEach(({ el, position, zIndex }) => { try{ el.style.position = position; el.style.zIndex = zIndex; }catch(_){} });
  lifted = [];
}

/* ---------------- 背景层 DOM/CSS ---------------- */
function injectCss(){
  if(document.getElementById('backgroundCss')) return;
  const l = document.createElement('link');
  l.id = 'backgroundCss'; l.rel = 'stylesheet'; l.href = URL_PREFIX + 'background.css';
  document.head.appendChild(l);
}
function injectBgDom(){
  if(document.getElementById('xc-bg')) return;
  mount = document.createElement('div'); mount.id = 'xc-bg';
  imgEl = document.createElement('div');  imgEl.id = 'xc-bg-img';
  veilEl = document.createElement('div'); veilEl.id = 'xc-bg-veil';
  mount.appendChild(imgEl); mount.appendChild(veilEl);
  const main = document.getElementById('main');
  if(!main) throw new Error('background: #main 不存在，放弃注入');
  main.appendChild(mount);
}

/* ---------------- warp 依赖检测 ---------------- */
async function readWarp(){
  try{
    if(!window.Bridge || !Bridge.get_plugins) return true;
    const r = await Bridge.get_plugins();
    const en = r && r.items && r.items.warp && r.items.warp.enabled;
    return en !== false;
  }catch(_){ return true; }
}

/* ---------------- 上传提色（Canvas 本地）+ 落盘 ---------------- */
function loadImageFromDataURL(dataUrl){
  return new Promise((resolve, reject) => {
    try{
      const im = new Image();
      im.onload = () => resolve(im);
      im.onerror = () => reject(new Error('图片解码失败'));
      im.src = dataUrl;
    }catch(e){ reject(e); }
  });
}
function samplePixels(img){
  const cv = document.createElement('canvas');
  cv.width = SW_W; cv.height = SW_H;
  const ctx = cv.getContext('2d');
  if(!ctx) throw new Error('canvas 不可用');
  ctx.drawImage(img, 0, 0, SW_W, SW_H);
  return ctx.getImageData(0, 0, SW_W, SW_H).data;
}
const EXT_BY_MIME = { 'image/png':'png', 'image/jpeg':'jpg', 'image/webp':'webp', 'image/gif':'gif' };
function basenameAsset(p){ const s = String(p || ''); const i = s.lastIndexOf('/'); return i >= 0 ? s.slice(i + 1) : s; }
function setStatus(msg, tone){
  if(!P) return;
  P.upStatus.textContent = msg || '';
  P.upStatus.hidden = !msg;
  P.upStatus.style.color = tone === 'err' ? '' : '';   /* 颜色走 class/变量，不硬编码 */
}
async function handleFile(file){
  if(!file) return;
  const ext = EXT_BY_MIME[file.type] || ('' + (file.name.match(/\.(\w+)$/) || [,''])[1]).toLowerCase();
  if(['png','jpg','jpeg','webp','gif'].indexOf(ext) < 0){ setStatus('仅支持 PNG / JPG / WEBP / GIF', 'err'); return; }
  setStatus('正在分析图片…');
  let dataUrl = '';
  try{
    dataUrl = await new Promise((res, rej) => {
      const fr = new FileReader();
      fr.onload = () => res(fr.result); fr.onerror = () => rej(new Error('读取失败'));
      fr.readAsDataURL(file);
    });
    const im = await loadImageFromDataURL(dataUrl);
    let pixels;
    try{ pixels = samplePixels(im); }catch(_){ pixels = null; }
    let palette = null;
    if(pixels){
      try{ palette = analyzePixels(pixels); }catch(_){ palette = null; }
    }
    /* 落盘：只把原图 dataURL 交后端；配置只拿回相对路径 */
    const name = 'user_' + editKey + '_' + Date.now() + '.' + ext;
    const oldImg = (cfg[editKey] && cfg[editKey].source === 'custom') ? basenameAsset(cfg[editKey].image) : null;
    let rr = null;
    if(window.Bridge && Bridge.save_plugin_asset){
      rr = await Bridge.save_plugin_asset(PLUGIN_ID, name, dataUrl, oldImg);
    }
    if(!rr || !rr.ok){ setStatus('图片保存失败' + (rr && rr.error ? '：' + rr.error : ''), 'err'); return; }
    const relPath = rr.path;                       /* "assets/user_….ext" */
    if(!/^assets\/[A-Za-z0-9_.-]+$/.test(relPath) || relPath.indexOf('data:') >= 0){
      setStatus('返回路径异常，已放弃', 'err'); return;
    }
    const autoOk = !!(palette && palette.accent);
    BackgroundUI.updateLine(editKey, {
      source:'custom', image:relPath,
      palette: palette, autoAccent: false,       /* A 档默认；强调色需用户勾选且可用 */
    });
    P.fileInput.value = '';
    P.upName.textContent = file.name;
    syncControls();
    setStatus(palette
      ? (autoOk ? '已按图片配色（可勾选「主题色也随图」）' : '已按图片调配景；此图难提取清晰主题色')
      : '已设为背景图（未取得可用配色，保留默认界面色）');
  }catch(e){
    setStatus('上传失败：' + (e && e.message ? e.message : '未知错误'), 'err');
  }
}

/* ---------------- 编辑器面板 ---------------- */
function cachePanel(){
  P = {
    mask:$('xbgmask'), pool:$('xbgpool'), close:$('xbgclose'),
    tabsWrap:$('xbgTabs'), warpHint:$('xbgWarpHint'), lightHint:$('xbgLightHint'), body:$('xbgBody'),
    rPeak:$('rPeak'), rStart:$('rStart'), rVeil:$('rVeil'), rBright:$('rBright'), vVmask:$('vVmask'),
    vPeak:$('vPeak'), vStart:$('vStart'), vVeil:$('vVeil'), vBright:$('vBright'),
    vAccent:$('vAccent'), optCustom:$('xbgOptCustom'),
    uploadBtn:$('xbgUploadBtn'), fileInput:$('xbgFile'), upName:$('xbgUpName'), upStatus:$('xbgUpStatus'),
    reset:$('xbgReset'), cancel:$('xbgCancel'), save:$('xbgSave'),
    tabs: Array.prototype.slice.call($('xbgTabs').querySelectorAll('.xbg-tab')),
    opts: Array.prototype.slice.call($('xbgSource').querySelectorAll('.xbg-opt')),
  };
}
async function injectPanel(){
  if(panelReady) return true;
  if(!$('xbgpool')){
    try{
      const r = await fetch(URL_PREFIX + 'background.html');
      const t = document.createElement('template');
      t.innerHTML = await r.text();
      const box = document.createElement('div'); box.id = 'xbgMount';
      box.appendChild(t.content);
      document.body.appendChild(box);
    }catch(_){ panelReady = false; return false; }
  }
  cachePanel(); bindPanel(); panelReady = true; return true;
}
function setRange(input, label, frac){
  const v = Math.round(frac * 100);
  input.value = String(v); label.textContent = v + '%';
}
function syncControls(){
  if(!P) return;
  const L = cfg[editKey];
  setRange(P.rPeak, P.vPeak, L.peak);
  setRange(P.rStart, P.vStart, L.start);
  setRange(P.rVeil, P.vVeil, L.veil);
  setRange(P.rBright, P.vBright, L.brightness);
  P.vVmask.checked = !!L.vmask;
  P.opts.forEach(o => {
    if(o.dataset.custom){
      o.hidden = L.source !== 'custom';
      o.classList.toggle('on', L.source === 'custom');
    }else{
      o.classList.toggle('on', L.source === 'builtin' && o.dataset.img === L.image);
    }
  });
  /* autoAccent 勾选框：仅自定义图且确有可用强调色时可勾 */
  const canAccent = L.source === 'custom' && !!(L.palette && L.palette.accent);
  P.vAccent.disabled = !canAccent;
  P.vAccent.checked = !!L.autoAccent && canAccent;
  P.upName.textContent = L.source === 'custom' ? basenameAsset(L.image) : '';
  P.fileInput.value = '';
}
function syncTabVisibility(){
  if(!P) return;
  /* 2026-12-28：一界模式线路名是「线上 / 线下」，两界才是「线上 / 穿越线」 */
  const one = !!(window.WORLD_API && WORLD_API.isOne && WORLD_API.isOne());
  const off = P.tabs.find(t => t.dataset.line === 'offline');
  if(off){
    off.textContent = one ? '线下' : '穿越线';
    off.style.display = warpOn ? '' : 'none';
  }
  const onTab = P.tabs.find(t => t.dataset.line === 'online');
  if(onTab) onTab.textContent = '线上';
  if(P.warpHint) P.warpHint.textContent = one
    ? '开启「线上 / 线下」插件后，可配置线下的背景。'
    : '开启「去那边」插件后，可配置那边的背景。';
  P.warpHint.hidden = warpOn;
}
function selectTab(key){
  if(!LINE_KEYS.includes(key)) return;
  if(key === 'offline' && !warpOn) key = 'online';
  editKey = key;
  P.tabs.forEach(t => t.classList.toggle('on', t.dataset.line === key));
  applyLine(key);
  syncControls();
  setStatus('');
}
async function checkDeps(){
  const on = await readWarp();
  if(on === warpOn) return;
  warpOn = on;
  syncTabVisibility();
  if(!on && editKey === 'offline') selectTab('online');
}
function stopPoll(){ if(pollTimer !== null){ clearInterval(pollTimer); pollTimer = null; } }
function startPoll(){ stopPoll(); pollTimer = setInterval(checkDeps, DEPS_POLL_MS); }

async function finishClose(saved){
  if(!P) return;
  panelOn = false;
  stopPoll();
  P.mask.classList.remove('on'); P.pool.classList.remove('on');
  if(!saved && snapshot){ cfg = normalizeConfig(snapshot); }
  snapshot = null;
  let mode = 'online';
  try{
    const r = (window.Bridge && Bridge.get_ui_mode) ? await Bridge.get_ui_mode() : null;
    mode = (typeof r === 'string') ? r : ((r && r.mode) || 'online');
  }catch(_){ mode = 'online'; }
  applyLine(modeKey(mode));
  refreshVisibility();
}
function bindPanel(){
  if(panelBound || !P) return;
  panelBound = true;
  const onSlider = (input, label, field) => {
    input.addEventListener('input', () => {
      const v = Number(input.value) / 100;
      BackgroundUI.updateLine(editKey, (function(){ const o={}; o[field]=v; return o; })());
      label.textContent = Math.round(v * 100) + '%';
    });
  };
  onSlider(P.rPeak, P.vPeak, 'peak');
  onSlider(P.rStart, P.vStart, 'start');
  onSlider(P.rVeil, P.vVeil, 'veil');
  onSlider(P.rBright, P.vBright, 'brightness');
  P.vVmask.addEventListener('change', () => BackgroundUI.updateLine(editKey, { vmask: !!P.vVmask.checked }));
  P.vAccent.addEventListener('change', () => {
    const L = cfg[editKey];
    const can = !!(L.palette && L.palette.accent);
    if(P.vAccent.checked && !can){ P.vAccent.checked = false; if(typeof toast==='function') toast('此图难以提取清晰主题色'); return; }
    BackgroundUI.updateLine(editKey, { autoAccent: !!P.vAccent.checked });
  });
  P.opts.forEach(o => o.addEventListener('click', () => {
    if(o.dataset.custom) return;                 /* “我的图”仅指示，点选走上传按钮 */
    setStatus('');
    BackgroundUI.updateLine(editKey, { source:'builtin', image:o.dataset.img, palette:null, autoAccent:false });
    P.opts.forEach(x => x.classList.toggle('on', x === o));
    syncControls();
  }));
  P.uploadBtn.addEventListener('click', () => P.fileInput.click());
  P.fileInput.addEventListener('change', () => { if(P.fileInput.files && P.fileInput.files[0]) handleFile(P.fileInput.files[0]); });
  P.tabs.forEach(t => t.addEventListener('click', () => selectTab(t.dataset.line)));
  P.reset.addEventListener('click', () => { BackgroundUI.resetLine(editKey); setStatus(''); syncControls(); });
  P.save.addEventListener('click', async () => {
    const ok = await saveConfig();
    if(typeof toast === 'function') toast(ok ? '聊天背景已保存' : '保存失败，请重试');
    if(ok){ snapshot = JSON.parse(JSON.stringify(cfg)); finishClose(true); }
  });
  const cancel = () => finishClose(false);
  P.cancel.addEventListener('click', cancel);
  P.close.addEventListener('click', cancel);
  P.mask.addEventListener('click', cancel);
  escHandler = e => { if(panelOn && e.key === 'Escape'){ e.preventDefault(); e.stopPropagation(); finishClose(false); } };
  window.addEventListener('keydown', escHandler, true);
}

async function openEditor(){
  const ready = panelReady || await injectPanel();
  if(!ready || !P){ if(typeof toast === 'function') toast('聊天背景面板资源未就绪'); return; }
  if(panelOn) return;
  warpOn = await readWarp();
  snapshot = JSON.parse(JSON.stringify(cfg));
  let mode = 'online';
  try{
    const r = (window.Bridge && Bridge.get_ui_mode) ? await Bridge.get_ui_mode() : null;
    mode = (typeof r === 'string') ? r : ((r && r.mode) || 'online');
  }catch(_){ mode = 'online'; }
  let key = modeKey(mode);
  if(key === 'offline' && !warpOn) key = 'online';
  panelOn = true;
  syncTabVisibility(); selectTab(key); syncLockState(); setStatus('');
  P.mask.classList.add('on'); P.pool.classList.add('on');
  startPoll();
}

/* ---------------- 对外 API ---------------- */
const BackgroundUI = {
  async applyMode(mode){
    if(panelOn) return;
    let key = modeKey(mode);
    if(key === 'offline'){
      /* R1：主背景层的线路语义须同时依赖 warp 启用态。这里【现查】而非用启动缓存的 warpOn
         ——否则启动时 warp 关被缓存，之后在界面重开 warp 进穿越会被错误拒绝。
         readWarp() 读不到 / 抛错时返回 true（不误藏），只有明确 false 才回落线上。 */
      const warpOk = await readWarp();
      if(warpOk === false) key = 'online';
    }
    applyLine(key);
    refreshVisibility();
  },
  async reload(){ await loadConfig(); applyLine(curKey); refreshVisibility(); return true; },
  getConfig(){ return JSON.parse(JSON.stringify(cfg)); },
  updateLine(key, patch){
    if(!LINE_KEYS.includes(key) || !patch || typeof patch !== 'object') return false;
    cfg[key] = normalizeLine(Object.assign({}, cfg[key], patch), DEFAULT_IMG[key]);
    const isCur = key === curKey;
    if(isCur){ view = cfg[key]; renderLine(); }
    return isCur;
  },
  async save(){ return saveConfig(); },
  resetLine(key){
    if(!LINE_KEYS.includes(key)) return false;
    cfg[key] = defaultLine(DEFAULT_IMG[key]);
    if(key === curKey){ view = cfg[key]; renderLine(); }
    return true;
  },
  openEditor, closeEditor(saved){ return finishClose(!!saved); },
  isPanelOpen(){ return panelOn; },
  async refreshDeps(){ await checkDeps(); return warpOn; },
  /* 纯函数引擎（供单测/调试；不依赖 DOM）*/
  _engine: { rgbToHsl, hslToRgb, relLum, contrast, analyzePixels, buildOverrideCss, OVERRIDE_ID },
};

registerPlugin({
  id: PLUGIN_ID, label: '聊天背景', title: '聊天背景', btnId: 'hcbackground',
  svg: '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" '
     + 'stroke-linecap="round" stroke-linejoin="round">'
     + '<rect x="3" y="4" width="18" height="16" rx="2.5"/>'
     + '<circle cx="8.6" cy="9.6" r="1.5" fill="currentColor" stroke="none"/>'
     + '<path d="M4.5 17.5 10 11.6l3.1 3.1 2.3-2.6 4.1 5.4"/></svg>',

  async install(){
    window.BackgroundUI = BackgroundUI;
    if(document.getElementById('xc-bg')) return;
    injectCss(); injectBgDom(); liftStacking();
    await loadConfig();
    let mode = 'online';
    try{
      const r = (window.Bridge && Bridge.get_ui_mode) ? await Bridge.get_ui_mode() : null;
      mode = (typeof r === 'string') ? r : ((r && r.mode) || 'online');
    }catch(_){ mode = 'online'; }
    applyLine(modeKey(mode));
    refreshVisibility();
    if(!themeObs){
      try{
        themeObs = new MutationObserver(() => refresh());
        themeObs.observe(document.documentElement, { attributes:true, attributeFilter:['data-theme', 'data-accent'] });
      }catch(_){ themeObs = null; }
    }
    await injectPanel();
    renderHeroBtn('background', this);
    const b = document.getElementById('hcbackground');
    if(b) b.addEventListener('click', () => { closeHero(); openEditor(); });
    try{ console.log('[background] installed（P6 上传+配色） mode=', mode, ' panelReady=', panelReady); }catch(_){}
  },

  unmount(){
    stopPoll();
    if(escHandler){ try{ window.removeEventListener('keydown', escHandler, true); }catch(e){ console.warn('[background] 解绑 keydown 失败：', e); } escHandler = null; }
    if(themeObs){ try{ themeObs.disconnect(); }catch(e){ console.warn('[background] 断开主题观察失败：', e); } themeObs = null; }
    const box = document.getElementById('xbgMount'); if(box) box.remove();
    const msk = document.getElementById('xbgmask'); if(msk) msk.remove();
    const pol = document.getElementById('xbgpool'); if(pol) pol.remove();
    removeOverride();
    if(mount){ mount.remove(); mount = null; }
    imgEl = null; veilEl = null; P = null; panelReady = false; panelBound = false; panelOn = false;
    const c = document.getElementById('backgroundCss'); if(c) c.remove();
    restoreStacking();
    removeHeroBtn('background');
    try{ delete window.BackgroundUI; }catch(_){ window.BackgroundUI = undefined; }
    try{ console.log('[background] unmounted（P6）'); }catch(_){}
  },
});
})();
