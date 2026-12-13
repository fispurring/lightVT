# utils/grammars.py - GBNF Grammar 常量，强制 LLM 输出结构化 JSON

import json
import logging
import re
from typing import Dict, List, Any
from .llm_utils import strip_translation_thinking

logger = logging.getLogger(__name__)

# ── JSON 字符串数组 Grammar ──────────────────────────────────────────
# 输出格式: ["item1", "item2", "item3"]
#
# 用于:
#   - 术语表提取 (extract_terms_from_chunk)
#
_ARRAY_RULES = r"""
char ::= [^"\\\x00-\x1f] | "\\" (["\\/bfnrt] | "u" [0-9a-fA-F] [0-9a-fA-F] [0-9a-fA-F] [0-9a-fA-F])
ws ::= [ \n\t]*
"""

JSON_STRING_ARRAY = r"""
root ::= "[" ws (string (ws "," ws string)*)? ws "]"
string ::= "\"" char* "\""
""" + _ARRAY_RULES


def subtitle_array_grammar(count: int) -> str:
    """每条目标字幕必须对应一个非空字符串，参考上下文不计入条数。"""
    if count < 1:
        raise ValueError("字幕条数必须大于零")
    items = ' ws "," ws '.join(["string"] * count)
    return rf"""
root ::= "[" ws {items} ws "]"
string ::= "\"" char+ "\""
""" + _ARRAY_RULES

# ── JSON 字符串对象 Grammar ──────────────────────────────────────────
# 输出格式: {"term1": "translation1", "term2": "translation2"}
#
# 用于:
#   - 术语翻译 (translate_terms_with_context)
#
JSON_STRING_OBJECT = r"""
root ::= object
object ::= "{" ws (pair (ws "," ws pair)*)? ws "}"
pair ::= string ws ":" ws string
string ::= "\"" char* "\""
char ::= [^"\\\n] | "\\" (["\\/bfnrt] | "u" [0-9a-fA-F] [0-9a-fA-F] [0-9a-fA-F] [0-9a-fA-F])
ws ::= [ \n\t]*
"""


# ── JSON 数组 → 字幕 [[N]] 格式转换 ──────────────────────────────────

def _decode_json_string_array(json_str: str) -> List[str]:
    """仅接受最终答案中的完整 JSON 数组，不从推理散文中搜索示例。"""
    cleaned = strip_translation_thinking(json_str, skip_json_strings=True)
    fenced = re.fullmatch(r'```(?:json)?\s*(.*?)\s*```', cleaned, re.DOTALL | re.IGNORECASE)
    try:
        value = json.loads(fenced.group(1) if fenced else cleaned)
    except json.JSONDecodeError:
        return []
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        return []
    return value


def json_array_to_subtitle_format(
    json_str: str,
    full_context: List[Dict[str, Any]],
    main_indices: List[int]
) -> str:
    """将 JSON 字符串数组转换为 [[N]] 格式的字幕文本。

    Args:
        json_str:   LLM 输出的 JSON 字符串数组，如 '["译1","译2\\n多行"]'
        full_context: 完整的上下文字幕列表
        main_indices: 需要翻译的字幕在 full_context 中的索引

    Returns:
        [[N]] 格式的字幕文本，如果 JSON 无法恢复则返回空字符串
    """
    translations = _decode_json_string_array(json_str)
    if not translations:
        logger.warning("未能从 LLM 输出恢复 JSON 字符串数组，返回空翻译")
        return ""

    if len(translations) > len(main_indices):
        logger.warning("译文条数 %d 超过目标条数 %d，需重新翻译", len(translations), len(main_indices))
        return ""

    result = []
    for i, translation in enumerate(translations):
        subtitle_id = full_context[main_indices[i]]['id']
        cleaned_translation = strip_translation_thinking(translation)
        if not cleaned_translation:
            logger.warning("字幕 %s 无有效译文，需重新翻译", subtitle_id)
            return ""
        result.append(f"[[{subtitle_id}]]")
        result.append(cleaned_translation)

    if not result:
        logger.warning("JSON 数组为空，返回空翻译")
        return ""

    return "\n".join(result)
