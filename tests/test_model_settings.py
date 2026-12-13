import json
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock, patch


LIGHTVT_ROOT = Path(__file__).resolve().parents[1]
if str(LIGHTVT_ROOT) not in sys.path:
    sys.path.insert(0, str(LIGHTVT_ROOT))

from service.glossary import ai_generator
from service.llm import chat_completion
from service.translator import llm_helper
from utils import settings
from utils.llm_utils import completion_content


class ModelSettingsTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "config.json"
        state = patch.multiple(settings, _config={}, _config_file=str(self.path), _initialized=False)
        state.start()
        self.addCleanup(state.stop)

    def test_old_or_invalid_config_uses_defaults(self):
        for config in ({}, {"n_ctx": -1, "max_tokens": -2}, {"n_ctx": True, "max_tokens": "4096"}):
            with self.subTest(config=config):
                self.path.write_text(json.dumps(config), encoding="utf-8")
                settings.initialize()
                self.assertEqual(settings.get_n_ctx(), 32768)
                self.assertEqual(settings.get_max_tokens(), 16384)

    def test_unlimited_settings_round_trip(self):
        self.assertTrue(settings.update_values({"n_ctx": 4096, "max_tokens": 512}))
        self.assertTrue(settings.set_value("n_ctx", 0))
        self.assertTrue(settings.update_values({"max_tokens": -1}))
        self.assertTrue(settings.save())
        settings.reload()
        with patch.object(llm_helper, "Llama") as model:
            llm_helper.create_llm("model.gguf")
            self.assertEqual(model.call_args.kwargs["n_ctx"], 0)
        llm = Mock()
        llm.create_chat_completion.return_value = {"choices": [{"message": {"content": "[]"}}]}
        ai_generator._create_chat_completion("Extract", llm)
        self.assertEqual(llm.create_chat_completion.call_args.kwargs["max_tokens"], -1)

    def test_thinking_is_a_persisted_boolean_independent_of_reflection(self):
        for config in ({}, {"thinking_enabled": "false"}, {"thinking_enabled": 1}):
            self.path.write_text(json.dumps(config), encoding="utf-8")
            settings.initialize()
            self.assertIs(settings.get_thinking_enabled(), False)
        self.assertFalse(settings.set_thinking_enabled("true"))
        self.assertTrue(settings.set_reflection_enabled(False))
        for enabled in (True, False):
            self.assertTrue(settings.set_thinking_enabled(enabled))
            settings.reload()
            self.assertIs(settings.get_thinking_enabled(), enabled)
            self.assertIs(settings.get_reflection_enabled(), False)

    def test_only_final_channel_is_returned(self):
        for prefix, closing in (
            ("<|channel>thought\n", "<channel|>"),
            ("<|channel|>analysis<|message|>", "<|end|><|start|>assistant<|channel|>final<|message|>"),
        ):
            message = {"content": prefix + "draft"}
            response = {"choices": [{"message": message}]}
            self.assertEqual(completion_content(response), "")
            message["content"] += closing + '["译文"]'
            self.assertEqual(completion_content(response), '["译文"]')

    def test_unsupported_models_ignore_switch_and_keep_grammar(self):
        grammar = Mock()
        for template in (
            None, "{{ messages[0].content }}",
            "{# enable_thinking #}{{ messages[0].thinking }}",
            "{% set thinking = false %}{{ thinking }}",
            "{% if messages[0].role == 'assistant' %}<think>history</think>{% endif %}",
        ):
            with self.subTest(template=template):
                llm = Mock(chat_handler=None, chat_format="chat_template.default",
                           metadata={"tokenizer.chat_template": template})
                for enabled in (True, False):
                    settings.set_thinking_enabled(enabled)
                    chat_completion(llm, "Translate", "Hello", temperature=0.2, grammar=grammar)
                    request = llm.create_chat_completion.call_args.kwargs
                    self.assertEqual(request["messages"], [
                        {"role": "system", "content": "Translate"},
                        {"role": "user", "content": "Hello"},
                    ])
                    self.assertIs(request["grammar"], grammar)
                    self.assertIsNone(llm.chat_handler)
                    llm.token_eos.assert_not_called()

    def test_unknown_or_custom_handler_ignores_switch_without_system_prompt(self):
        settings.set_thinking_enabled(True)
        for handler in (None, Mock()):
            llm = Mock(chat_handler=handler, chat_format="custom" if handler is None else "chat_template.default",
                       metadata={"tokenizer.chat_template": "{{ enable_thinking }}"})
            grammar = Mock()
            chat_completion(llm, None, "Hello", temperature=0.2, grammar=grammar)
            request = llm.create_chat_completion.call_args.kwargs
            self.assertEqual(request["messages"], [{"role": "user", "content": "Hello"}])
            self.assertIs(request["grammar"], grammar)
            self.assertIs(llm.chat_handler, handler)

    def test_thinking_applies_to_translation_review_and_glossary_with_supported_template(self):
        lines = [{"id": "61", "text": "Hello"}]
        chunk = {"main": lines, "context": lines, "main_indices": [0]}
        llm = Mock(chat_handler=None, chat_format="chat_template.default",
                   metadata={"tokenizer.chat_template": "{{ enable_thinking }}"})
        llm.token_bos.return_value = -1
        llm.token_eos.return_value = 42
        llm.detokenize.return_value = b"<end>"
        for enabled in (True, False):
            settings.set_thinking_enabled(enabled)
            llm.reset_mock()
            prefix = "<think>draft</think>" if enabled else ""
            llm.create_chat_completion.side_effect = [
                {"choices": [{"message": {"content": prefix + text}}]}
                for text in ('["你好"]', '["你好"]', '建议', '["你好"]',
                             '<translation>你好</translation>', '建议', '<translation>你好</translation>', '["term"]')
            ]
            with patch.object(llm_helper.subtitle.localization, "get", return_value=""):
                sub, plain = llm_helper.subtitle, llm_helper.plain_text
                sub.translate_text(llm, chunk, "Translate", log_fn=Mock())
                sub.review_translation(llm, chunk, "", "Translate", log_fn=Mock())
                sub.ask_for_recommendation(llm, chunk, "你好", "中文", log_fn=Mock())
                sub.improve_translation_with_recommendation(llm, chunk, "你好", "建议", "Translate", log_fn=Mock())
                plain.translate_text(llm, "Hello", "Translate", log_fn=Mock())
                plain.ask_for_recommendation(llm, "Hello", "你好", "中文", log_fn=Mock())
                plain.improve_translation_with_recommendation(llm, "Hello", "你好", "建议", "Translate", log_fn=Mock())
                result = ai_generator._create_chat_completion("Extract", llm, system_prompt="Extract", grammar=Mock())
            self.assertEqual(result, '["term"]')
            for i, request in enumerate(llm.create_chat_completion.call_args_list):
                system, user = request.kwargs["messages"]
                self.assertIn("先思考" if enabled else "关闭思考", system["content"])
                self.assertNotIn("可以先思考", user["content"])
                if i in (0, 1, 7):
                    self.assertEqual(request.kwargs.get("grammar") is None, enabled)

    def test_zero_output_limit_is_also_unlimited(self):
        self.assertTrue(settings.set_value("max_tokens", 0))
        settings.reload()
        self.assertEqual(settings.get_max_tokens(), 0)

    def test_persisted_limits_apply_to_model_and_requests(self):
        settings.update_values({"n_ctx": 12288, "max_tokens": 2048})
        self.assertTrue(settings.save())
        settings.reload()
        with patch.object(llm_helper, "Llama") as model:
            llm_helper.create_llm("model.gguf")
            self.assertEqual(model.call_args.kwargs["n_ctx"], 12288)
            llm_helper.create_llm("model.gguf", n_ctx=4096)
            self.assertEqual(model.call_args.kwargs["n_ctx"], 4096)

        llm = Mock()
        message = {"content": "<translation>你好</translation>"}
        llm.create_chat_completion.return_value = {"choices": [{"message": message}]}
        with patch.object(llm_helper.plain_text.localization, "get", return_value=""):
            llm_helper.plain_text.translate_text(llm, "Hello", "Translate", log_fn=Mock())
            self.assertEqual(llm.create_chat_completion.call_args.kwargs["max_tokens"], 2048)
            llm_helper.plain_text.translate_text(llm, "Hello", "Translate", max_tokens=512, log_fn=Mock())
            self.assertEqual(llm.create_chat_completion.call_args.kwargs["max_tokens"], 512)

            message["content"] = '["你好"]'
            lines = [{"id": "1", "text": "Hello"}]
            chunk = {"main": lines, "context": lines, "main_indices": [0]}
            llm_helper.subtitle.translate_text(llm, chunk, "Translate", log_fn=Mock())
            self.assertEqual(llm.create_chat_completion.call_args.kwargs["max_tokens"], 2048)

        ai_generator._create_chat_completion("Extract", llm)
        self.assertEqual(llm.create_chat_completion.call_args.kwargs["max_tokens"], 2048)
