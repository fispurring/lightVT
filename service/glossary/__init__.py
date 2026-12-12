# lightVT/service/glossary/__init__.py
"""
术语表管理模块
"""

import json
import threading
from pathlib import Path
from typing import Callable, Dict, Optional
from ..log import get_logger
from .. import localization
from toolz import pipe
import utils
from service.glossary.ai_generator import generate_glossary_from_subtitle, ExtractionConfig

logger = get_logger("Glossary")


def load_glossary(filename: str) -> Dict[str, str]:
    """读取独立的用户术语表。"""
    glossary_path = Path(f"cache/{filename}")
    try:
        with glossary_path.open(encoding="utf-8") as stream:
            terms = json.load(stream)
        if not isinstance(terms, dict) or not all(isinstance(value, str) for value in terms.values()):
            raise ValueError("用户术语表必须为字符串映射")
        logger.info(f"已读取用户术语表，包含 {len(terms)} 个术语")
        return terms
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        logger.error(f"读取用户术语表失败: {error}")
        return {}


def save_glossary(filename: str, terms: Dict[str, str]) -> None:
    """保存用户在管理窗口中确认的术语表。"""
    glossary_path = Path(f"cache/{filename}")
    glossary_path.parent.mkdir(parents=True, exist_ok=True)
    with glossary_path.open("w", encoding="utf-8") as stream:
        json.dump(terms, stream, ensure_ascii=False, indent=2)
    logger.info(f"用户术语表已保存，包含 {len(terms)} 个术语")


def generate_glossary_prompt(source_text: str, terms: Dict[str, str], *,
                             log_fn: Optional[Callable[[str], None]] = None) -> str:
    """仅匹配当前翻译目标，保留术语的原始大小写。"""
    normalized_text = source_text.casefold()
    matches = [f"- {source} → {target}" for source, target in terms.items()
               if source and source.casefold() in normalized_text]
    if log_fn:
        log_fn(localization.get("log_glossary_matches").format(total=len(terms), count=len(matches)))
    if not matches:
        return ""
    return "\n【术语表】\n" + "\n".join(matches) + "\n"


def generate_from_subtitle_text(subtitle_text: str, target_language: str, model_path: str, n_gpu_layers: int = -1, 
                                stop_event: threading.Event = None, update_progress=None) -> Dict[str, str]:
    """从字幕文本智能生成术语表"""
    try:
        # 简化调用，不需要传入翻译函数
        config = ExtractionConfig(
            chunk_size=1000,          # 每片段2000字符
            min_term_frequency=2,     # 最少出现2次
            max_terms_per_chunk=15,   # 每片段最多15个术语
            min_term_length=3,        # 最小长度3个字符
            max_term_length=50        # 最大长度50个字符
        )
        
        # 直接调用，内部处理翻译
        generated_glossary = generate_glossary_from_subtitle(
            subtitle_text, 
            target_language, 
            model_path,
            config=config,
            stop_event=stop_event,
            n_gpu_layers=n_gpu_layers,
            update_progress=update_progress
        )
        
        logger.info(f"从字幕文本生成术语表完成，共 {len(generated_glossary)} 个术语")
        return generated_glossary
        
    except Exception as e:
        logger.error(f"从字幕文本生成术语表失败: {e}")
        return {}
    
def to_glossary_filename(file_path:str) -> str:
    """将文件路径转换为术语表文件名"""
    return pipe(file_path,
                utils.get_filename, 
                utils.string_to_base64)
