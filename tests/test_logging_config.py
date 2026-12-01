import contextlib
import io
import logging
import unittest
from unittest.mock import patch

from seekarr.config import load_app_config
from seekarr.utils.logging import setup_logging


class LoggingConfigTests(unittest.TestCase):
    def test_log_level_configuration(self):
        for value, expected in [(None, "INFO"), (" debug ", "DEBUG"), ("WARNING", "WARNING"), ("bad", "INFO")]:
            with self.subTest(value=value), patch.dict("os.environ", {}, clear=True):
                if value is not None:
                    with patch.dict("os.environ", {"SEEKARR_LOG_LEVEL": value}):
                        self.assertEqual(load_app_config().log_level, expected)
                else:
                    self.assertEqual(load_app_config().log_level, expected)

    def test_stream_routing_filtering_and_redaction(self):
        root = logging.getLogger()
        old_handlers, old_level = root.handlers[:], root.level
        out, err = io.StringIO(), io.StringIO()
        try:
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                setup_logging("INFO")
                root.debug("hidden")
                root.info("routine apikey=secret")
                root.warning("warning X-Api-Key: secret")
                root.error("failure")
        finally:
            root.handlers = old_handlers
            root.setLevel(old_level)
        self.assertIn("routine apikey=***", out.getvalue())
        self.assertNotIn("hidden", out.getvalue())
        self.assertNotIn("warning", out.getvalue())
        self.assertIn("warning X-Api-Key: ***", err.getvalue())
        self.assertIn("failure", err.getvalue())
        self.assertNotIn("routine", err.getvalue())
        self.assertNotIn("secret", out.getvalue() + err.getvalue())


if __name__ == "__main__":
    unittest.main()
