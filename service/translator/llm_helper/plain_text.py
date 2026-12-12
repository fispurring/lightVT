from typing import Dict, List, Callable, Any, Optional, Tuple
from service.translator import prompt
from service.log import get_logger
from service import localization
from utils import settings
from utils.llm_utils import completion_content, strip_translation_thinking
from .errors import TranslationError

logger = get_logger("LightVT")


def _extract_translation(response: dict) -> str:
    """纯文本没有 JSON 结构，需要独立推理字段或明确的译文边界。"""
    content = completion_content(response)
    message = response["choices"][0]["message"]
    separated = message.get("reasoning_content") is not None or message.get("reasoning") is not None
    return strip_translation_thinking(content, require_boundary=not separated)


def translate_text(
    llm: Any,
    text: str,
    system_prompt: str,
    max_tokens: Optional[int] = None,
    temperature: float = 0.2,
    log_fn: Callable[[str], None] = print,
    *, glossary_prompt: str = ""
) -> str:
    """使用LLM翻译纯文本"""
    
    text_length = len(text)
    log_fn(localization.get("msg_translating_text").format(characters_count=text_length))
    
    user_prompt = prompt.plain_text.generate_translation_prompt(text, glossary_prompt=glossary_prompt)
    
    response = llm.create_chat_completion(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        max_tokens=settings.get_max_tokens() if max_tokens is None else max_tokens,
        temperature=temperature
    )
    
    translated_text = _extract_translation(response)
    if not translated_text:
        raise TranslationError.from_response(response, "translation_invalid_text")
    
    logger.info(f"纯文本翻译结果：\n{translated_text}")
    
    return translated_text

def ask_for_recommendation(
        llm: Any,
        source_text:str,
        translated_text: str,
        target_lang: str, 
        max_tokens: Optional[int] = None,
        temperature: float = 0.1, 
        log_fn: Callable[[str], None] = print,
        *, glossary_prompt: str = "") -> str:
    """改进翻译结果"""
    
    review_system_prompt = prompt.plain_text.generate_recommendation_system_prompt(target_lang)
    user_prompt = prompt.plain_text.generate_recommendation_prompt(
        source_text, translated_text, glossary_prompt=glossary_prompt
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
        source_text: str, 
        translated_text: str,
        recommendation: str,
        system_prompt: str,
        max_tokens: Optional[int] = None,
        temperature: float = 0.2,
        log_fn: Callable[[str], None] = print,
        *, glossary_prompt: str = "") -> str:
    """根据改进意见改进翻译"""
    user_prompt = prompt.plain_text.generate_improved_translation_prompt_with_recommendation(
        source_text, translated_text, recommendation, glossary_prompt=glossary_prompt
    )
    response = llm.create_chat_completion(
        messages=[
            {"role": "system", "content": system_prompt},
            {"role": "user", "content": user_prompt}
        ],
        max_tokens=settings.get_max_tokens() if max_tokens is None else max_tokens,
        temperature=temperature,

    )
    
    improved_translation = _extract_translation(response) or translated_text
    
    log_fn(localization.get("msg_translated_text_improved"))
    logger.info(f"改进翻译提示词：{user_prompt}")
    logger.info(f"原文:{source_text}")
    logger.info(f"原翻译: {translated_text}")
    logger.info(f"改进后的翻译: {improved_translation}")
    return improved_translation
