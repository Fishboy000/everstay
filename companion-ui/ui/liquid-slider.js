/* 液态滑块增强层（2026-11-09）
 * 只做视觉：轨道填充（scaleX）、滑块（translateX）、数值气泡。
 * 原生 input[type=range] 仍是唯一交互 / 键盘 / 无障碍入口，本模块不改
 * 它的 value / min / max / step，也不改业务侧任何监听。
 *
 * 同步策略：
 *   拖动中（pointerdown→pointerup）挂 .lq-drag ⇒ --lq-dur:0ms，纯跟手；
 *   松手、键盘方向键 ⇒ 移除 .lq-drag，走 CSS 里同一条曲线；
 *   业务侧程序化回填 value（表单加载 / 恢复默认）⇒ 通过数值标签的
 *   MutationObserver 感知，挂 .lq-instant 一次性到位，避免开面板时扫一遍。
 *
 * 气泡显隐：
 *   pointerdown / 键盘方向键 ⇒ 给 .lq 挂 .lq-bubble-on，气泡淡入；
 *   松手 ⇒ 按 CSS 的 --lq-hold（默认 900ms）滞留后淡出；
 *   滞留期间重新按下 ⇒ 清掉计时器重新计。气泡动画走 --lq-fade，
 *   与值的跟随（--lq-dur）分开，拖动中不会把淡入压成 0ms。
 */
