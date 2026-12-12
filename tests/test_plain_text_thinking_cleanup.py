import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch


LIGHTVT_ROOT = Path(__file__).resolve().parents[1]
if str(LIGHTVT_ROOT) not in sys.path:
    sys.path.insert(0, str(LIGHTVT_ROOT))

from service.translator.llm_helper import plain_text


class PlainTextThinkingCleanupTest(unittest.TestCase):
    def setUp(self):
        self.llm = Mock()
        self.message = {}
        self.llm.create_chat_completion.return_value = {"choices": [{"message": self.message}]}
        localization = patch.object(plain_text.localization, "get", return_value="message")
        localization.start()
        self.addCleanup(localization.stop)

    def translate(self, content):
        self.message["content"] = content
        return plain_text.translate_text(self.llm, "Hello", "Translate", log_fn=Mock())

    def test_returns_only_final_translation(self):
        for content in (
            "草稿\n<translation>你好</translation>\n说明",
            "<think><translation>草稿</translation></think><translation>你好</translation>",
            "Thinking Process: draft\n<translation>你好</translation>",
            "draft\nFinal Answer: 你好",
            "<THINK>first\nsecond</THINK>\n你好",
            "first\nsecond</think>\n你好",
            "Thinking Process: draft\nFinal Answer: 你好",
            "**Thinking Process:** tentative translation: draft\n**Final Answer:** 你好",
            "思考过程：草稿\n最终译文：你好",
        ):
            with self.subTest(content=content):
                self.assertEqual(self.translate(content), "你好")

    def test_plain_text_prompts_allow_thinking(self):
        self.translate("<translation>你好</translation>")
        plain_text.improve_translation_with_recommendation(
            self.llm, "Hello", "你好", "Improve", "Translate", log_fn=Mock()
        )
        for request in self.llm.create_chat_completion.call_args_list:
            prompt = request.kwargs["messages"][-1]["content"]
            self.assertNotIn("/no_think", prompt)
            self.assertNotIn("/nothink", prompt)
            self.assertIn("<translation>", prompt)
            self.assertIn("</translation>", prompt)

    def test_truncated_translation_does_not_return_draft(self):
        with self.assertRaises(ValueError):
            self.translate("draft<translation>未完成")
        self.llm.create_chat_completion.return_value["choices"][0]["finish_reason"] = "length"
        with self.assertRaises(ValueError):
            self.translate("draft without final answer")

    def test_preserves_normal_translation_and_ignores_separate_reasoning(self):
        self.message["reasoning_content"] = "draft"
        text = "分析：这是关键线索。\n注意：不要遗漏。"
        self.assertEqual(self.translate(text), text)

    def test_missing_translation_fails_instead_of_saving_thoughts(self):
        for content in ("<think>draft", "<think>draft</think>", "Thinking Process: draft", "unmarked draft", None):
            with self.subTest(content=content), self.assertRaises(ValueError):
                self.translate(content)

    def test_improvement_preserves_text_or_falls_back_to_initial_translation(self):
        for content, expected in (
            ("draft</think>分析：结果", "分析：结果"),
            ("draft<translation>改译</translation>", "改译"),
            ("<think>draft", "初译"),
            ("unmarked draft", "初译"),
        ):
            with self.subTest(content=content):
                self.message["content"] = content
                result = plain_text.improve_translation_with_recommendation(
                    self.llm, "Hello", "初译", "Improve", "Translate", log_fn=Mock()
                )
                self.assertEqual(result, expected)
