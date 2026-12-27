# -*- coding: utf-8 -*-
"""记忆召回混合升级：BM25 正文检索 + 本地向量（可选）+ 现有关键词通道 + 锚词直通。

两档自动切换：
  - **Phase2 混合档**（优先）：numpy + fastembed(onnxruntime) 可用、模型存在时，
    文档按标题+句子切成 ≤60 字块，查询取块级最大余弦；结合 BM25 / 旧词表强命中。
  - **Phase1 零依赖档**（自动降级）：向量依赖缺失/加载失败时，只用 BM25 + 旧词表 + 锚词。
  - 两档都失败/关闭：memory_network 回退到旧词表逻辑（OPT["hybrid"]=False 可强制关闭）。

设计来源：`工程文档/记忆设计/召回优化实验-20261225/`（170 条快照：金标 detail/exact 100%、
paraphrase 100%、盲测 paraphrase 96.7%、负例 0；真实 120 条回放平均 0.57 条/句）。
本模块不修改任何记忆数据；只写一个可再生的向量缓存 `memories/hybrid_chunks.npz`。
"""
import hashlib
import logging
import math
import re
import threading
from pathlib import Path
from xlib.instance_lexicon import load_lexicon

_LEX = load_lexicon()
from collections import Counter

log = logging.getLogger(__name__)

# 与 memory_network.ANCHOR_WORDS 保持一致（单独写一份，避免循环 import）
ANCHOR_WORDS = set(_LEX.get("anchor_words") or ("看云", "旧书市", "水库"))

# ---- 参数（实验结果见实验目录 results/best_params.json） ----
BM25_K1 = 1.5
BM25_B = 0.75
# Phase2（有向量）
TD, TB_DENSE = 0.74, 4.0
TD2, TB2 = 0.66, 12.0
TD3, TB3 = 0.70, 14.0
TB = 18.0
TBR = 0.45
# Phase1（无向量）
L_BM25_ADMIT = 20.0
L_BM25_NORM = 0.90
L_BM25_COV = 0.25

SHORT_QUERY_LEN = 4      # ≤4 字算短查询，只取 1 条
CAP_SHORT = 1
CAP_LONG = 3

_ASCII_RE = re.compile(r"[a-z0-9]+")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]+")
_SPLIT_RE = re.compile(r"[。！？；\n]+")
_SUB_SPLIT_RE = re.compile(r"[，,、—]+")

MODEL_NAME = "BAAI/bge-small-zh-v1.5"
MODEL_CACHE_DIR = str(Path(__file__).resolve().parent / "models")
CHUNK_CACHE = Path(__file__).resolve().parent / "memories" / "hybrid_chunks.npz"

# 延迟加载依赖（缺依赖时零成本自动降级）
_DEPS = {"tried": False, "np": None, "TextEmbedding": None}
_DEPS_LOCK = threading.Lock()


def _load_deps():
    if _DEPS["tried"]:
        return _DEPS["np"], _DEPS["TextEmbedding"]
    with _DEPS_LOCK:
        if _DEPS["tried"]:
            return _DEPS["np"], _DEPS["TextEmbedding"]
        try:
            import numpy as np
            _DEPS["np"] = np
        except Exception:
            _DEPS["np"] = None
        try:
            from fastembed import TextEmbedding
            _DEPS["TextEmbedding"] = TextEmbedding
        except Exception:
            _DEPS["TextEmbedding"] = None
        _DEPS["tried"] = True
    return _DEPS["np"], _DEPS["TextEmbedding"]


def _norm(text):
    return str(text or "").lower()


def lex_tokens(text):
    """中文按字符二元组切，英文/数字按词；单字兜底用单字。"""
    t = _norm(text)
    toks = []
    for w in _ASCII_RE.findall(t):
        if len(w) >= 2 or not w.isdigit():
            toks.append(w)
    for chunk in _CJK_RE.findall(t):
        if len(chunk) == 1:
            toks.append(chunk)
        else:
            toks.extend(chunk[i:i + 2] for i in range(len(chunk) - 1))
    return toks


def memory_doc_text(m):
    """BM25 文本：标题×2 + 笔记正文 + 词表补充。"""
    parts = [str(m.get("title") or ""), str(m.get("title") or ""), str(m.get("note") or "")]
    extras = []
    for f in ("keys", "tags", "anchors", "places", "objects", "actions", "cues"):
        for w in (m.get(f) or []):
            if w:
                extras.append(str(w))
    if extras:
        parts.append(" ".join(extras))
    return " ".join(p for p in parts if p)


