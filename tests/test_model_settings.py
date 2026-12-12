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
from service.translator import llm_helper
from utils import settings


class ModelSettingsTest(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "config.json"
        state = patch.multiple(settings, _config={}, _config_file=str(self.path), _initialized=False)
        state.start()
        self.addCleanup(state.stop)

    def test_old_or_invalid_config_uses_defaults(self):
        for config in ({}, {"n_ctx": 0, "max_tokens": -1}, {"n_ctx": True, "max_tokens": "4096"}):
            with self.subTest(config=config):
                self.path.write_text(json.dumps(config), encoding="utf-8")
                settings.initialize()
                self.assertEqual(settings.get_n_ctx(), 16384)
                self.assertEqual(settings.get_max_tokens(), 8192)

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
