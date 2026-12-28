/* ============================================================
 * 界面动效层（2026-11-09 · 界面动效 demo 落地）
 * ------------------------------------------------------------
 * 效果 A：按压回弹
 *   按下   scale 1 → 0.96                          70ms  跟手（必须短：真人只按 40–60ms）
 *   松手   scale 0.96 → 1.018 → 0.994 → 1.005 → 1  480ms  四段弹簧
 *          （offset 0 / .28 / .60 / .83 / 1，峰值约 141ms 才到顶）
 *   滚动容器内过冲收小到 1.006（否则父级 overflow 另一轴被算成 auto，会裁边/出横条）
 *   ⇒ 全部数字都在下面的 TUNE 里，调节手感只改 TUNE。
 *   ⚠ 别只调 releaseMs 就想改快慢：实测短按 45ms 下 pressMs 70 vs 110 仅差
 *     0.007 scale（32px 图标上 <0.3px），肉眼不可分辨；决定手感的是 peakAt
 *     这类关键帧分布，以及后半段有没有可见运动。
 *
 * 效果 B：面板唤出过渡（8 个面板）
 *   打开   面板上浮 12px + 淡入        230ms（被关闭动画打断后重开 180ms，反向接上）
 *   关闭   面板下沉 6px + 淡出         150ms
 *   遮罩   淡入 220ms / 淡出 140ms
 *   同帧连招（closeHero(); openX();）时面板推迟 120ms 起步，避免两条运动打架
 *
 * 硬约束（对应交办单「五个必须避开的坑」）：
 *   1) 面板靠 transform:translate(-50%,-50%) 居中 ⇒ 这里只动**独立的 translate / scale
 *      属性**，全文件不出现 transform，绝不把缩放写进 transform（否则面板飞到右下角）；
 *   2) 现有过渡若写成全属性简写（transition:.16s 这类），加 scale 后会被它顺手接管，
 *      所以 ui/style.css 里对应控件的过渡项已显式改写，不在此处追加；
 *   3) 大内容面板只位移不缩放（防内部液态滑块"呼吸"、文字先糊后清）。
 *
 * 不依赖 pywebview 桥、不依赖插件加载顺序：全部走 document 级事件委托 + 选择器。
 * ============================================================ */
