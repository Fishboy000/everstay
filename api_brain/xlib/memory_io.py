# -*- coding: utf-8 -*-
"""xlib.memory_io —— 记忆文件读写的纯工具：分区解析 / 渲染 / 条目归一 / jsonl 尾部读。

2026-10-18 从 `brain.py` 拆出（brain 拆分 · 批次 4 第一步）。

为什么先搬这一层：`MemoryKeeper` 依赖 13 个外部名字，其中 `_md` / `_read_jsonl_tail` /
`parse_memory_blocks` / `render_memory_text` 是"读写记忆文件"的纯工具。不先下沉，
`memory_keeper.py` 就只能反向 `import brain`（成环，且会把 6000 行拉进测试进程）。

⛔ 边界：本模块不 import brain、不读配置、不建目录、不起日志（模块级只有常量与函数）。
⚠️ brain.py 用 `from xlib.memory_io import ...` 重新导出，测试靠 `brain.xxx` 取用，别删那行。
"""
import json
from datetime import datetime, timedelta
from pathlib import Path


def parse_memory_blocks(text: str):
    """解析记忆文件 → (header, blocks)。header=首个 ## 前的所有行;
    blocks=[(title, body_lines)],body_lines 保留原行(含空行/说明/条目)。"""
    lines = text.splitlines()
    header, blocks = [], []
    cur_title, cur_body = None, None
    for l in lines:
        if l.startswith("## "):
            if cur_title is not None:
                blocks.append((cur_title, cur_body))
            cur_title = l[3:].strip()
            cur_body = []
        elif cur_title is None:
            header.append(l)
        else:
            cur_body.append(l)
    if cur_title is not None:
        blocks.append((cur_title, cur_body))
    return header, blocks

def render_memory_text(header, blocks) -> str:
    """重建记忆文件全文(保持分区顺序,块间空行规范)。"""
    parts = ["\n".join(header).strip()] if header else []
    for title, body in blocks:
        block_lines = [f"## {title}"]
        # 去除首尾空行,块内保留结构
        b = [l for l in body]
        while b and not b[0].strip():
            b.pop(0)
        while b and not b[-1].strip():
            b.pop()
        block_lines.extend(b)
        parts.append("\n".join(block_lines).strip())
    return "\n\n".join(parts) + "\n"

def _md(s: str) -> str:
    """条目文本 → 记忆文件行(去换行/列表符,限长)"""
    s = " ".join(str(s).split()).strip()
    if s.startswith("- "):
        s = s[2:]
    return s.strip()[:100]

_TAIL_BYTE_BUDGET = 1024 * 1024

def _tail_starts_full_line(f, start):
    """start>0 时检查偏移前一字节是否换行（是→首行完整；否→半截丢弃）。
    追加语义下 [start:] 从新行行首开始（前一字节是 \n），不能用 data.startswith(b"\n") 判断。"""
    if start <= 0:
        return True
    try:
        with open(f, "rb") as fh:
            fh.seek(start - 1)
            return fh.read(1) == b"\n"
    except Exception:
        return False

def _read_jsonl_tail(path: Path, want_lines: int, keep_lines: int):
    """读 jsonl 文件尾部最多 want_lines 行（再截 keep_lines）。
    只 seek 尾部 _TAIL_BYTE_BUDGET 字节（双端轮询/历史加载不再全文件 read_text——文件几 MB 也只需 512KB IO）；
    UTF-8 多字节安全：首行可能被截断（多字节字符边界），丢弃半截首行。"""
    try:
        size = path.stat().st_size
    except Exception:
        return []
    start = max(0, size - _TAIL_BYTE_BUDGET)
    try:
        with open(path, "rb") as fh:
            fh.seek(start)
            data = fh.read()
    except Exception:
        return []
    text = data.decode("utf-8", errors="ignore")
    lines = text.splitlines()
    if not _tail_starts_full_line(path, start):
        lines = lines[1:]          # 丢弃半截首行（多字节字符被截断时 json 解析也会失败，双保险）
    recs = []
    for line in lines[-want_lines:]:
        line = line.strip()
        if not line:
            continue
        try:
            recs.append(json.loads(line))
        except Exception:
            continue
    return recs[-keep_lines:]

# ---- 2026-10-18 brain 拆分·批次 6：记忆/人格文件读取工具并入本模块 ----
# 这几个被 20+ 处引用（读记忆库 sections 截断 / 人格文件 / 历史窗口 / 时间戳转换），
# 原本散在 brain.py 的「记忆文件工具」区，出边只有 ARCHIVE_SECTIONS 一个，天然可搬。

ARCHIVE_SECTIONS = ("高兴的事", "我们的里程碑", "烦心的事", "默契候选")

