import sys
import unittest
from pathlib import Path


LIGHTVT_ROOT = Path(__file__).resolve().parents[1]
if str(LIGHTVT_ROOT) not in sys.path:
    sys.path.insert(0, str(LIGHTVT_ROOT))

from service.translator.prompt import subtitle as subtitle_prompt
from utils.grammars import json_array_to_subtitle_format


class SubtitleThinkingCleanupTest(unittest.TestCase):
    def setUp(self):
        self.context = [
            {"id": "10", "text": "Hello"},
            {"id": "11", "text": "World"},
        ]
        self.main_indices = [0, 1]

    def test_subtitle_prompts_allow_reasoning_before_final_array(self):
        translation_prompt = subtitle_prompt.generate_translation_prompt(
            self.context, self.main_indices
        )
        review_prompt = subtitle_prompt.generate_review_translation_prompt(
            self.context, self.main_indices, "[[10]]\nOld"
        )
        improved_prompt = subtitle_prompt.generate_improved_translation_prompt_with_recommendation(
            self.context, self.main_indices, "[[10]]\nOld", "Use natural wording."
        )

        for generated_prompt in (translation_prompt, review_prompt, improved_prompt):
            self.assertNotIn("/nothink", generated_prompt)
            self.assertNotIn("/no_think", generated_prompt)
        for generated_prompt in (translation_prompt, improved_prompt):
            self.assertIn("<translation>", generated_prompt)
            self.assertIn("</translation>", generated_prompt)

    def test_subtitle_prompts_do_not_include_placeholder_translation_examples(self):
        prompts = [
            subtitle_prompt.generate_translation_prompt(self.context, self.main_indices),
            subtitle_prompt.generate_review_translation_prompt(
                self.context, self.main_indices, "[[10]]\nOld"
            ),
            subtitle_prompt.generate_improved_translation_prompt_with_recommendation(
                self.context, self.main_indices, "[[10]]\nOld", "Use natural wording."
            ),
        ]

        for generated_prompt in prompts:
            self.assertNotIn("第1条翻译", generated_prompt)
            self.assertNotIn("第2条翻译", generated_prompt)
            self.assertIn("JSON 字符串数组", generated_prompt)
            self.assertIn("\\n", generated_prompt)

    def test_normal_json_array_to_subtitle_format(self):
        result = json_array_to_subtitle_format(
            '["Hello", "World"]', self.context, self.main_indices
        )

        self.assertEqual(result, "[[10]]\nHello\n[[11]]\nWorld")

    def test_only_decodes_the_final_translation_block(self):
        result = json_array_to_subtitle_format(
            '<think><translation>["draft"]</translation></think>\n'
            'Example: ["wrong"]\n<translation>\n```json\n["Hello","World"]\n```\n</translation>',
            self.context,
            self.main_indices,
        )
        self.assertEqual(result, "[[10]]\nHello\n[[11]]\nWorld")

    def test_rejects_unfinished_or_ambiguous_array(self):
        for response in ('<translation>["draft"]', 'Considering ["draft"] before translating'):
            with self.subTest(response=response), self.assertLogs("utils.grammars", level="WARNING"):
                self.assertEqual(json_array_to_subtitle_format(response, self.context, self.main_indices), "")

    def test_extracts_json_after_thinking_block(self):
        result = json_array_to_subtitle_format(
            '<think>\nAnalyze the subtitle.\n</think>\n["Hello", "World"]',
            self.context,
            self.main_indices,
        )

        self.assertEqual(result, "[[10]]\nHello\n[[11]]\nWorld")

    def test_cleans_thinking_inside_json_items(self):
        result = json_array_to_subtitle_format(
            '["<think>Analyze first.</think>Hello", "World"]',
            self.context,
            self.main_indices,
        )

        self.assertEqual(result, "[[10]]\nHello\n[[11]]\nWorld")

    def test_warns_and_truncates_unclosed_thinking_tag_inside_json_items(self):
        with self.assertLogs("utils.llm_utils", level="WARNING"):
            result = json_array_to_subtitle_format(
                '["Before <think>Analyze first.", "World"]',
                self.context,
                self.main_indices,
            )

        self.assertEqual(result, "[[10]]\nBefore\n[[11]]\nWorld")

    def test_preserves_translation_that_starts_with_analysis_word(self):
        result = json_array_to_subtitle_format(
            '["分析：这是关键线索", "World"]',
            self.context,
            self.main_indices,
        )

        self.assertEqual(result, "[[10]]\n分析：这是关键线索\n[[11]]\nWorld")

    def test_extracts_json_after_thinking_prefix(self):
        result = json_array_to_subtitle_format(
            'Thinking Process: analyze the target.\nOutput: ["Hello", "World"]',
            self.context,
            self.main_indices,
        )

        self.assertEqual(result, "[[10]]\nHello\n[[11]]\nWorld")

    def test_thinking_without_json_does_not_pollute_subtitles(self):
        with self.assertLogs("utils.grammars", level="WARNING"):
            result = json_array_to_subtitle_format(
                "<think>\nAnalyze the whole subtitle chunk.",
                self.context,
                self.main_indices,
            )

        self.assertEqual(result, "")

    def test_never_recovers_an_array_from_discarded_thinking(self):
        for response in ('<think>["draft"]', '<think>["draft"]</think>'):
            with self.subTest(response=response), self.assertLogs("utils.grammars", level="WARNING"):
                self.assertEqual(json_array_to_subtitle_format(response, self.context, self.main_indices), "")

    def test_implicit_thinking_start_before_array_and_inside_item(self):
        result = json_array_to_subtitle_format(
            'draft ["wrong"]</think>\n["Hello", "draft</think>World"]',
            self.context,
            self.main_indices,
        )
        self.assertEqual(result, "[[10]]\nHello\n[[11]]\nWorld")

    def test_thinking_only_item_requires_review_instead_of_shifting_subtitles(self):
        with self.assertLogs("utils.grammars", level="WARNING"):
            result = json_array_to_subtitle_format(
                '["<think>draft</think>", "World"]', self.context, self.main_indices
            )
        self.assertEqual(result, "")


if __name__ == "__main__":
    unittest.main()
