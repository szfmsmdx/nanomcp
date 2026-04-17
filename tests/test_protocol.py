from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest
from pathlib import Path
from typing import Any


ROOT = Path(__file__).resolve().parents[1]


class MCPServerTest(unittest.TestCase):
    def setUp(self) -> None:
        env = os.environ.copy()
        env["NANOMCP_FILE_ROOT"] = str(ROOT)
        self.process = subprocess.Popen(
            [sys.executable, "-m", "nanomcp.server"],
            cwd=ROOT,
            env=env,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        if self.process.stdin is not None:
            self.process.stdin.close()
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
        for stream in (self.process.stdout, self.process.stderr):
            if stream is not None:
                stream.close()

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        assert self.process.stdin is not None
        assert self.process.stdout is not None
        message_id = getattr(self, "_message_id", 0) + 1
        self._message_id = message_id
        self.process.stdin.write(
            json.dumps(
                {
                    "jsonrpc": "2.0",
                    "id": message_id,
                    "method": method,
                    "params": params or {},
                }
            )
            + "\n"
        )
        self.process.stdin.flush()
        return json.loads(self.process.stdout.readline())

    def test_initialize_and_list_tools(self) -> None:
        init = self.request(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "test", "version": "0"},
            },
        )
        self.assertEqual(init["result"]["serverInfo"]["name"], "nanomcp")

        listed = self.request("tools/list")
        names = {tool["name"] for tool in listed["result"]["tools"]}
        self.assertEqual(names, {"get_weather", "find_files", "get_current_datetime"})

    def test_call_weather(self) -> None:
        result = self.request(
            "tools/call",
            {"name": "get_weather", "arguments": {"location": "Shanghai"}},
        )
        text = result["result"]["content"][0]["text"]
        self.assertIn("Demo weather for Shanghai", text)

    def test_call_find_files(self) -> None:
        result = self.request(
            "tools/call",
            {"name": "find_files", "arguments": {"query": "pyproject.toml"}},
        )
        text = result["result"]["content"][0]["text"]
        self.assertIn(str(ROOT / "pyproject.toml"), text)

    def test_call_current_datetime(self) -> None:
        result = self.request(
            "tools/call",
            {
                "name": "get_current_datetime",
                "arguments": {"timezone": "Asia/Shanghai"},
            },
        )
        text = result["result"]["content"][0]["text"]
        self.assertIn("Current date and time for Asia/Shanghai", text)
        self.assertIn("- Date:", text)
        self.assertIn("- Weekday zh:", text)


if __name__ == "__main__":
    unittest.main()
