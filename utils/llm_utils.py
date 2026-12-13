# utils/llm_utils.py - 通用 LLM 响应处理工具

import logging
import re
from typing import List

logger = logging.getLogger(__name__)


_THINKING_TAG = r'<(/?)(?:think|thinking|reasoning|thought)\s*>'


def completion_content(response: dict) -> str:
    """只读取已完成的正文，避免将耗尽生成预算的推理草稿当成译文。"""
    choice = response["choices"][0]
    if choice.get("finish_reason") == "length":
        logger.warning("模型输出达到长度上限，未获得完整答复")
        return ""
    content = choice["message"].get("content") or ""
    # Gemma 和 Harmony 模板可用独立通道而非 <think> 标记推理过程。
    if content.lstrip().startswith("<|channel>thought"):
        return content.partition("<channel|>")[2].strip()
    if content.lstrip().startswith("<|channel|>"):
        return content.partition("<|channel|>final<|message|>")[2].strip()
    return content


def strip_thinking_tags(response: str, *, skip_json_strings: bool = False) -> str:
    """仅移除显式思考标签块，不按自然语言前缀判断。"""
    if not response:
        return ""

    pattern = _THINKING_TAG
    if skip_json_strings:
        pattern = r'"(?:[^"\\\n]|\\.)*"|' + pattern

    parts = []
    depth = 0
    start = 0
    for match in re.finditer(pattern, response, re.IGNORECASE):
        if match.group(1) is None:
            continue
        if match.group(1) == '/':
            if depth:
                depth -= 1
            else:
                parts.clear()
        else:
            if not depth:
                parts.append(response[start:match.start()])
            depth += 1
        start = match.end()

    if depth:
        logger.warning("检测到未闭合的思考标签，已截断标签后的内容")
    else:
        parts.append(response[start:])
    return ''.join(parts).strip()


def strip_translation_thinking(
    response: str, *, skip_json_strings: bool = False, require_boundary: bool = False
) -> str:
    """优先提取思考区之外的最终译文，兼容直接回答和带推理标题的旧格式。"""
    text = strip_thinking_tags(response, skip_json_strings=skip_json_strings)
    blocks = re.split(r'<translation\s*>', text, flags=re.IGNORECASE)
    if len(blocks) > 1:
        final = re.split(r'</translation\s*>', blocks[-1], maxsplit=1, flags=re.IGNORECASE)
        return final[0].strip() if len(final) == 2 else ""
    if re.search(r'</translation\s*>', text, re.IGNORECASE):
        return ""

    heading = re.match(
        r'(?:\*\*)?(?:Thinking\s*Process|Reasoning|思考过程|分析过程)(?:\*\*)?\s*[:：]',
        text, re.IGNORECASE
    )
    if not heading and (not require_boundary or any(
        match.group(1) == "/" for match in re.finditer(_THINKING_TAG, response, re.IGNORECASE)
    )):
        return text

    answers = re.split(
        r'^\s*(?:\*\*)?(?:Output|Final\s*Answer|Translation|最终答案|答案|最终译文|译文)'
        r'(?:\*\*)?\s*[:：](?:\*\*)?\s*',
        text, flags=re.IGNORECASE | re.MULTILINE
    )
    return answers[-1] if len(answers) > 1 else ""


