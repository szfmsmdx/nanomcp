from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path

from nanomcp.cli import format_openai_http_error, load_dotenv, mask_secret, parse_dotenv


class OpenAIErrorFormattingTest(unittest.TestCase):
    def test_formats_insufficient_quota_without_traceback(self) -> None:
        body = json.dumps(
            {
                "error": {
                    "message": "You exceeded your current quota.",
                    "type": "insufficient_quota",
                    "param": None,
                    "code": "insufficient_quota",
                }
            }
        )

        formatted = format_openai_http_error(429, body)

        self.assertIn("OpenAI API quota is exhausted", formatted)
        self.assertIn("insufficient_quota", formatted)
        self.assertIn("not an MCP server failure", formatted)
        self.assertNotIn("Traceback", formatted)

    def test_load_dotenv_does_not_override_existing_environment(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "OPENAI_API_KEY=from-file",
                        "OPENAI_BASE_URL='http://localhost:8000/v1'",
                        "export NANOMCP_MODEL=gpt-4.1-mini",
                    ]
                ),
                encoding="utf-8",
            )

            old_values = {
                key: os.environ.get(key)
                for key in ("OPENAI_API_KEY", "OPENAI_BASE_URL", "NANOMCP_MODEL")
            }
            try:
                os.environ["OPENAI_API_KEY"] = "from-shell"
                os.environ.pop("OPENAI_BASE_URL", None)
                os.environ.pop("NANOMCP_MODEL", None)

                load_dotenv(env_path)

                self.assertEqual(os.environ["OPENAI_API_KEY"], "from-shell")
                self.assertEqual(os.environ["OPENAI_BASE_URL"], "http://localhost:8000/v1")
                self.assertEqual(os.environ["NANOMCP_MODEL"], "gpt-4.1-mini")
            finally:
                for key, value in old_values.items():
                    if value is None:
                        os.environ.pop(key, None)
                    else:
                        os.environ[key] = value

    def test_parse_dotenv_and_mask_secret(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            env_path = Path(tmpdir) / ".env"
            env_path.write_text(
                "\n".join(
                    [
                        "# comment",
                        "OPENAI_API_KEY='sk-1234567890'",
                        "export NANOMCP_MODEL=qwen-plus",
                    ]
                ),
                encoding="utf-8",
            )

            parsed = parse_dotenv(env_path)

            self.assertEqual(parsed["OPENAI_API_KEY"], "sk-1234567890")
            self.assertEqual(parsed["NANOMCP_MODEL"], "qwen-plus")
            self.assertEqual(mask_secret(parsed["OPENAI_API_KEY"]), "sk-1...7890 (len=13)")


if __name__ == "__main__":
    unittest.main()