(function () {
  'use strict';

  /* 2026-12-28：系统开启「减弱动效」时整层跳过按压弹簧/过冲动画 */
  try {
    if (window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches) return;
  } catch (_) {}

  /* ============================================================
   * 手感参数（要调只改这里，别进函数体）
   * ------------------------------------------------------------
   * pressMs      按下 1 → 0.96 的时长。**短按可见性由它决定**：
   *              真人点一下只按 40–60ms 就抬手，pressMs 一旦超过这个数，
   *              动画还没走到底就被松手打断，视觉上等于"没反应"。
   *              70 是实测能"按住即到位"的上限；120 以上短按会像没动。
   * releaseMs    松手回弹总时长，由下面 peakAt/dipAt/reboundAt 按比例切分四段。
   *              480 舒展 / 600 以上开始发滞；调大它现在确实有效（四段已填满时长）。
   *              ⚠ 它和 pressMs 是两件事：按下要快（才看得见），回弹要慢（才不突兀）。
   * pressTo      按下终值。0.96 是"明确按下"，0.97 更含蓄。
   * over         普通容器过冲峰值。超过 1.03 在窄容器里容易被邻居看见。
   * overScroll   滚动容器内过冲峰值。超过 1.01 会被父级 overflow 裁边 / 出横条。
   * ============================================================ */
  var TUNE = {
    pressMs: 70,
    releaseMs: 480,
    pressTo: '0.96',
    over: '1.018',
    overScroll: '1.006',
    /* 回弹的运动分布：峰值出现在总时长的百分之几。
       ⚠ 这一项比 releaseMs 更决定"手感快慢"——
         原先只有两段（0.96 → 过冲 → 1），峰值 68ms 就到顶，480ms 里后 410ms
         只在收敛 1.8%，肉眼看不见，所以单纯加长 releaseMs 感觉不出变化。
         改 0.28 后峰值延到约 134ms，"弹出去"这个动作本身慢了一倍。 */
    peakAt: 0.28,
    /* 二次微弹：让后半段也有可见运动，而不是一路慢收敛 */
    dipAt: 0.60,
    dipTo: '0.994',
    reboundAt: 0.83,
    reboundTo: '1.005'
  };

  function safeAnim(el, kf, opt) {
    if (!el || !el.animate) return null;
    try { return el.animate(kf, opt); } catch (_) { return null; }
  }
  function cancel(a) {
    if (a) { try { a.cancel(); } catch (_) {} }
  }

  /* ============================================================
   * A. 按压回弹：10 组选择器 / 约 40 个控件
   * ============================================================ */
  var PRESS_SEL = [
    '#top .ibtn',             /* 顶栏图标：参数 / 设置 / 搜索 / 最小化 / 关闭（含插件注入的 #bphone） */
    '#ttava',                 /* 顶栏头像按钮 */
    '#herocard .hc-close',    /* 人物卡 ✕ */
    '#herocard .hc-mem',      /* 人物卡功能按钮 5 个（穿越/背景/QQ/手机/记忆，插件动态注入 #hcbtns） */
    '.mp-head .hc-close',     /* 各面板标题栏 ✕ */
    '#phonefloat .hc-close',  /* 小手机浮层 ✕ */
    /* 设置面板全部按钮：导航 8 项 + 关闭/返回 + 子页里 24 个（.tbtn 分段选择、.cbtn 色块、
       .sbtn 试听/恢复默认/清空、.ibtn 字号 A-/A+）。用 button 一把覆盖，将来加按钮不用再改这里。 */
    '#setpanel button',
    '#send',                  /* 发送按钮 */
    '#facepanel .fc'          /* 表情格（最近使用 + 主网格） */
  ].join(',');

  var pressAnim = new WeakMap();
  var pressedEl = null;

  /* 祖先里有没有"真的在滚动"的容器：是则松手过冲要收小，否则被裁 */
  function inScrollBox(el) {
    var p = el.parentElement;
    while (p && p !== document.body && p !== document.documentElement) {
      var cs = getComputedStyle(p);
      if ((cs.overflowY === 'auto' || cs.overflowY === 'scroll') &&
          p.scrollHeight > p.clientHeight + 1) return true;
      p = p.parentElement;
    }
    return false;
  }

  /* 同一个元素同时只许有一条 scale 动画：
     按下和松手**都**要存进 pressAnim，否则"松手 480ms 回弹还没跑完就又按下"时会两条叠着跑
     （两条都动 scale，后启动的赢，但前一条继续跑到结束，末尾那一帧会闪）。 */
  function runScale(el, kf, opt) {
    cancel(pressAnim.get(el));
    pressAnim.set(el, safeAnim(el, kf, opt));
  }

  function startPress(el) {
    runScale(el, [{ scale: '1' }, { scale: TUNE.pressTo }], {
      duration: TUNE.pressMs,
      easing: 'cubic-bezier(.3,.85,.35,1)',
      fill: 'forwards'
    });
  }

  function endPress(el) {
    if (!el) return;
    var over = inScrollBox(el) ? TUNE.overScroll : TUNE.over;
    /* 用 offset 显式分配这段时长，而不是靠 easing 把它压到前 15% 走完。
       四段：弹出 → 回落微陷 → 二次微弹 → 归位，全程有运动。 */
    runScale(el, [
      { scale: TUNE.pressTo,  offset: 0 },
      { scale: over,          offset: TUNE.peakAt },
      { scale: TUNE.dipTo,    offset: TUNE.dipAt },
      { scale: TUNE.reboundTo, offset: TUNE.reboundAt },
      { scale: '1',           offset: 1 }
    ], {
      duration: TUNE.releaseMs,
      easing: 'linear'
    });
  }

  document.addEventListener('pointerdown', function (e) {
    if (e.pointerType === 'mouse' && e.button !== 0) return;
    var t = e.target;
    if (!t || !t.closest) return;
    var el = t.closest(PRESS_SEL);
    if (!el || el.disabled) return;
    if (pressedEl && pressedEl !== el) { endPress(pressedEl); pressedEl = null; }
    if (pressedEl === el) return;
    pressedEl = el;
    startPress(el);
  }, true);

  function releaseAll() {
    if (!pressedEl) return;
    endPress(pressedEl);
    pressedEl = null;
  }
  window.addEventListener('pointerup', releaseAll, true);
  window.addEventListener('pointercancel', releaseAll, true);
  window.addEventListener('blur', releaseAll, true);

  /* ============================================================
   * B. 面板唤出过渡：遮罩淡入 + 面板上浮 12px + 淡入
   * ============================================================ */
  var PANELS = [
    /* 设置面板是右上角浮层（position:absolute，无遮罩，display 为 block） */
    { sel: '#setpanel',    mask: null,           scale: false, display: 'block' },
    { sel: '#parampool',   mask: '#parammask',   scale: false }, /* 大内容 + 滑块：只位移 */
    { sel: '#mempool',     mask: '#memmask',     scale: false },
    { sel: '#warppool',    mask: '#warpmask',    scale: true  }, /* 小面板：轻微缩放 */
    { sel: '#qqpool',      mask: '#qqmask',      scale: false }, /* 含二维码：不缩放 */
    { sel: '#phonepool',   mask: '#phonemask',   scale: true  },
    { sel: '#xbgpool',     mask: '#xbgmask',     scale: false }, /* 含滑块：不缩放，避免滑块"呼吸" */
  ];

  /* 人物卡滑出与新面板弹出同帧（插件里 closeHero(); openX(); 的连招），
     两条运动叠在一起会互相打架 ⇒ 面板这边推迟 120ms 起步，不去改插件侧的调用点。 */
  var HERO_STAGGER = 120;
  var heroClosedAt = 0;

  (function watchHero() {
    var hero = document.getElementById('herocard');
    if (!hero || !window.MutationObserver) return;
    new MutationObserver(function () {
      if (!hero.classList.contains('on')) heroClosedAt = performance.now();
    }).observe(hero, { attributes: true, attributeFilter: ['class'] });
  })();

  function staggerDelay() {
    if (!heroClosedAt) return 0;
    var dt = performance.now() - heroClosedAt;
    return dt < HERO_STAGGER ? Math.round(HERO_STAGGER - dt) : 0;
  }

  function readNow(el) {
    var cs = getComputedStyle(el);
    return {
      opacity: cs.opacity,
      translate: (cs.translate && cs.translate !== 'none') ? cs.translate : '0px 0px',
      scale: (cs.scale && cs.scale !== 'none') ? cs.scale : '1'
    };
  }

  function openPanel(el, st) {
    var interrupted = !!(st.closeAnim || st.maskAnim);
    var from = interrupted ? readNow(el) : { opacity: '0', translate: '0px 12px', scale: '0.985' };

    cancel(st.openAnim);  st.openAnim = null;
    cancel(st.closeAnim); st.closeAnim = null;
    cancel(st.maskAnim);  st.maskAnim = null;

    var cs = getComputedStyle(el);
    if (cs.display && cs.display !== 'none') st.display = cs.display;

    /* 只有"全新打开"才错帧；从关闭动画里反向接上要立刻动，否则看得出卡顿 */
    var delay = interrupted ? 0 : staggerDelay();

    var kf = st.scale
      ? [{ opacity: from.opacity, translate: from.translate, scale: from.scale },
         { opacity: '1', translate: '0px 0px', scale: '1' }]
      : [{ opacity: from.opacity, translate: from.translate },
         { opacity: '1', translate: '0px 0px' }];

    var opt = { duration: interrupted ? 180 : 230, easing: 'cubic-bezier(.2,.8,.25,1)' };
    if (delay) { opt.delay = delay; opt.fill = 'both'; }  /* 推迟期间先压住首帧，不闪一帧实心面板 */

    var a = safeAnim(el, kf, opt);
    st.openAnim = a;
    if (a) {
      a.onfinish = function () {
        if (st.openAnim !== a) return;
        st.openAnim = null;
        if (delay) cancel(a);   /* 撤掉 fill:both，把值交回 CSS（终帧与 CSS 底值一致，不跳） */
        el.style.display = '';
        el.style.pointerEvents = '';
      };
    }

    var mask = st.maskSel ? document.querySelector(st.maskSel) : null;
    if (mask) {
      mask.style.transition = 'none';
      mask.style.visibility = 'visible';
      var mopt = { duration: 220, easing: 'cubic-bezier(.2,.8,.25,1)' };
      if (delay) { mopt.delay = delay; mopt.fill = 'both'; }
      var ma = safeAnim(mask, [{ opacity: '0' }, { opacity: '1' }], mopt);
      st.maskAnim = ma;
      if (ma) {
        ma.onfinish = function () {
          if (st.maskAnim !== ma) return;
          st.maskAnim = null;
          if (delay) cancel(ma);
          mask.style.transition = '';
          mask.style.visibility = '';
        };
      }
    }
  }

  function closePanel(el, st) {
    /* 先读当前值再撤动画：若面板还在错帧的 120ms 里（此刻是被压住的首帧），
       从当前值接着淡出，不会先闪一帧实心面板 */
    var from = readNow(el);
    cancel(st.openAnim); st.openAnim = null;

    el.style.display = st.display || 'flex';
    el.style.pointerEvents = 'none';

    var kf = st.scale
      ? [{ opacity: from.opacity, translate: from.translate, scale: from.scale },
         { opacity: '0', translate: '0px 6px', scale: '1' }]
      : [{ opacity: from.opacity, translate: from.translate },
         { opacity: '0', translate: '0px 6px' }];

    var a = safeAnim(el, kf, { duration: 150, easing: 'cubic-bezier(.4,0,1,1)' });
    st.closeAnim = a;
    if (a) {
      a.onfinish = function () {
        if (st.closeAnim !== a) return;
        st.closeAnim = null;
        if (el.classList.contains('on')) return;   /* 中途又被打开：交给 openPanel 收尾 */
        el.style.display = '';
        el.style.pointerEvents = '';
      };
    } else {
      el.style.display = '';
      el.style.pointerEvents = '';
    }

    var mask = st.maskSel ? document.querySelector(st.maskSel) : null;
    if (mask) {
      var cur = getComputedStyle(mask).opacity;
      mask.style.transition = 'none';
      mask.style.visibility = 'visible';
      var ma = safeAnim(mask, [{ opacity: cur }, { opacity: '0' }], {
        duration: 140, easing: 'cubic-bezier(.4,0,1,1)'
      });
      st.maskAnim = ma;
      if (ma) {
        ma.onfinish = function () {
          if (st.maskAnim !== ma) return;
          st.maskAnim = null;
          mask.style.transition = '';
          mask.style.visibility = '';
        };
      } else {
        mask.style.transition = '';
        mask.style.visibility = '';
      }
    }
  }

  function tick(el, st) {
    var on = el.classList.contains('on');
    if (on === st.wasOn) return;
    st.wasOn = on;
    if (on) openPanel(el, st);
    else closePanel(el, st);
  }

  /* 面板分散在 index.html 与 6 个插件 HTML 里，插件关掉再打开会重建元素，
     所以挂载器常驻：每次 DOM 变动只做几次 isConnected 检查，命中新元素才重挂。 */
  function bindPanel(p, el) {
    if (p.__obs) { try { p.__obs.disconnect(); } catch (_) {} }
    var st = {
      maskSel: p.mask,
      scale: !!p.scale,
      display: p.display || 'flex',
      wasOn: el.classList.contains('on'),
      openAnim: null,
      closeAnim: null,
      maskAnim: null
    };
    p.__el = el;
    p.__obs = new MutationObserver(function () { tick(el, st); });
    p.__obs.observe(el, { attributes: true, attributeFilter: ['class'] });
  }

  function attachPanels() {
    for (var i = 0; i < PANELS.length; i++) {
      var p = PANELS[i];
      if (p.__el && p.__el.isConnected) continue;
      var el = document.querySelector(p.sel);
      if (!el) continue;
      bindPanel(p, el);
    }
  }

  var attachQueued = false;
  function scheduleAttach() {
    if (attachQueued) return;
    attachQueued = true;
    Promise.resolve().then(function () {
      attachQueued = false;
      attachPanels();
    });
  }

  if (window.MutationObserver && document.body) {
    new MutationObserver(scheduleAttach)
      .observe(document.body, { childList: true, subtree: true });
  }
  attachPanels();
})();