def strip_thinking(response: str) -> str:
    """剥除 LLM 思考过程（Reasoning/Thinking 标签及内容），保留最终答案。

    针对 Qwen / DeepSeek-R1 等模型输出超长思考过程且无明确终止标记的情况，
    采用多级强制策略：
    1. 移除所有已知思考标签（<think>, <thinking>, <reasoning>, <thought>）
    2. 若文本以思考段落开头，强制截断到第一个 JSON 标记（[ 或 {）
    3. 若不含 JSON 标记但明显是思考过程，返回空字符串
    """
    if not response:
        return ""

    # 1. 移除各种思考标签（支持多行，大小写不敏感）
    response = strip_thinking_tags(response)

    # 2. 尝试基于终止标记的精确剥离（DeepSeek / Qwen 部分情况）
    response = re.sub(
        r'(?:Thinking\s*Process|Reasoning|思考过程|分析过程)[:：]\s*.*?'
        r'(?:Output[:：]|Final\s*Answer[:：]|答案[:：]|译文[:：]|最终译文[:：]|请开始提取：|请输出|JSON\s*输出|输出格式[:：])\s*',
        '',
        response,
        flags=re.DOTALL | re.IGNORECASE
    )

    # 3. 核心修复：若响应开头明显是思考过程（无论是否有终止标记），强制截断到第一个 JSON 标记
    thinking_indicators = [
        r'^\s*\d+\.\s*\*\*Analyze.*\*\*',       # 1. **Analyze...**
        r'^\s*\d+\.\s*Analyze',                    # 1. Analyze
        r'^\s*\*\*Thinking\s*Process\*\*',        # **Thinking Process**
        r'^\s*Thinking\s*Process[:：]',            # Thinking Process:
        r'^\s*Reasoning[:：]',                     # Reasoning:
        r'^\s*思考过程[:：]',                       # 思考过程：
        r'^\s*分析过程[:：]',                       # 分析过程：
        r'^\s*分析[:：]',                           # 分析：
        r'^\s*Step\s*\d+[:：\.]',                  # Step 1:
        r'^\s*Task[:：]',                          # Task:
        r'^\s*Categories[:：]',                    # Categories:
        r'^\s*\d+\.\s*(?:Analyze|Task|Step|Categories|Avoid|Quality|Output)',  # 编号列表项
    ]

    # 找到第一个 JSON 标记的位置
    first_json = -1
    for marker in ['[', '{']:
        pos = response.find(marker)
        if pos != -1 and (first_json == -1 or pos < first_json):
            first_json = pos

    # 如果开头匹配思考过程特征，强制截断到第一个 JSON 标记之前的内容
    prefix = response[:first_json] if first_json != -1 else response
    is_thinking_start = any(
        re.search(pattern, prefix, re.IGNORECASE | re.MULTILINE)
        for pattern in thinking_indicators
    )

    if is_thinking_start and first_json != -1:
        logger.debug(f"检测到思考过程前缀（{len(prefix)} 字符），强制截断到第一个 JSON 标记")
        response = response[first_json:]
    elif is_thinking_start and first_json == -1:
        # 明显是思考过程但不含任何 JSON 标记，安全丢弃
        logger.debug("响应仅为思考过程，不含 JSON 标记，返回空字符串")
        return ""

    # 4. 二次兜底：若截断后仍残留思考特征（如末尾的分析总结），清理常见污染
    response = re.sub(
        r'\n\s*(?:Note[:：]|注意[:：]|Reminder[:：]|提醒[:：]).*$',
        '', response, flags=re.DOTALL | re.IGNORECASE
    )

    return response.strip()


def extract_quoted_strings(response: str) -> List[str]:
    """从任意文本中提取双引号包围的字符串"""
    terms = []
    seen = set()
    for match in re.finditer(r'"([^"\n]{2,50})"', response):
        term = match.group(1).strip().lower()
        if term and term not in seen:
            seen.add(term)
            terms.append(term)
    return terms[:15]


def extract_markdown_list_terms(response: str) -> List[str]:
    """从 markdown 列表项中提取术语"""
    terms = []
    seen = set()
    patterns = [
        r'(?:^|\n)\s*[-*]\s*"?([^"\n]{2,50})"?\s*$',
        r'(?:^|\n)\s*\d+\.\s*"?([^"\n]{2,50})"?\s*$',
    ]
    for pattern in patterns:
        for match in re.finditer(pattern, response, re.MULTILINE):
            term = match.group(1).strip().strip('"').strip("'").lower()
            if 2 <= len(term) <= 50 and re.search(r'[a-zA-Z]', term) and term not in seen:
                seen.add(term)
                terms.append(term)
    return terms[:15]