(function () {
  'use strict';

  var THUMB = 14;
  var HOLD_FALLBACK = 900;
  var VALUE_KEYS = {
    ArrowLeft: 1, ArrowRight: 1, ArrowUp: 1, ArrowDown: 1,
    Home: 1, End: 1, PageUp: 1, PageDown: 1
  };
  var SEL = '#setpanel input[type=range], #parampool input[type=range], .xbg-row input[type=range]';

  function clamp01(n) { return n < 0 ? 0 : (n > 1 ? 1 : n); }

  function ratio(input) {
    var min = parseFloat(input.min);
    var max = parseFloat(input.max);
    if (!isFinite(min)) min = 0;
    if (!isFinite(max) || max <= min) max = min + 1;
    var v = parseFloat(input.value);
    if (!isFinite(v)) v = min;
    return clamp01((v - min) / (max - min));
  }

  function enhance(input) {
    if (input.dataset.lqReady) return;
    input.dataset.lqReady = '1';

    var wrap = document.createElement('span');
    wrap.className = 'lq';
    input.parentNode.insertBefore(wrap, input);
    wrap.appendChild(input);
    input.classList.add('lq-native');

    var rail = document.createElement('span');
    var fill = document.createElement('span');
    var thumb = document.createElement('span');
    var bubble = document.createElement('span');
    rail.className = 'lq-rail';
    fill.className = 'lq-fill';
    thumb.className = 'lq-thumb';
    bubble.className = 'lq-bubble';
    bubble.setAttribute('aria-hidden', 'true');
    wrap.insertBefore(rail, input);
    wrap.insertBefore(fill, input);
    wrap.insertBefore(thumb, input);
    wrap.insertBefore(bubble, input);

    var valEl = input.dataset.lqVal ? document.getElementById(input.dataset.lqVal) : null;
    var instantRaf = 0;
    var holdTimer = 0;
    var dragging = false;

    function labelText() {
      if (valEl) {
        var t = (valEl.textContent || '').trim();
        if (t) return t;
      }
      return input.value;
    }

    function paint() {
      var p = ratio(input);
      wrap.style.setProperty('--lq-p', p.toFixed(5));
      var txt = labelText();
      if (bubble.textContent !== txt) bubble.textContent = txt;
      input.setAttribute('aria-valuenow', input.value);
      input.setAttribute('aria-valuetext', txt);
    }

    /* 业务侧回填：不播动画，一次性到位 */
    function paintInstant() {
      wrap.classList.add('lq-instant');
      paint();
      cancelAnimationFrame(instantRaf);
      instantRaf = requestAnimationFrame(function () {
        instantRaf = requestAnimationFrame(function () {
          wrap.classList.remove('lq-instant');
        });
      });
    }

    /* 量宽写 --lq-travel。宽度变化（尤其面板 display:none → 显示，量到 0 → 实宽）
       不能让托手跟着滑一段：先挂 .lq-instant 把 --lq-dur 压到 0ms，写完值再撤。
       2026-11-09：修「打开大脑参数面板，滑条的托手会跟着滑一下」——
       travel 从 0px 突变到实宽时，transform 的 190ms 过渡会把托手从最左补间到位。 */
    function measure() {
      var w = wrap.clientWidth;
      var px = Math.max(0, w - THUMB) + 'px';
      if (wrap.style.getPropertyValue('--lq-travel') === px) return;
      wrap.classList.add('lq-instant');
      wrap.style.setProperty('--lq-travel', px);
      cancelAnimationFrame(instantRaf);
      instantRaf = requestAnimationFrame(function () {
        instantRaf = requestAnimationFrame(function () {
          wrap.classList.remove('lq-instant');
        });
      });
    }

    /* 滞留时长只有一个真源：CSS 的 --lq-hold */
    function holdMs() {
      var raw = '';
      try {
        raw = String(getComputedStyle(wrap).getPropertyValue('--lq-hold') || '').trim();
      } catch (_) { raw = ''; }
      var n = parseFloat(raw);
      if (!isFinite(n)) return HOLD_FALLBACK;
      if (/ms$/i.test(raw)) return n;
      if (/s$/i.test(raw)) return n * 1000;
      return HOLD_FALLBACK;
    }

    function showBubble() {
      if (holdTimer) { clearTimeout(holdTimer); holdTimer = 0; }
      wrap.classList.add('lq-bubble-on');
    }

    function scheduleHide() {
      if (holdTimer) clearTimeout(holdTimer);
      holdTimer = setTimeout(function () {
        holdTimer = 0;
        if (!dragging) wrap.classList.remove('lq-bubble-on');
      }, holdMs());
    }

    function endDrag() {
      dragging = false;
      wrap.classList.remove('lq-drag');
      window.removeEventListener('pointerup', endDrag, true);
      window.removeEventListener('pointercancel', endDrag, true);
      scheduleHide();
    }

    input.addEventListener('input', paint);
    input.addEventListener('change', paint);
    input.addEventListener('pointerdown', function (e) {
      if (e.button !== undefined && e.button !== 0) return;  /* 只认主键/触摸 */
      dragging = true;
      showBubble();
      wrap.classList.add('lq-drag');
      window.addEventListener('pointerup', endDrag, true);
      window.addEventListener('pointercancel', endDrag, true);
    });
    input.addEventListener('keydown', function (e) {
      if (!VALUE_KEYS[e.key]) return;
      showBubble();
      scheduleHide();
    });
    input.addEventListener('blur', function () {
      dragging = false;
      wrap.classList.remove('lq-drag');
      scheduleHide();
    });

    if (valEl && window.MutationObserver) {
      new MutationObserver(paintInstant).observe(valEl, {
        subtree: true, childList: true, characterData: true
      });
    }
    if (window.ResizeObserver) {
      new ResizeObserver(measure).observe(wrap);
    } else {
      window.addEventListener('resize', measure);
    }

    measure();
    paint();
    requestAnimationFrame(measure);
  }

  function scan(node) {
    if (!node || node.nodeType !== 1) return;
    if (node.matches && node.matches(SEL)) enhance(node);
    if (node.querySelectorAll) {
      var list = node.querySelectorAll(SEL);
      for (var i = 0; i < list.length; i++) enhance(list[i]);
    }
  }

  scan(document.body);

  /* 背景插件面板是后注入 body 的，这里只扫新增子树，避免每条消息全库重扫 */
  if (window.MutationObserver) {
    new MutationObserver(function (muts) {
      for (var i = 0; i < muts.length; i++) {
        var added = muts[i].addedNodes;
        for (var j = 0; j < added.length; j++) scan(added[j]);
      }
    }).observe(document.body, { childList: true, subtree: true });
  }
})();