def memory_chunks(m):
    """向量分块：标题单独一块 + note 按句/逗号切成 ≤60 字的块（长句在逗号处再切）。"""
    title = str(m.get("title") or "").strip()
    note = str(m.get("note") or "").strip()
    out = []
    if title:
        out.append(("title", title))
    for s in [x.strip() for x in _SPLIT_RE.split(note) if x.strip()]:
        if len(s) <= 60:
            out.append(("chunk", s))
        else:
            buf = ""
            for x in [y.strip() for y in _SUB_SPLIT_RE.split(s) if y.strip()]:
                if len(buf) + len(x) <= 60:
                    buf += x
                else:
                    if buf:
                        out.append(("chunk", buf))
                    buf = x
            if buf:
                out.append(("chunk", buf))
    if not out:
        out.append(("chunk", note or title))
    return out


class BM25:
    """纯 Python BM25（字符二元组中文分词）。170 条库全量打分 <1ms。"""

    def __init__(self, docs, k1=BM25_K1, b=BM25_B):
        self.k1, self.b = k1, b
        self.tf = {d: Counter(toks) for d, toks in docs.items()}
        self.dl = {d: len(toks) for d, toks in docs.items()}
        self.N = len(docs)
        self.avgdl = sum(self.dl.values()) / max(1, self.N)
        df = Counter()
        for c in self.tf.values():
            for w in c:
                df[w] += 1
        self.df = df
        self.idf = {w: math.log(1 + (self.N - n + 0.5) / (n + 0.5)) for w, n in df.items()}

    def score(self, query):
        q = lex_tokens(query)
        out = {}
        if not q or not self.tf:
            return out
        for d, c in self.tf.items():
            s = 0.0
            dl = self.dl[d]
            denom_base = self.k1 * (1 - self.b + self.b * dl / max(1e-9, self.avgdl))
            for w in q:
                f = c.get(w, 0)
                if f <= 0:
                    continue
                idf = self.idf.get(w, 0.0)
                s += idf * f * (self.k1 + 1) / (f + denom_base)
            if s > 0:
                out[d] = round(s, 4)
        return out


