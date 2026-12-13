"""字幕、纯文本和术语表共用的本地模型调用。"""

import re
from functools import lru_cache
from typing import Optional

from jinja2 import TemplateError, meta
from jinja2.sandbox import ImmutableSandboxedEnvironment
from llama_cpp import Llama, LlamaGrammar
from llama_cpp.llama_chat_format import Jinja2ChatFormatter

from utils import settings

_THINKING_FLAGS = {"enable_thinking", "thinking_enabled", "thinking", "enable_reasoning", "reasoning_enabled"}
_THINKING_PREFIX = re.compile(r"<(think|thinking|reasoning|thought)>\s*$", re.I)


@lru_cache(maxsize=16)
def _supports_thinking(template: str) -> bool:
    """仅识别模板读取的外部开关，或生成回答时固定预填的思考标签。"""
    try:
        variables = meta.find_undeclared_variables(ImmutableSandboxedEnvironment().parse(template))
        if variables & _THINKING_FLAGS or "reasoning_effort" in variables:
            return True
        if not re.search(r"<(?:think|thinking|reasoning|thought)>", template, re.I):
            return False
        formatter = Jinja2ChatFormatter(template=template, bos_token="", eos_token="")
        result = formatter(messages=[{"role": "user", "content": "Hello"}])
        return bool(_THINKING_PREFIX.search(result.prompt))
    except (TemplateError, ValueError, TypeError, IndexError, KeyError):
        # 无法确认模板能力时，不改变原模型的请求。
        return False


class _ThinkingFormatter(Jinja2ChatFormatter):
    def __call__(self, **kwargs):
        enabled = settings.get_thinking_enabled()
        result = super().__call__(
            **kwargs,
            **{name: enabled for name in _THINKING_FLAGS},
            reasoning_effort="high" if enabled else "low",
        )
        # 有些模板固定预填思考起始标签，不读取任何布尔开关。
        if not enabled:
            opening = _THINKING_PREFIX.search(result.prompt)
            if opening:
                result.prompt += f"</{opening[1]}>\n\n"
            elif result.prompt.rstrip().endswith("<|start|>assistant") and "<|channel|>final" in self.template:
                result.prompt = result.prompt.rstrip() + "<|channel|>final<|message|>"
        return result


def _configure_template(llm: Llama) -> bool:
    """保留自定义处理器，按实际选中的 GGUF 模板渲染每次请求。"""
    chat_format = getattr(llm, "chat_format", None)
    handler = getattr(llm, "chat_handler", None)
    if handler is not None:
        return handler is getattr(llm, "_lightvt_thinking_handler", None)
    if not isinstance(chat_format, str) or not chat_format.startswith("chat_template."):
        return False
    key = "chat_template" if chat_format == "chat_template.default" else chat_format
    template = getattr(llm, "metadata", {}).get("tokenizer." + key)
    if not isinstance(template, str) or not template or not _supports_thinking(template):
        return False
    eos, bos = llm.token_eos(), llm.token_bos()
    llm.chat_handler = _ThinkingFormatter(
        template=template,
        eos_token=llm.detokenize([eos], special=True).decode() if eos >= 0 else "",
        bos_token=llm.detokenize([bos], special=True).decode() if bos >= 0 else "",
        stop_token_ids=[eos] if eos >= 0 else None,
    ).to_chat_handler()
    llm._lightvt_thinking_handler = llm.chat_handler
    return True


def chat_completion(
    llm: Llama, system_prompt: Optional[str], user_prompt: str, *,
    temperature: float, max_tokens: Optional[int] = None, grammar: Optional[LlamaGrammar] = None,
) -> dict:
    if _configure_template(llm):
        if settings.get_thinking_enabled():
            instruction = "开启思考模式。请先思考，再按要求给出最终答案。"
            # llama.cpp 从首个 token 应用语法，仅在启用思考时改用生成后的格式校验。
            grammar = None
        else:
            instruction = "关闭思考模式。直接给出最终答案，不输出思考过程。"
        system_prompt = f"{system_prompt}\n{instruction}" if system_prompt else instruction

    messages = []
    if system_prompt:
        messages.append({"role": "system", "content": system_prompt})
    messages.append({"role": "user", "content": user_prompt})
    return llm.create_chat_completion(
        messages=messages, temperature=temperature,
        max_tokens=settings.get_max_tokens() if max_tokens is None else max_tokens,
        grammar=grammar,
    )
