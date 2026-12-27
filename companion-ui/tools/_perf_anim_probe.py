# -*- coding: utf-8 -*-
"""动画抑制方案验证：no-anim 摘除后会不会重播？.row.live 方案是否更稳？

复用 _perf_browser.py 的 CDP 框架与 mock 桥，只跑一段判定脚本。
零副作用。
"""
import importlib.util, json, time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
spec = importlib.util.spec_from_file_location("pb", str(ROOT / "tools" / "_perf_browser.py"))
pb = importlib.util.module_from_spec(spec)
spec.loader.exec_module(pb)

CHECK = r"""
(async () => {
  const R = {};
  const mk = window.__PERF_MK;
  const make = n => { const a=[]; for(let i=1;i<=n;i++) a.push(mk(i)); return a; };
  const feed = document.getElementById('feed');
  const wait = ms => new Promise(r => setTimeout(r, ms));
  const raf2 = () => new Promise(r => requestAnimationFrame(() => requestAnimationFrame(r)));

  // 基线：不做任何处理
  renderItems(make(160));
  await wait(30);
  R.raw_anims = document.getAnimations().length;
  R.raw_rows = document.querySelectorAll('#feed .row').length;

  // 方案 A：渲染期间加 .no-anim，双 rAF 后摘掉
  const st = document.createElement('style');
  st.id = 'probe-anim-css';
  st.textContent = '#feed.no-anim .row{animation:none !important}';
  document.head.appendChild(st);
  feed.classList.add('no-anim');
  renderItems(make(160));
  await raf2();
  feed.classList.remove('no-anim');
  await wait(40);
  const listA = document.getAnimations().filter(a => a.animationName === 'fade');
  R.A_fade_count = listA.length;
  R.A_fade_playStates = listA.reduce((m, a) => { m[a.playState] = (m[a.playState] || 0) + 1; return m; }, {});
  R.A_fade_currentTime_sorted_sample = listA.map(a => Math.round(a.currentTime || 0)).sort((x, y) => x - y).slice(0, 6);
  R.A_fade_finished_at_280 = listA.filter(a => (a.currentTime || 0) >= 279).length;

  // 方案 A 的时序细节：单 rAF 摘 vs 双 rAF 摘
  feed.classList.add('no-anim');
  renderItems(make(160));
  await new Promise(r => requestAnimationFrame(r));
  feed.classList.remove('no-anim');
  await wait(40);
  R.A_single_raf_anims = document.getAnimations().length;

  st.remove();
  await wait(400);   // 让残留动画跑完

  // 方案 B：.row 不全局播，只有 .row.live 播
  const st2 = document.createElement('style');
  st2.textContent = '#feed .row{animation:none !important} #feed .row.live{animation:fade .28s ease both !important}';
  document.head.appendChild(st2);
  renderItems(make(160));
  await wait(30);
  R.B_render_anims = document.getAnimations().length;
  // 单条追加 + 加 live
  const el0 = feed.lastElementChild;
  appendItem(mk(777));
  const el1 = feed.lastElementChild;
  el1.classList.add('live');
  await wait(20);
  R.B_append_live_anims = document.getAnimations().length;
  R.B_appended_has_live = el1.classList.contains('live');
  st2.remove();

  R.feed_has_noanim_class = feed.classList.contains('no-anim');
  return JSON.stringify(R);
})()
"""


def main():
    pb.serve()
    edge = pb.launch_edge()
    try:
        ws = pb.new_target("about:blank")
        c = pb.CDP(ws)
        c.send("Page.enable")
        c.send("Runtime.enable")
        c.send("Page.addScriptToEvaluateOnNewDocument", {"source": pb.MOCK})
        c.send("Page.navigate", {"url": (pb.UI / "index.html").as_uri()})
        for _ in range(120):
            time.sleep(0.25)
            try:
                if c.eval("document.readyState", await_promise=False) == "complete":
                    break
            except Exception:
                pass
        time.sleep(1.2)
        # 若上次探针留下的插件异常无所谓，只看动画
        print(json.dumps(json.loads(c.eval(CHECK)), ensure_ascii=False, indent=2))
        c.close()
    finally:
        try:
            edge.terminate(); edge.wait(timeout=8)
        except Exception:
            try: edge.kill()
            except Exception: pass
        import shutil
        shutil.rmtree(pb.PROFILE, ignore_errors=True)


if __name__ == "__main__":
    main()
