# -*- coding: utf-8 -*-
"""setting_prefix —— 记忆整理用的「事实层设定」前缀 + 记忆模板读取。

2026-10-18 从 brain.py 拆出（brain 拆分 · 批次 11）。
这些是「记忆整理时告诉模型她是谁」的静态料：身份/世界/关系/称呼 + 记忆模板骨架。
2026-12-08：记忆模板正文已迁到 rules\后台提示词库.md，本模块只留 memory_prompt() 读取入口。
⛔ 不含组装逻辑（build_memory_system_prompt 留在 brain，它要拼 read_file_smart 的结果）。
"""
from pathlib import Path

from xlib.common import ROOT, log
from xlib.memory_io import read_file_smart
from xlib.prompt_library import load_prompt_block

# 开源解耦 W4：用户称呼从配置读（缺省兜底示例角色），提示词不再硬编码实例称呼。
try:
    from xlib.llm import load_config
    _c0, _p0, _pe0 = load_config()
    _USER_NICK = str((_c0.get("impression_card") or {}).get("nick") or "主人")
except Exception:
    _USER_NICK = "主人"


# 2026-12-08：沉淀·长期的 system prompt 正文已迁到 rules\后台提示词库.md。
#   CODING_LADDER_ON 只控制是否追加「判定阶梯」块，不再在代码里留第二份正文。
CODING_LADDER_ON = True


def memory_prompt() -> str:
    """读「沉淀·长期」块；按开关追加「沉淀·长期·阶梯」。缺块直接抛错。"""
    base = load_prompt_block("沉淀·长期")
    if CODING_LADDER_ON:
        base = base + "\n\n" + load_prompt_block("沉淀·长期·阶梯")
    return base

SETTING_PREFIX_CAP = 6000

SETTING_PREFIX_ON = True

_PREFIX_LEAD = ("以下是背景设定，**只用来判断什么值得记、以及怎么理解后面的对话**。\n"
                "设定里写的内容**不是今天发生的事**——要记的料只能来自后面的对话原文。\n\n")

def _section_part(text: str, title: str) -> str:
    """切出指定 `## ` 节（到下一个 `## ` 为止）。
    2026-12-04：原取印象卡「固定区」；固定区已并入 他\档案.md 的「我眼里的他」，函数改为通用切节。"""
    i = text.find(title)
    if i < 0:
        return ""
    j = text.find("\n## ", i + len(title))
    return (text[i:j] if j > 0 else text[i:]).strip()

def _drop_section(text: str, title: str) -> str:
    """删掉指定 `## ` 节（含标题行，到下一个 `## ` 为止）。用于避免同一段内容在前缀里出现两遍。"""
    i = text.find(title)
    if i < 0:
        return text
    j = text.find("\n## ", i + len(title))
    return (text[:i] + (text[j + 1:] if j > 0 else "")).strip()


def build_memory_setting_prefix(persona_dir=None, card_path="") -> str:
    """记忆整理用的设定前缀：人格\设定.md（身份/家庭/关系/称呼）+ 当前世界形态的世界申明（两界=世界与载体.md#世界申明（通用）；一界=世界与载体-同世界.md#世界申明（通用·同世界））+ 印象卡固定区。
    读不到就返回空串（静默降级，不影响原流程）。"""
    if not SETTING_PREFIX_ON:
        return ""          # 【留空】见 SETTING_PREFIX_ON 上方的说明
    parts = []
    try:
        if persona_dir:
            # 2026-12-04：事实层三块 —— 人格\设定.md（她是谁）+ 他\档案.md（他是谁）+ 世界申明（按 world.json 形态取）。
            #   缺一块就丢东西：缺世界申明会丢两边关系/世界边界，缺档案会把他家的事当编的。
            t = read_file_smart(Path(persona_dir) / "设定.md", "full")
            # 2026-12-04：他的客观档案独立成 他\档案.md；沉淀/审计也要看见，否则会把他家的事当编的。
            h = ""
            try:
                h = read_file_smart(Path(persona_dir).parent / "他" / "档案.md", "full")
            except Exception as e:
                log.warning(f"[记忆] 设定前缀·他的档案读取失败: {e}")
            w = ""
            try:
                from brain import _read_rule_file, _load_world
                _wld = _load_world()
                # 2026-12-27：世界申明跟当前世界形态走 —— 从 carriers 的第一条 rule 取声明节
                #   （两界=世界与载体.md#世界申明（通用）；一界=世界与载体-同世界.md#世界申明（通用·同世界））。
                _stmt_rule = ""
                for _meta in (_wld.get("carriers") or {}).values():
                    _r = str((_meta or {}).get("rule") or "")
                    if _r:
                        _stmt_rule = _r.split(",")[0]
                        break
                if not _stmt_rule:
                    _stmt_rule = str(_wld.get("rule_file") or "世界与载体.md") + "#世界申明（通用）"
                w = _read_rule_file(_stmt_rule)
            except Exception as e:
                log.warning(f"[记忆] 设定前缀·世界申明读取失败: {e}")
            # 2026-12-04：「我眼里的他」单列在下面，这里从档案全文里摘掉，免得同一段进前缀两遍
            h_body = _drop_section(h or "", "## 我眼里的他")
            body = ((t or "").strip() + "\n\n" + (h_body or "").strip() + "\n\n" + (w or "").strip()).strip()
            if body:
                # 本处是直读消费方，必须自己过一遍世界词替换，否则占位符泄进记忆沉淀 prompt。
                try:
                    from brain import _apply_world_words, _load_world   # 延迟导入：brain 反向 import 本模块，防环
                    from xlib.llm import load_config
                    body = _apply_world_words(body, _load_world(), load_config()[2])
                except Exception as e:
                    log.warning(f"[记忆] 设定前缀·世界词替换失败（占位符原样保留）: {e}")
                parts.append("【事实层（她的设定 + 他的档案 + 世界）】\n" + body)
    except Exception as e:
        log.warning(f"[记忆] 设定前缀读取失败: {e}")
    # 2026-12-04：印象卡「固定区」已并入 他\档案.md 的「我眼里的他」——单列在这（档案全文已在事实层，
    #   这里再单独点名是为了保持原前缀里"她认定的核心印象优先"的层次）。
    if persona_dir:
        try:
            _pdoc = Path(persona_dir).parent / "他" / "档案.md"
            if _pdoc.exists():
                fixed = _section_part(_pdoc.read_text(encoding="utf-8", errors="ignore"), "## 我眼里的他")
                if fixed:
                    parts.append("【他（" + _USER_NICK + "）的固定印象（她认定的核心印象）】\n" + fixed)
        except Exception as e:
            log.warning(f"[记忆] 设定前缀·「我眼里的他」读取失败: {e}")
    if not parts:
        return ""
    out = "\n\n".join(parts)
    if len(out) > SETTING_PREFIX_CAP:
        out = out[:SETTING_PREFIX_CAP] + "\n…（设定前缀超限已截断）"
    return _PREFIX_LEAD + out
