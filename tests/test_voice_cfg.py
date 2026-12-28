# -*- coding: utf-8 -*-
"""临时副本测试：voice.emotion_judge 配置透传 + brain.judge_emotion/emotion_fallback_anchor 行为。"""
import json, shutil, sys, tempfile, time
from pathlib import Path

SRC = Path(__file__).resolve().parents[1]


class _FakeResp:
    def __init__(self, payload):
        self._raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")

    def read(self):
        return self._raw

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def main():
    tmp = Path(tempfile.mkdtemp(prefix="voice_cfg_"))
    try:
        api = tmp / "api_brain"
        shutil.copytree(SRC / "api_brain", api,
                        ignore=shutil.ignore_patterns("brain.log*", "*.log", "__pycache__",
                                                      ".brain_status.json", "brain.pid",
                                                      "brain_config.json", "world.json"))
        sys.path.insert(0, str(api))
        import voice
        import brain

        # ① 默认配置：emotion_judge 缺省启用、5s、兜底「平淡」
        vc = voice.voice_gate_cfg({"voice": {"enabled": True}})
        assert vc["emotion_judge"] == {"enabled": True, "timeout_seconds": 5.0,
                                       "fallback_anchor": "平淡"}, vc["emotion_judge"]
        print("[1] 默认 emotion_judge 归一 OK")

        # ② 自定义配置透传 + 非法值回落
        cfg = {"voice": {"enabled": True, "emotion_judge": {
            "enabled": False, "timeout_seconds": "7.5", "fallback_anchor": "劳累"}}}
        vc = voice.voice_gate_cfg(cfg)
        assert vc["emotion_judge"] == {"enabled": False, "timeout_seconds": 7.5,
                                       "fallback_anchor": "劳累"}, vc["emotion_judge"]
        assert brain.emotion_fallback_anchor(cfg) == "劳累"
        for bad in ({"emotion_judge": "not-a-dict"},
                    {"emotion_judge": {"timeout_seconds": "abc", "fallback_anchor": "不存在的词"}},
                    {"emotion_judge": {"timeout_seconds": -3}}):
            c2 = {"voice": {"enabled": True, **bad}}
            vc2 = voice.voice_gate_cfg(c2)
            assert vc2["emotion_judge"]["timeout_seconds"] == 5.0, (bad, vc2["emotion_judge"])
            assert vc2["emotion_judge"]["enabled"] is True
            assert brain.emotion_fallback_anchor(c2) == "平淡"
        print("[2] 自定义 emotion_judge 透传 / 非法值回落 OK")

        # ③ enabled=false：绝不发网络请求，直接返回 None（调用方回落自定义兜底）
        provider = {"base_url": "http://127.0.0.1:1/v1", "model": "mock", "api_key": "k"}
        called = []
        orig = brain._https_urlopen
        brain._https_urlopen = lambda *a, **k: called.append(1) or (_ for _ in ()).throw(AssertionError("不应调用"))
        t0 = time.time()
        r = brain.judge_emotion(cfg, provider, "对方上句", "本轮回复")
        assert r is None and not called and time.time() - t0 < 1.0, (r, called)
        print("[3] enabled=false 短路 OK")

        # ④ enabled=true：timeout 用配置值；返回白名单内情绪；越界返回 None
        captured = {}

        def fake_urlopen(url, headers, data, timeout, host=None):
            captured["timeout"] = timeout
            if captured.get("payload") == "bad":
                return _FakeResp({"choices": [{"message": {"content": '{"emotion":"疲惫"}'}}]})
            return _FakeResp({"choices": [{"message": {"content": '{"emotion":"撒娇"}'}}]})

        brain._https_urlopen = fake_urlopen
        on_cfg = {"voice": {"enabled": True, "emotion_judge": {
            "enabled": True, "timeout_seconds": 9.5, "fallback_anchor": "开心"}}}
        r = brain.judge_emotion(on_cfg, provider, "对方上句", "本轮回复")
        assert r == "撒娇", r
        assert captured["timeout"] == 9.5, captured
        captured["payload"] = "bad"
        r2 = brain.judge_emotion(on_cfg, provider, "对方上句", "本轮回复")
        assert r2 is None, r2
        assert brain.emotion_fallback_anchor(on_cfg) == "开心"
        print("[4] enabled=true 用配置超时并校验白名单 / 失败回落自定义锚点 OK")

        # ⑤ 异常路径：网络抛错 → judge_emotion 返回 None，不向外抛
        def boom(*a, **k):
            raise RuntimeError("network down")
        brain._https_urlopen = boom
        r3 = brain.judge_emotion(on_cfg, provider, "上句", "回复")
        assert r3 is None, r3
        brain._https_urlopen = orig
        print("[5] 网络异常静默返回 None OK")
        print("ALL_VOICE_CFG_TESTS_PASSED")
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    main()
