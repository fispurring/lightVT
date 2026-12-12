from typing import Dict, List, Callable, Any, Optional, Tuple, Any
from service.translator import prompt
from service.log import get_logger
from service import localization
from llama_cpp import Llama, LlamaGrammar
from utils import JSON_STRING_ARRAY, json_array_to_subtitle_format
from utils import settings
from utils.llm_utils import completion_content, strip_translation_thinking
from .errors import TranslationError

logger = get_logger("LightVT")

def prepare_text_for_translation(chunk: List[Dict[str, str]]) -> str:
    """准备要翻译的字幕块文本"""
    return "\n".join([f"{i+1}. {s['text']}" for i, s in enumerate(chunk)])

def parse_translation_text(translated_text: str) -> List[str]:
    """解析翻译文本，提取每条内容（支持 [[编号]] 格式）"""
    if not translated_text.strip():
        return []
    lines = translated_text.strip().split("\n")
    parsed_lines = []
    
    current_line = ""
    for line in lines:
        line = line.strip()
        # 检查是否是 [[编号]] 开头的行
        if line.startswith("[[") and line.endswith("]]") and line[2:-2].isdigit():
            # 如果当前行有内容，保存到结果中
            if current_line:
                parsed_lines.append(current_line.strip())
            # 开始新的字幕内容
            current_line = ""
        else:
            # 拼接当前行到字幕内容
            current_line += " " + line
    
    # 保存最后一条字幕内容
    if current_line:
        parsed_lines.append(current_line.strip())
    
    return parsed_lines


def _read_translation(response: dict, full_context: List[Dict], main_indices: List[int]) -> str:
    content = completion_content(response)
    translation = json_array_to_subtitle_format(content, full_context, main_indices) if content.strip() else ""
    if not translation:
        raise TranslationError.from_response(response, "translation_invalid_subtitles")
    return translation


def translate_text(
    llm: Any, 
    chunk: Dict[str, Any],
    system_prompt: str, 
    max_tokens: Optional[int] = None,
    temperature: float = 0.2, 
    log_fn: Callable[[str], None] = print,
    *, glossary_prompt: str = ""
) -> str:
    """使用LLM翻译文本"""
    main_chunk = chunk['main']
    full_context = chunk['context']

    # 确定主要翻译的索引范围
    main_indices = chunk['main_indices']

    # 要翻译的文本长度
    main_chunk_text_length = sum(len(s['text']) for s in main_chunk)

    log_fn(localization.get("msg_translating_text").format(characters_count=main_chunk_text_length))
    
    # 生成上下文感知的提示
    user_prompt = prompt.subtitle.generate_translation_prompt(
        full_context, main_indices, glossary_prompt=glossary_prompt
    )
    
    response = llm.create_chat_completion(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        max_tokens=settings.get_max_tokens() if max_tokens is None else max_tokens,
        temperature=temperature,
    )
    
    logger.info(f"翻译提示词:\n{user_prompt}")
    translated_text = _read_translation(response, full_context, main_indices)
    if len(parse_translation_text(translated_text)) == len(main_indices):
        log_fn(localization.get("msg_translation_complete").format(result_length=len(translated_text)))
    logger.info(f"翻译结果：\n{translated_text}")
    
    return translated_text