class HybridRecall:
    """把「旧词表分数」和「BM25 正文分（+可选向量语义分）」融合成确定性的候选排序。"""

    def __init__(self, memories, dense=True):
        self.by_id = {m["id"]: m for m in memories if isinstance(m, dict) and m.get("id")}
        docs = {mid: lex_tokens(memory_doc_text(m)) for mid, m in self.by_id.items()}
        self.bm25 = BM25(docs)
        self.event_keys = {mid: str(m.get("event_key") or "").strip() for mid, m in self.by_id.items()}
        self.importance = {mid: (1.0 if str(m.get("kind") or "") in ("milestone", "shared", "fact") else 0.0)
                           for mid, m in self.by_id.items()}
        self._dense_wanted = bool(dense)
        self._dense_ready = False
        self._dense_failed = False
        self._dense_error = ""
        self._model = None
        self._chunk_embs = None
        self._chunk_owners = None
        self._dense_lock = threading.Lock()

    # ---------------- Dense（可选） ----------------
    def _ensure_dense(self):
        if not self._dense_wanted or self._dense_ready or self._dense_failed:
            return self._dense_ready
        with self._dense_lock:
            if self._dense_ready or self._dense_failed:
                return self._dense_ready
            try:
                np, TextEmbedding = _load_deps()
                if np is None or TextEmbedding is None:
                    raise RuntimeError("numpy/fastembed 不可用")
                chunks, owners, keys = [], [], []
                for mid, m in self.by_id.items():
                    for kind, text in memory_chunks(m):
                        chunks.append(text)
                        owners.append(mid + "|" + kind)
                        keys.append(hashlib.sha1(text.encode("utf-8")).hexdigest())
                if not chunks:
                    self._dense_failed = True
                    return False
                cache = {}
                if CHUNK_CACHE.exists():
                    try:
                        z = np.load(CHUNK_CACHE, allow_pickle=False)
                        for k, v in zip(z["keys"], z["embs"]):
                            cache[str(k)] = np.asarray(v, dtype=np.float32)
                    except Exception as e:
                        log.warning(f"[记忆网络·混合] 向量缓存读取失败，将重建: {e}")
                missing = {}
                for text, key in zip(chunks, keys):
                    if key not in cache and key not in missing:
                        missing[key] = text
                if missing:
                    if self._model is None:
                        self._model = TextEmbedding(MODEL_NAME, cache_dir=MODEL_CACHE_DIR)
                    vecs = list(self._model.embed(list(missing.values())))
                    for (key, _), v in zip(missing.items(), vecs):
                        cache[key] = np.asarray(v, dtype=np.float32)
                    try:
                        CHUNK_CACHE.parent.mkdir(parents=True, exist_ok=True)
                        # 只落盘当前在用的块向量（避免缓存无限增长）
                        uniq_keys = list(dict.fromkeys(keys))
                        np.savez(
                            CHUNK_CACHE,
                            keys=np.array(uniq_keys, dtype="U40"),
                            embs=np.stack([cache[k] for k in uniq_keys]).astype(np.float32),
                        )
                    except Exception as e:
                        log.warning(f"[记忆网络·混合] 向量缓存写入失败（不影响召回）: {e}")
                embs = np.stack([cache[k] for k in keys]).astype(np.float32)
                norms = np.linalg.norm(embs, axis=1, keepdims=True)
                norms[norms == 0] = 1.0
                self._chunk_embs = embs / norms
                self._chunk_owners = owners
                self._dense_ready = True
            except Exception as e:
                self._dense_failed = True
                self._dense_error = f"{type(e).__name__}: {e}"
                log.warning(f"[记忆网络·混合] 向量通道不可用，降级 Phase1 词法混合: {e}")
        return self._dense_ready

    def _dense_scores(self, query):
        try:
            np, _ = _load_deps()
            if self._model is None:
                self._model = _load_deps()[1](MODEL_NAME, cache_dir=MODEL_CACHE_DIR)
            qv = np.asarray(list(self._model.embed([str(query)]))[0], dtype=np.float32)
            n = float(np.linalg.norm(qv))
            if n <= 0:
                return {}
            qv = qv / n
            sims = self._chunk_embs @ qv
            best = {}
            for owner, sim in zip(self._chunk_owners, sims):
                mid, kind = owner.rsplit("|", 1)
                val = float(sim) + (0.02 if kind == "title" else 0.0)
                if val > best.get(mid, -2.0):
                    best[mid] = val
            return best
        except Exception as e:
            log.warning(f"[记忆网络·混合] 向量打分失败，本轮降级 Phase1: {e}")
            self._dense_ready = False
            self._dense_failed = True
            return {}

    # ---------------- 打分/选择 ----------------
    def _anchor_hit(self, m, anchors_in_q):
        if not anchors_in_q:
            return ""
        terms = set(str(x) for x in (list(m.get("keys") or []) + list(m.get("tags") or [])
                                     + list(m.get("anchors") or [])) if x)
        for aw in anchors_in_q:
            if aw in terms:
                return aw
        return ""

    def evaluate(self, query, kw_scores=None, kw_strong=None, eligible_ids=None):
        q = str(query or "").strip()
        out = {"ordered": [], "cap": CAP_LONG, "anchors": [], "bm25_top": [], "mode": "lexical_bm25_phase1", "dense_error": ""}
        if not q or not self.by_id:
            return out
        kw_scores = kw_scores or {}
        kw_strong = set(kw_strong or ())
        pool = set(eligible_ids) if eligible_ids is not None else set(self.by_id)
        anchors_in_q = [aw for aw in ANCHOR_WORDS if aw in q]
        out["anchors"] = anchors_in_q
        out["cap"] = CAP_SHORT if len(q) <= SHORT_QUERY_LEN else CAP_LONG

        dense_ok = self._ensure_dense() if self._dense_wanted else False
        dense = self._dense_scores(q) if dense_ok else {}
        if dense_ok and dense:
            out["mode"] = "hybrid_bm25_dense_phase2"
        out["dense"] = bool(dense_ok and dense)
        if not dense_ok and self._dense_error:
            out["dense_error"] = self._dense_error

        b = self.bm25.score(q)
        if b:
            out["bm25_top"] = sorted(b.items(), key=lambda kv: -kv[1])[:5]
        bmax = max(b.values()) if b else 0.0
        qn = _norm(q)
        q_toks = list(dict.fromkeys(lex_tokens(q)))
        nq = len(q_toks) or 1
        cands = []
        for mid in pool:
            m = self.by_id.get(mid)
            if not m:
                continue
            bm = float(b.get(mid, 0.0) or 0.0)
            dv = float(dense.get(mid, 0.0) or 0.0) if dense else 0.0
            strong = mid in kw_strong
            anchor_word = self._anchor_hit(m, anchors_in_q)
            keys = [str(k) for k in (m.get("keys") or []) if k]
            tags = [str(t) for t in (m.get("tags") or []) if t]
            keys_hit = sum(1 for k in keys if _norm(k) and _norm(k) in qn)
            tags_hit = sum(1 for t in tags if _norm(t) and _norm(t) in qn)
            title = _norm(m.get("title") or "")
            title_hit = 1.0 if qn and len(qn) >= 2 and (qn in title or (title and title in qn)) else 0.0
            tf_c = self.bm25.tf.get(mid, {})
            cov = sum(1 for w in q_toks if tf_c.get(w, 0) > 0) / nq
            bm_norm = (bm / bmax) if bmax > 0 else 0.0
            if dense:
                admit = bool(
                    strong
                    or anchor_word
                    or (dv >= TD and bm >= TB_DENSE)
                    or (bm >= TB and bm_norm >= TBR)
                    or (dv >= TD2 and bm >= TB2 and bm_norm >= 0.90 and cov >= 0.20)
                    or (dv >= TD3 and bm >= TB3 and bm_norm >= 0.95 and cov >= 0.25)
                )
                if not admit:
                    continue
                s = (0.50 * dv
                     + 0.15 * bm_norm
                     + 0.15 * min(bm / 40.0, 1.0)
                     + 0.05 * (1.0 if strong else 0.0)
                     + 0.05 * min(keys_hit, 2)
                     + 0.03 * min(tags_hit, 2)
                     + 0.05 * title_hit
                     + 0.03 * self.importance.get(mid, 0.0)
                     + 0.15 * (1.0 if anchor_word else 0.0))
            else:
                admit = bool(
                    strong
                    or anchor_word
                    or (bm >= L_BM25_ADMIT and bm_norm >= L_BM25_NORM and cov >= L_BM25_COV)
                )
                if not admit:
                    continue
                s = (0.50 * bm_norm
                     + 0.30 * min(bm / 40.0, 1.0)
                     + 0.10 * (1.0 if strong else 0.0)
                     + 0.05 * min(keys_hit, 2)
                     + 0.03 * min(tags_hit, 2)
                     + 0.05 * title_hit
                     + 0.03 * self.importance.get(mid, 0.0)
                     + 0.15 * (1.0 if anchor_word else 0.0))
            reasons = []
            if strong:
                reasons.append("strong")
            if anchor_word:
                reasons.append("anchor:" + anchor_word)
            if dense and dv >= 0.55:
                reasons.append("dense")
            if bm > 0:
                reasons.append("bm25")
            if not reasons:
                reasons.append("bm25")
            cands.append({
                "id": mid, "score": round(s, 4), "bm25": round(bm, 2),
                "bm25_norm": round(bm_norm, 3), "bm25_cov": round(cov, 3),
                "dense": round(dv, 4) if dense else 0.0,
                "strong": strong, "anchor": anchor_word,
                "keys_hit": keys_hit, "tags_hit": tags_hit, "title_hit": title_hit,
                "reasons": reasons,
            })
        cands.sort(key=lambda c: (-c["score"], c["id"]))
        out["ordered"] = cands
        return out

    def pick(self, ordered, cap, skip_ids=None, skip_fn=None):
        """按顺序取前 cap 个；同 event_key 只取第一个；可传 skip_ids / skip_fn 过滤（loaded、冷却）。"""
        picked, seen_ev = [], set()
        skip_ids = set(skip_ids or ())
        for c in ordered:
            mid = c["id"]
            if mid in skip_ids:
                continue
            if skip_fn is not None and skip_fn(c):
                continue
            ek = self.event_keys.get(mid, "")
            if ek and ek in seen_ev:
                continue
            if ek:
                seen_ev.add(ek)
            picked.append(c)
            if len(picked) >= cap:
                break
        return picked

    def matched_labels(self, cand, hit_words=None):
        """给可视化/痕迹用的命中标签；有旧词表命中词就沿用，否则用融合通道的标签。"""
        if hit_words:
            return list(hit_words)
        labels = []
        if cand.get("strong"):
            labels.append("钥匙·词表强命中")
        if cand.get("anchor"):
            labels.append("锚词·" + cand["anchor"])
        if cand.get("dense", 0) >= 0.55:
            labels.append("联想·语义")
        if cand.get("bm25", 0) > 0:
            labels.append("联想·BM25")
        if not labels:
            labels.append("联想·BM25")
        return labels[:4]