def read_file_smart(path: Path, policy="full"):
    """按 policy 读取文件：
    full 全读；head:N 截前 N 字符；tail:N 截尾 N 字符；
    sections / sections:N 只取 ## 分区（跳过空区与说明，总长 ≤N，默认 3000，记忆文件注入专用）；
    sections:N:noarchive 额外跳过事件归档五区（ARCHIVE_SECTIONS，事件已迁记忆网络）。
    自动剥离 AIGC frontmatter。"""
    if not path.exists():
        return None
    text = path.read_text(encoding="utf-8", errors="ignore")
    # 剥离开头 --- ... --- 的 AIGC 元数据块（ReservedCode 乱码，纯浪费 token）
    if text.startswith("---"):
        end = text.find("\n---", 3)
        if end != -1 and end < 2000:
            text = text[end + 4:].lstrip("\n")
    if not isinstance(policy, str):
        return text
    if "stripquote" in policy:
        # 2026-12-05：剥掉文件头（第一个 ## 之前）的 > 引用说明块 —— 那是写给维护者看的，
        #   进 prompt 只是噪音。正文里 ## 之后的 > 保留（那可能是给模型的提示）。
        _lines = text.splitlines()
        _h2 = next((i for i, l in enumerate(_lines) if l.startswith("## ")), len(_lines))
        _head = [l for l in _lines[:_h2] if not l.lstrip().startswith(">")]
        text = "\n".join(_head + _lines[_h2:])
    if policy.startswith("head:"):
        n = int(policy.split(":", 1)[1])
        if len(text) > n:
            text = text[:n] + f"\n...(截断，全文 {len(text)} 字符)"
    elif policy.startswith("tail:"):
        n = int(policy.split(":", 1)[1])
        if len(text) > n:
            text = "…(前略)…\n" + text[-n:]
    elif policy.startswith("only:"):
        # 2026-12-05：只注入指定节（标题包含给定关键词）。用于 默契.md 只要「相处默契」、
        #   不要「默契候选」—— 候选是观察区，还没到能当相处模式的份上。
        parts = policy.split(":")
        key = parts[1] if len(parts) > 1 else ""
        cap = int(parts[2]) if len(parts) > 2 and parts[2].isdigit() else 3000
        text = sections_only(text, key, cap)
    elif policy == "sections" or policy.startswith("sections:"):
        parts = policy.split(":")
        cap = int(parts[1]) if len(parts) > 1 and parts[1].isdigit() else 3000
        skip = ARCHIVE_SECTIONS if (len(parts) > 2 and parts[2] == "noarchive") else ()
        text = sections_smart(text, cap, skip_titles=skip)
    return text

def sections_only(text: str, key: str, cap: int = 3000) -> str:
    """只保留标题含 key 的分区（其余整体丢弃），用于只要某一节的人格/记忆文件。"""
    _h, blocks = parse_memory_blocks(text)
    out, used = [], 0
    for title, body in blocks:
        if not key or key not in title:
            continue
        items = [l for l in body if l.strip() and not l.strip().startswith(">")]
        if not items:
            continue
        blk = f"## {title}\n" + "\n".join(items).strip()
        if used + len(blk) > cap and out:
            break
        out.append(blk)
        used += len(blk)
    return "\n\n".join(out)

def sections_smart(text: str, cap: int, skip_titles=()) -> str:
    """记忆库注入:按 ## 分区切块,空区跳过,总长 ≤cap(首块超限也尽量装)。
    skip_titles: 标题包含其中任一关键词的分区整体跳过(事件归档区,已迁记忆网络)。"""
    _h, blocks = parse_memory_blocks(text)
    out, used = [], 0
    for title, body in blocks:
        if any(k in title for k in skip_titles):
            continue  # 归档区:落档不注入(事件回忆走记忆网络按需召回)
        items = [l for l in body if l.strip() and not l.strip().startswith(">")]
        blk = f"## {title}\n" + "\n".join(items).strip()
        if not items:
            continue  # 空分区不注入
        if used + len(blk) > cap and out:
            break
        out.append(blk)
        used += len(blk)
    return "\n\n".join(out)

def load_persona_files(persona) -> str:
    """按人格插件配置加载文件，拼成 system prompt 的人格区"""
    dir_path = Path(persona["dir"])
    files_spec = persona["files"]
    parts = []
    if isinstance(files_spec, dict):
        for fname, policy in files_spec.items():
            txt = read_file_smart(dir_path / fname, policy)
            if txt:
                parts.append(f"===== {fname} =====\n{txt}")
    else:
        for fname in files_spec:
            txt = read_file_smart(dir_path / fname, "full")
            if txt:
                parts.append(f"===== {fname} =====\n{txt}")
    body = "\n\n".join(parts)
    # 人称占位符（2026-10-19 开源解耦）：把 {{他}} 换成 persona 配置的对方人称；
    # 未配置时回落 "他"，保持既有行为不变。
    body = body.replace("{{他}}", persona.get("user_pronoun", "他"))
    identity = persona.get("identity_line", "")
    return f"{identity}\n\n{body}" if identity else body