def ask_for_recommendation(
        llm: Any,
        chunk: Dict[str, Any],
        translated_text: str,
        target_lang: str, 
        max_tokens: Optional[int] = None,
        temperature: float = 0.1, 
        log_fn: Callable[[str], None] = print,
        *, glossary_prompt: str = "") -> str:
    """改进翻译结果"""
    # 这里可以添加更复杂的改良逻辑
    full_context = chunk['context']

    # 确定主要翻译的索引范围
    main_indices = chunk['main_indices']
    
    review_system_prompt = prompt.subtitle.generate_recommendation_system_prompt(target_lang)
    user_prompt = prompt.subtitle.generate_recommendation_prompt(
        full_context, main_indices, translated_text, glossary_prompt=glossary_prompt
    )
    response = llm.create_chat_completion(
        messages=[
            {"role": "system", "content": review_system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        max_tokens=settings.get_max_tokens() if max_tokens is None else max_tokens,
        temperature=temperature
    )
    recommendation = strip_translation_thinking(completion_content(response))
    
    log_fn(localization.get("msg_improvement_prompt_generated"))
    logger.info(f"改进建议提示词：{user_prompt}")
    logger.info(f"改进建议: {recommendation}")
    return recommendation

def improve_translation_with_recommendation(
        llm: Any,
        chunk: Dict[str, Any], 
        translated_text: str,
        recommendation: str,
        system_prompt: str,
        max_tokens: Optional[int] = None,
        temperature: float = 0.3,
        log_fn: Callable[[str], None] = print,
        *, glossary_prompt: str = "") -> str:
    """根据改进意见改进翻译"""
    full_context = chunk['context']
    
    main_indices = chunk['main_indices']
    
    user_prompt = prompt.subtitle.generate_improved_translation_prompt_with_recommendation(
        full_context, main_indices, translated_text, recommendation, glossary_prompt=glossary_prompt
    )
    response = llm.create_chat_completion(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        max_tokens=settings.get_max_tokens() if max_tokens is None else max_tokens,
        temperature=temperature,
    )
    
    improved_json = completion_content(response)
    improved_translation = json_array_to_subtitle_format(improved_json, full_context, main_indices) or translated_text
    
    src_text = "\n".join([f"{i+1}. {s['text']}" for i, s in enumerate(chunk["main"])])
    
    log_fn(localization.get("msg_translated_text_improved"))
    logger.info(f"改进翻译提示词：{user_prompt}")
    logger.info(f"原文:{src_text}")
    logger.info(f"原翻译: {translated_text}")
    logger.info(f"改进后的翻译: {improved_translation}")
    return improved_translation

def review_translation(
        llm: Any,
        chunk: Dict[str, Any],
        translated_text: str,
        system_prompt: str,
        max_tokens: Optional[int] = None,
        temperature: float = 0.2,
        log_fn: Callable[[str], None] = print,
        *, glossary_prompt: str = "") -> str:
    """改进翻译结果"""
    full_context = chunk['context']
    
    main_indices = chunk['main_indices']
    
    # 解析译文，根据序号提取条数，并与main_indices条数相比对
    translated_lines = parse_translation_text(translated_text)
    
    if len(translated_lines) != len(main_indices):
        if translated_lines:
            log_fn(localization.get("translation_count_mismatch").format(
                expected=len(main_indices), actual=len(translated_lines)))
        log_fn(localization.get("msg_translation_retrying"))
        user_prompt = prompt.subtitle.generate_review_translation_prompt(
            full_context, main_indices, translated_text, glossary_prompt=glossary_prompt
        )
        logger.info(f"review改进翻译提示词：{user_prompt}")
        response = llm.create_chat_completion(
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt}
            ],
            max_tokens=settings.get_max_tokens() if max_tokens is None else max_tokens,
            temperature=temperature,
            grammar=LlamaGrammar.from_string(JSON_STRING_ARRAY),
        )
        
        improved_translation = _read_translation(response, full_context, main_indices)
        actual = len(parse_translation_text(improved_translation))
        if actual != len(main_indices):
            raise TranslationError(localization.get("translation_count_mismatch").format(
                expected=len(main_indices), actual=actual))
        log_fn(localization.get("msg_translation_retry_success").format(result_length=len(improved_translation)))
        
        src_text = "\n".join([f"{i+1}. {s['text']}" for i, s in enumerate(chunk["main"])])
        logger.info(f"原文:{src_text}")
        logger.info(f"原翻译: {translated_text}")
        logger.info(f"改进后的翻译: {improved_translation}")
        return improved_translation
    else:
        logger.info("原文与译文条数匹配，无需改进")
        return translated_text
