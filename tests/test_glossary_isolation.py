import json
import sys
import threading
import unittest
from importlib import import_module
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch


LIGHTVT_ROOT = Path(__file__).resolve().parents[1]
if str(LIGHTVT_ROOT) not in sys.path:
    sys.path.insert(0, str(LIGHTVT_ROOT))

import main
from interface import process_file
from service import glossary, localization, translator
from service.glossary import ai_generator


def completion(content):
    return {"choices": [{"message": {"content": content}}]}


def subtitles(*texts):
    return "\n\n".join(
        f"{index}\n00:00:00,000 --> 00:00:01,000\n{text}"
        for index, text in enumerate(texts, 1)
    )


def prompts(model):
    return [call.kwargs["messages"][1]["content"] for call in model.create_chat_completion.call_args_list]


class GlossaryIsolationTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.output = self.root / "output.srt"
        self.logs = []
        self.start_patch(patch.multiple(localization, _lang="zh-CN", _config_dir="",
                                        _translations=None, _default_translations=None))
        localization.init("zh-CN", str(LIGHTVT_ROOT / "assets/localization"))
        self.start_patch(patch.object(glossary, "Path", side_effect=lambda path: self.root / path))
        self.start_patch(patch.object(translator, "time"))
        self.create_model = self.start_patch(patch.object(translator.llm_helper, "create_llm"))
        self.model = self.create_model.return_value
        self.model.create_chat_completion.return_value = completion('["丹"]')
        self.start_patch(patch.object(ai_generator, "Llama"))

    def start_patch(self, patcher):
        self.addCleanup(patcher.stop)
        return patcher.start()

    def translate(self, text, **kwargs):
        result = translator.translate_srt_text(
            text, str(self.output), "model.gguf", "英语", "中文（简体）",
            log_fn=self.logs.append, **kwargs
        )
        self.assertTrue(result, self.logs)

    def test_generated_terms_survive_editor_and_interleaved_task(self):
        source = self.root / "clip.srt"
        source.write_text(subtitles(*(["DAN"] * 11)), encoding="utf-8")
        filename = glossary.to_glossary_filename(str(source))
        glossary.save_glossary(filename, {})
        other_model = Mock()
        other_model.create_chat_completion.return_value = completion('["另一个译名"]')
        self.create_model.side_effect = [self.model, other_model]

        def edit_during_translation(**kwargs):
            editor_terms = glossary.load_glossary(filename)
            self.assertEqual(editor_terms, {})
            editor_terms["Dan"] = "另一个译名"
            glossary.save_glossary(filename, editor_terms)
            result = translator.translate_srt_text(
                subtitles("Dan"), str(self.root / "other.srt"), "model.gguf", "英语", "中文（简体）",
                user_terms=glossary.load_glossary(filename), reflection_enabled=False, log_fn=self.logs.append
            )
            self.assertTrue(result)
            editor_terms.clear()
            glossary.save_glossary(filename, editor_terms)
            self.model.create_chat_completion.side_effect = None
            return completion(json.dumps(["丹"] * 10))

        self.model.create_chat_completion.side_effect = edit_during_translation
        with patch.object(glossary, "generate_from_subtitle_text", return_value={"dan": "丹"}) as generate:
            self.assertTrue(process_file({"input": str(source), "output": str(self.output),
                                          "log_callback": self.logs.append}), self.logs)
        generate.assert_called_once()
        self.assertEqual(glossary.load_glossary(filename), {})
        self.assertIn("- Dan → 另一个译名", prompts(other_model)[0])
        self.assertEqual(len(prompts(self.model)), 2)
        for prompt in prompts(self.model):
            self.assertIn("- dan → 丹", prompt)
            self.assertNotIn("另一个译名", prompt)
        self.assertIn("当前任务使用自动生成的术语表，共 1 个术语", self.logs)

    def test_user_snapshot_and_target_only_terms_in_all_subtitle_stages(self):
        terms = {"Dan": "丹", "ALICE": "爱丽丝", "1": "编号"}
        self.model.create_chat_completion.side_effect = [completion(text) for text in (
            '["丹"]', '建议', '["丹"]', '["丹", "来了"]', '["爱丽丝"]', '建议', '["爱丽丝"]'
        )]

        def clear_original(*args):
            terms.clear()
            return self.model

        self.create_model.side_effect = clear_original
        with patch.object(glossary, "generate_from_subtitle_text") as generate, \
                patch.object(translator.llm_helper.subtitle, "LlamaGrammar"):
            self.translate(subtitles("DAN", "arrived", "Alice"), chunk_size=2, context_size=1,
                           user_terms=terms, reflection_enabled=True)
        generate.assert_not_called()
        messages = prompts(self.model)
        self.assertEqual(len(messages), 7)
        for index, message in enumerate(messages):
            self.assertEqual(message.count("【术语表】"), 1)
            self.assertNotIn("- 1 → 编号", message)
            self.assertEqual("- Dan → 丹" in message, index < 4)
            self.assertEqual("- ALICE → 爱丽丝" in message, index >= 4)
        self.assertEqual(self.logs.count("术语表：共 3 个，当前块命中 1 个"), 2)
        self.assertIn("当前任务使用用户术语表，共 3 个术语", self.logs)

    def test_plain_text_reflection_uses_saved_terms(self):
        source = self.root / "story.txt"
        source.write_text("dan.", encoding="utf-8")
        glossary.save_glossary(glossary.to_glossary_filename(str(source)), {"Dan": "丹", "Joe": "乔"})
        self.model.create_chat_completion.side_effect = [completion(text) for text in (
            '<translation>丹</translation>', '建议', '<translation>丹。</translation>'
        )]
        with patch.object(glossary, "generate_from_subtitle_text") as generate:
            self.assertTrue(process_file({"input": str(source), "output": str(self.output),
                                          "processing_mode": "translate_plain_text", "reflection_enabled": True,
                                          "log_callback": self.logs.append}), self.logs)
        generate.assert_not_called()
        self.assertEqual(len(prompts(self.model)), 3)
        for message in prompts(self.model):
            self.assertIn("- Dan → 丹", message)
            self.assertNotIn("- Joe → 乔", message)

    def test_video_uses_original_filename(self):
        glossary.save_glossary(glossary.to_glossary_filename("clip.mp4"), {"Dan": "丹"})
        with patch.object(import_module("interface.process_file"), "extract_subtitles", return_value=subtitles("Dan")):
            self.assertTrue(process_file({"input": "clip.mp4", "output": str(self.output),
                                          "log_callback": self.logs.append}), self.logs)
        self.assertIn("- Dan → 丹", prompts(self.model)[0])

    def test_cli_generates_without_stop_event_and_does_not_write_cache(self):
        source = self.root / "story.txt"
        source.write_text("Dan and Dan.", encoding="utf-8")
        self.model.create_chat_completion.return_value = completion('<translation>丹和丹。</translation>')
        with patch.object(sys, "argv", ["main.py", "-i", str(source), "-o", str(self.output), "-m", "model.gguf"]), \
                patch.object(ai_generator, "extract_terms_from_chunk", return_value=["dan"]), \
                patch.object(ai_generator, "translate_terms_with_context", return_value={"dan": "丹"}) as generate:
            main.main()
        generate.assert_called_once()
        self.assertIn("- dan → 丹", prompts(self.model)[0])
        self.assertFalse((self.root / "cache").exists())
        self.assertEqual(self.output.read_text(encoding="utf-8"), "丹和丹。")

    def test_failed_or_empty_generation_continues_without_terms(self):
        with patch.object(glossary, "generate_glossary_from_subtitle", side_effect=[RuntimeError("failed"), {}]):
            for _ in range(2):
                self.translate(subtitles("Dan"), reflection_enabled=False)
        self.assertEqual(self.logs.count(localization.get("log_glossary_unavailable")), 2)
        for message in prompts(self.model):
            self.assertNotIn("【术语表】", message)

    def test_no_match_is_distinct_from_an_empty_glossary(self):
        self.translate(subtitles("Hello"), user_terms={"Dan": "丹"}, reflection_enabled=False)
        self.assertIn("术语表：共 1 个，当前块命中 0 个", self.logs)
        self.assertNotIn("【术语表】", prompts(self.model)[0])

    def test_glossary_progress_counts_only_real_batches(self):
        with patch.object(ai_generator, "LlamaGrammar"), \
                patch.object(ai_generator, "_create_chat_completion", return_value='{"dan":"丹"}'):
            for count, batches in ((0, 0), (1, 1), (10, 1), (11, 2), (50, 5), (51, 6)):
                with self.subTest(count=count):
                    progress = Mock()
                    ai_generator.translate_terms_with_context(
                        ["dan"] * count, {}, "中文（简体）", Mock(), threading.Event(), progress
                    )
                    self.assertEqual(
                        [call.args[0] for call in progress.call_args_list],
                        [f"第 {index}/{batches} 批术语翻译完成" for index in range(1, batches + 1)]
                    )
                    self.assertAlmostEqual(sum(call.args[1] for call in progress.call_args_list),
                                           0.3 if batches else 0)

    def test_single_empty_subtitle_retries_with_terms_and_reports_reason(self):
        truncated = completion('["未完成')
        truncated["choices"][0]["finish_reason"] = "length"
        for response, reason in (
            (truncated, "translation_limit_reached"),
            (completion(None), "translation_empty_response"),
            (completion("not JSON"), "translation_invalid_subtitles"),
            (completion('["  "]'), "translation_invalid_subtitles"),
        ):
            with self.subTest(reason=reason), patch.object(translator.llm_helper.subtitle, "LlamaGrammar"):
                self.logs.clear()
                self.model.reset_mock()
                self.model.create_chat_completion.side_effect = [response, completion('["丹"]')]
                self.translate(subtitles("Dan"), user_terms={"Dan": "丹", "Alice": "爱丽丝"})
                requests = prompts(self.model)
                self.assertEqual(len(requests), 2)
                self.assertIn("错误译文", requests[1])
                self.assertIn("- Dan → 丹", requests[1])
                self.assertNotIn("- Alice → 爱丽丝", requests[1])
                failure = localization.get("msg_translation_failed").format(reason=localization.get(reason))
                self.assertLess(self.logs.index(failure), self.logs.index(localization.get("msg_translation_retrying")))
                self.assertTrue(any("重试成功" in message for message in self.logs))
                self.assertFalse(any("翻译完成!" in message for message in self.logs))
                self.assertIn("丹", self.output.read_text(encoding="utf-8"))

    def test_subtitle_generation_and_retry_require_one_string_per_target(self):
        truncated = completion('["未完成')
        truncated["choices"][0]["finish_reason"] = "length"
        self.model.create_chat_completion.side_effect = [
            truncated, completion('["丹", "来了"]'), completion('["再见"]')
        ]
        with patch.object(translator.llm_helper.subtitle, "LlamaGrammar") as grammar, \
                patch.object(translator.utils.settings, "get_thinking_enabled", return_value=False):
            self.translate(subtitles("Dan", "arrived", "Bye"), chunk_size=2, context_size=1,
                           user_terms={"Dan": "丹"}, reflection_enabled=False)
        self.assertEqual(grammar.from_string.call_count, 3)
        for request, rule, count in zip(self.model.create_chat_completion.call_args_list,
                                        grammar.from_string.call_args_list, (2, 2, 1)):
            self.assertIs(request.kwargs["grammar"], grammar.from_string.return_value)
            root = rule.args[0].strip().splitlines()[0]
            self.assertEqual(root.count("string"), count)
            self.assertNotIn("?", root)
        self.assertNotIn("(翻译缺失)", self.output.read_text(encoding="utf-8"))

    def test_failed_review_marks_only_failed_chunk_and_continues(self):
        source = subtitles("Hello", "there", "Dan", "Alice", "Goodbye").replace(
            "5\n00:00:00,000 --> 00:00:01,000", "15\n00:00:08,000 --> 00:00:09,000")
        truncated = completion('["未完成')
        truncated["choices"][0]["finish_reason"] = "length"
        for retry in ('[]', '["丹"]', '["丹", ""]'):
            with self.subTest(retry=retry), patch.object(translator.llm_helper.subtitle, "LlamaGrammar"):
                self.logs.clear()
                self.model.reset_mock()
                self.model.create_chat_completion.side_effect = [
                    completion('["你好", "呀"]'), truncated, completion(retry), completion('["再见"]')
                ]
                self.translate(source, chunk_size=2, user_terms={"Dan": "丹"}, reflection_enabled=False)
                self.assertEqual(len(prompts(self.model)), 4)
                expected = translator.parse_srt(source)
                for item, text in zip(expected, ["你好", "呀", "(翻译缺失)", "(翻译缺失)", "再见"]):
                    item["text"] = text
                self.assertEqual(translator.parse_srt(self.output.read_text(encoding="utf-8")), expected)
                self.assertTrue(any("重试失败" in message and "3-4" in message for message in self.logs))
                self.assertIn("2 (3-4)", self.logs[-1])
                self.assertFalse(any("已停止翻译" in message for message in self.logs))

    def test_failed_reviews_summarize_real_ids_including_last_chunk(self):
        source = subtitles("Dan", "Alice", "Bye").replace("3\n00:", "17\n00:")
        self.model.create_chat_completion.side_effect = [
            completion('["丹"]'), completion("not JSON"), completion(""), completion("[]")
        ]
        with patch.object(translator.llm_helper.subtitle, "LlamaGrammar"):
            self.translate(source, chunk_size=2, user_terms={"Dan": "丹"}, reflection_enabled=False)
        self.assertEqual(self.output.read_text(encoding="utf-8").count("(翻译缺失)"), 3)
        self.assertIn("1 (1-2)", self.logs[-1])
        self.assertIn("2 (17)", self.logs[-1])

    def test_plain_text_retries_once_with_same_glossary(self):
        source = self.root / "story.txt"
        source.write_text("Dan.", encoding="utf-8")
        for retry, success in (("<translation>丹。</translation>", True), ("", False)):
            with self.subTest(success=success):
                self.logs.clear()
                self.model.reset_mock()
                self.model.create_chat_completion.side_effect = [completion(""), completion(retry)]
                result = translator.translate_plain_text_file(
                    str(source), str(self.output), "model.gguf", "英语", "中文（简体）",
                    user_terms={"Dan": "丹"}, log_fn=self.logs.append
                )
                self.assertEqual(result, success)
                self.assertEqual(len(prompts(self.model)), 2)
                self.assertIn("- Dan → 丹", prompts(self.model)[1])
                self.assertEqual(self.logs.count(localization.get("msg_translation_retrying")), 1)
                status = "重试成功" if success else "重试失败"
                self.assertTrue(any(status in message for message in self.logs))

    def test_cancel_during_last_chunk_skips_reflection_and_output(self):
        stop_event = threading.Event()

        def cancel(**kwargs):
            stop_event.set()
            return completion('["丹"]')

        self.model.create_chat_completion.side_effect = cancel
        result = translator.translate_srt_text(
            subtitles("Dan"), str(self.output), "model.gguf", "英语", "中文（简体）",
            user_terms={"Dan": "丹"}, reflection_enabled=True, stop_event=stop_event, log_fn=self.logs.append
        )
        self.assertFalse(result)
        self.model.create_chat_completion.assert_called_once()
        self.assertFalse(self.output.exists())

    def test_cancel_during_generation_stops_before_model_initialization(self):
        stop_event = threading.Event()

        def cancel(*args, **kwargs):
            stop_event.set()
            return {}

        with patch.object(glossary, "generate_from_subtitle_text", side_effect=cancel):
            result = translator.translate_srt_text(
                subtitles("Dan"), str(self.output), "model.gguf", "英语", "中文（简体）",
                stop_event=stop_event, log_fn=self.logs.append
            )
        self.assertFalse(result)
        self.create_model.assert_not_called()
        self.assertFalse(self.output.exists())
        self.assertIn(localization.get("log_processing_stopped"), self.logs)