def _ts_to_dt(s):
    """宽松解析 jsonl 的 ts 字段 → datetime（失败返回 None）。"""
    try:
        import datetime as _dt
        t = str(s).replace("Z", "+00:00").strip()
        return _dt.datetime.fromisoformat(t)
    except Exception:
        return None

OUT_OF_WINDOW_FLAG = "_out_of_window"

def _history_window(recs, window_h, min_keep=0, now=None):
    """主线历史时间闸（2026-10-13 历史注入时间分层 P0-A）。
    只保留 ts 落在 (now - window_h 小时) 内的记录；window_h<=0 → 原样返回（默认不过滤=老行为）。
    过滤后不足 min_keep 条 ⇒ 窗内保留，另按**原始顺序**补回最近的缺口条数（§0-④ 兜底：
    防"他五天没来 ⇒ 窗口全滤空 ⇒ 她完全不记得上次见面"）。
    ts 一律走项目既有 _ts_to_dt（坑③：'T' 分隔与空格分隔都能吃，禁止字符串比大小）。
    注意：本函数只作用于"喂进注入的那一份"；load_* 默认仍返回全量（all_recs 引用反查依赖全量，§0-①）。

    ⚠️ 2026-11-13 修（真 bug·A1）：兜底补回的那几条**带 OUT_OF_WINDOW_FLAG 标记**。
    原实现 `return list(recs)[-min_keep:]` 把窗外记录**原样**混进结果 ⇒ 调用方分不出
    "眼前在聊" 与 "上一次聊天"。生产实测 11-13 12:39 首轮（12h 窗内 0 条）把 11-12
    23:13–23:20 的六条值班对话当眼前对话重放，她照着"我刚值完班"往下接 —— 时间感错乱
    的直接来源。现在窗外那几条由调用方另起一块（见 history.fmt_past_chat）注入。
    返回顺序仍是原始时序（窗外在前、窗内在后）。"""
    if not recs or not window_h or float(window_h) <= 0:
        return list(recs)
    _now = now or datetime.now()
    if _now.tzinfo is not None:
        # P2-1（2026-10-13 回修单）：now 传 aware 时同样归一到本地 naive（与循环内 _d 同款），
        # 否则 _cut 为 aware、与归一后的 naive _d 比仍 TypeError（A13 残留）。
        _now = _now.astimezone().replace(tzinfo=None)
    _cut = _now - timedelta(hours=float(window_h))
    kept, older = [], []
    for r in recs:
        _d = _ts_to_dt(r.get("ts"))
        if _d is not None and _d.tzinfo is not None:
            # 带时区的 ts（如 "Z"/"+00:00"）⇒ _ts_to_dt 返回 aware datetime，
            # 直接与 naive 的 _cut 比会 TypeError ⇒ 归一到本地 naive（同一时刻，不失真）。
            _d = _d.astimezone().replace(tzinfo=None)
        if _d is not None and _d >= _cut:
            kept.append(r)
        else:
            older.append(r)
    if min_keep and len(kept) < int(min_keep):
        need = int(min_keep) - len(kept)
        # dict(...) 拷贝：标记不能污染 hist_recs（all_recs 引用反查还要用它）
        return [dict(r, **{OUT_OF_WINDOW_FLAG: True}) for r in older[-need:]] + kept
    return kept

_MIDMEM_NOTE_HEADER = (
    "[这几天的零碎·背景，不是眼前正在发生的对话，别当成刚发生的事来回应。"
    "他若问到这几天/昨晚/早上具体发生的事，优先照这里的细节答，别换成另一套事实；"
    "这里没写的细节可以合理补，但不能改掉这里已经写了的事实。"
    "只回答他问的那一面：同一段里的其他动作/别的物件不要硬塞，除非能自然接上。"
    "例：他问“你妈做啥好吃的”，只答吃的，不要补“我在旁边铲冰箱霜”；他问“你在厨房干啥”，才答铲霜。"
    "他问你在干嘛/吃了吗/今天咋过，或两边一时没话说时，可以挑里面一件自己今天的小事顺口提起（标了“还没跟他讲过”的优先）；一次只说一件，别报清单、别连着追。]")

_midmem_note_cache = {"path": None, "mtime": None, "days": None, "hkey": None, "note": ""}
