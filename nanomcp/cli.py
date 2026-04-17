from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
TRACKED_ENV_KEYS = (
    "OPENAI_API_KEY",
    "OPENAI_BASE_URL",
    "NANOMCP_MODEL",
    "NANOMCP_TIMEZONE",
    "NANOMCP_FILE_ROOT",
    "NANOMCP_LIVE_WEATHER",
)


class OpenAIAPIError(RuntimeError):
    pass


def parse_dotenv(path: Path) -> dict[str, str]:
    values: dict[str, str] = {}
    if not path.exists():
        return values

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line[len("export ") :].strip()
        if "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        value = value.strip()
        if not key:
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
            value = value[1:-1]
        values[key] = value
    return values


def load_dotenv(path: Path | None = None) -> None:
    env_path = path or PROJECT_ROOT / ".env"
    for key, value in parse_dotenv(env_path).items():
        os.environ.setdefault(key, value)


def mask_secret(value: str | None) -> str:
    if not value:
        return "<missing>"
    if len(value) <= 8:
        return f"<set len={len(value)}>"
    return f"{value[:4]}...{value[-4:]} (len={len(value)})"


def env_source(key: str, shell_env: dict[str, str], dotenv_values: dict[str, str]) -> str:
    if key in shell_env:
        return "shell"
    if key in dotenv_values:
        return ".env"
    return "default" if key != "OPENAI_API_KEY" else "missing"


class MCPProcess:
    def __init__(self) -> None:
        self._next_id = 1
        self._process: subprocess.Popen[str] | None = None

    def __enter__(self) -> "MCPProcess":
        self._process = subprocess.Popen(
            [sys.executable, "-m", "nanomcp.server"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
        )
        self.request(
            "initialize",
            {
                "protocolVersion": "2025-11-25",
                "capabilities": {},
                "clientInfo": {"name": "nanomcp-cli", "version": "0.1.0"},
            },
        )
        self.notify("notifications/initialized", {})
        return self

    def __exit__(self, exc_type: Any, exc: Any, traceback: Any) -> None:
        if self._process is None:
            return
        if self._process.stdin is not None:
            self._process.stdin.close()
        self._process.terminate()
        try:
            self._process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self._process.kill()
        for stream in (self._process.stdout, self._process.stderr):
            if stream is not None:
                stream.close()

    def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        self._write({"jsonrpc": "2.0", "method": method, "params": params or {}})

    def request(self, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
        request_id = self._next_id
        self._next_id += 1
        self._write(
            {
                "jsonrpc": "2.0",
                "id": request_id,
                "method": method,
                "params": params or {},
            }
        )

        response = self._read()
        if response.get("id") != request_id:
            raise RuntimeError(f"unexpected response id: {response}")
        if "error" in response:
            raise RuntimeError(response["error"])
        return response["result"]

    def list_tools(self) -> list[dict[str, Any]]:
        return self.request("tools/list").get("tools", [])

    def call_tool(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        return self.request("tools/call", {"name": name, "arguments": arguments})

    def _write(self, message: dict[str, Any]) -> None:
        process = self._require_process()
        assert process.stdin is not None
        process.stdin.write(json.dumps(message, ensure_ascii=False) + "\n")
        process.stdin.flush()

    def _read(self) -> dict[str, Any]:
        process = self._require_process()
        assert process.stdout is not None
        line = process.stdout.readline()
        if not line:
            stderr = ""
            if process.stderr is not None:
                stderr = process.stderr.read()
            raise RuntimeError(f"MCP server exited without a response. stderr={stderr}")
        return json.loads(line)

    def _require_process(self) -> subprocess.Popen[str]:
        if self._process is None:
            raise RuntimeError("MCP process is not running")
        return self._process


def openai_tools_from_mcp(tools: list[dict[str, Any]]) -> list[dict[str, Any]]:
    converted = []
    for tool in tools:
        converted.append(
            {
                "type": "function",
                "function": {
                    "name": tool["name"],
                    "description": tool.get("description", ""),
                    "parameters": tool.get("inputSchema", {"type": "object"}),
                },
            }
        )
    return converted


def chat_completion(
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None,
    model: str,
) -> dict[str, Any]:
    api_key = os.environ.get("OPENAI_API_KEY")
    if not api_key:
        raise OpenAIAPIError(
            "OPENAI_API_KEY is required for the chat command.\n"
            "Set it in .env or run: export OPENAI_API_KEY='your key'"
        )

    base_url = os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    payload: dict[str, Any] = {"model": model, "messages": messages}
    if tools:
        payload["tools"] = tools
        payload["tool_choice"] = "auto"

    request = urllib.request.Request(
        f"{base_url}/chat/completions",
        data=json.dumps(payload).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
        },
        method="POST",
    )

    try:
        with urllib.request.urlopen(request, timeout=60) as response:
            return json.loads(response.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise OpenAIAPIError(format_openai_http_error(exc.code, body)) from exc
    except urllib.error.URLError as exc:
        raise OpenAIAPIError(
            "OpenAI API network request failed.\n"
            f"- Reason: {exc.reason}\n"
            "- Check your network, proxy, OPENAI_BASE_URL, or try again later."
        ) from exc


def format_openai_http_error(status_code: int, body: str) -> str:
    parsed: dict[str, Any] = {}
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        payload = {}

    if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
        parsed = payload["error"]

    message = str(parsed.get("message") or body.strip() or "No error body returned.")
    error_type = parsed.get("type")
    error_code = parsed.get("code")

    if status_code == 429 and error_code == "insufficient_quota":
        title = "OpenAI API quota is exhausted (429 insufficient_quota)."
        hint = (
            "This is not an MCP server failure. The model request was rejected "
            "before any MCP tool call could run."
        )
        next_step = (
            "Check the billing/quota for the API key's project, use another key, "
            "or point OPENAI_BASE_URL at an OpenAI-compatible gateway."
        )
    elif status_code == 429:
        title = "OpenAI API rate limit was hit (429)."
        hint = "The model provider rejected the request due to rate limiting."
        next_step = "Wait and retry, choose a lower-traffic model, or use another project/key."
    elif status_code in {401, 403}:
        title = f"OpenAI API authentication/permission failed ({status_code})."
        hint = "The request reached the model API, but the key or project is not allowed."
        next_step = "Check OPENAI_API_KEY, project permissions, model access, and OPENAI_BASE_URL."
    else:
        title = f"OpenAI API request failed ({status_code})."
        hint = "The model API returned an error before the chat command could finish."
        next_step = "Check the error message, model name, OPENAI_BASE_URL, and API key."

    details = [title, f"- Detail: {message}", f"- Meaning: {hint}", f"- Next step: {next_step}"]
    if error_type:
        details.append(f"- Type: {error_type}")
    if error_code:
        details.append(f"- Code: {error_code}")
    return "\n".join(details)


def text_from_tool_result(result: dict[str, Any]) -> str:
    chunks = []
    for item in result.get("content", []):
        if item.get("type") == "text":
            chunks.append(item.get("text", ""))
    return "\n".join(chunks)


def run_chat(prompt: str, model: str, trace: bool) -> str:
    with MCPProcess() as mcp:
        mcp_tools = mcp.list_tools()
        openai_tools = openai_tools_from_mcp(mcp_tools)
        messages: list[dict[str, Any]] = [
            {
                "role": "system",
                "content": (
                    "You are a concise assistant. Use the provided tools when they "
                    "help answer weather, date/time/weekday, or local file questions. "
                    "Do not infer the current date, time, or weekday from model memory; "
                    "call get_current_datetime instead. After tool results, answer in "
                    "the user's language."
                ),
            },
            {"role": "user", "content": prompt},
        ]

        for _ in range(4):
            response = chat_completion(messages, openai_tools, model)
            message = response["choices"][0]["message"]
            tool_calls = message.get("tool_calls") or []

            if not tool_calls:
                return message.get("content") or ""

            messages.append(
                {
                    "role": "assistant",
                    "content": message.get("content"),
                    "tool_calls": tool_calls,
                }
            )

            for tool_call in tool_calls:
                if tool_call.get("type") != "function":
                    content = f"Unsupported tool call type: {tool_call.get('type')}"
                else:
                    name = tool_call["function"]["name"]
                    try:
                        arguments = json.loads(tool_call["function"].get("arguments") or "{}")
                    except json.JSONDecodeError as exc:
                        arguments = {}
                        content = f"Invalid tool arguments JSON: {exc}"
                    else:
                        if trace:
                            print(
                                f"[mcp] tools/call {name} {json.dumps(arguments, ensure_ascii=False)}",
                                file=sys.stderr,
                            )
                        content = text_from_tool_result(mcp.call_tool(name, arguments))

                messages.append(
                    {
                        "role": "tool",
                        "tool_call_id": tool_call["id"],
                        "content": content,
                    }
                )

        return "Stopped after 4 tool-call rounds."


def print_tool_result(result: dict[str, Any]) -> None:
    text = text_from_tool_result(result)
    if text:
        print(text)
    else:
        print(json.dumps(result, indent=2, ensure_ascii=False))


def run_doctor(shell_env: dict[str, str]) -> int:
    env_path = PROJECT_ROOT / ".env"
    dotenv_values = parse_dotenv(env_path)

    effective = {
        "OPENAI_API_KEY": os.environ.get("OPENAI_API_KEY"),
        "OPENAI_BASE_URL": os.environ.get("OPENAI_BASE_URL", "https://api.openai.com/v1"),
        "NANOMCP_MODEL": os.environ.get("NANOMCP_MODEL", "gpt-4.1-mini"),
        "NANOMCP_TIMEZONE": os.environ.get("NANOMCP_TIMEZONE", "Asia/Shanghai"),
        "NANOMCP_FILE_ROOT": os.environ.get("NANOMCP_FILE_ROOT", "~/Desktop"),
        "NANOMCP_LIVE_WEATHER": os.environ.get("NANOMCP_LIVE_WEATHER", "0"),
    }

    print("nanomcp doctor")
    print(f"- project: {PROJECT_ROOT}")
    print(f"- .env: {'found' if env_path.exists() else 'missing'} ({env_path})")
    print("- effective config:")
    for key in TRACKED_ENV_KEYS:
        value = effective[key]
        display = mask_secret(value) if key == "OPENAI_API_KEY" else value
        print(f"  - {key}: {display} [{env_source(key, shell_env, dotenv_values)}]")

    warnings = []
    for key in TRACKED_ENV_KEYS:
        if key in shell_env and key in dotenv_values and shell_env[key] != dotenv_values[key]:
            warnings.append(f"{key} is set in shell and .env; shell value wins.")

    if warnings:
        print("- warnings:")
        for warning in warnings:
            print(f"  - {warning}")

    try:
        with MCPProcess() as mcp:
            tool_names = [tool["name"] for tool in mcp.list_tools()]
    except Exception as exc:
        print("- mcp server: failed")
        print(f"  - {exc}")
        return 1

    print("- mcp server: ok")
    print(f"- tools: {', '.join(tool_names)}")
    print("- model api: not checked by default; run chat to exercise the gateway.")
    return 0


def parse_json_object(raw: str) -> dict[str, Any]:
    parsed = json.loads(raw)
    if not isinstance(parsed, dict):
        raise argparse.ArgumentTypeError("arguments must be a JSON object")
    return parsed


def main() -> None:
    shell_env = {key: os.environ[key] for key in TRACKED_ENV_KEYS if key in os.environ}
    load_dotenv()

    parser = argparse.ArgumentParser(description="Tiny hand-written MCP demo")
    subparsers = parser.add_subparsers(dest="command", required=True)

    subparsers.add_parser("doctor", help="Check .env config and local MCP server health")

    subparsers.add_parser("list-tools", help="List tools exposed by the MCP server")

    call_parser = subparsers.add_parser("call", help="Call one MCP tool directly")
    call_parser.add_argument("name", help="Tool name")
    call_parser.add_argument(
        "arguments",
        type=parse_json_object,
        help='Tool arguments as JSON, for example \'{"location":"Shanghai"}\'',
    )

    chat_parser = subparsers.add_parser("chat", help="Ask a model and let it use MCP tools")
    chat_parser.add_argument("prompt", help="User prompt")
    chat_parser.add_argument(
        "--model",
        default=os.environ.get("NANOMCP_MODEL", "gpt-4.1-mini"),
        help="OpenAI chat model. Defaults to NANOMCP_MODEL or gpt-4.1-mini.",
    )
    chat_parser.add_argument(
        "--no-trace",
        action="store_true",
        help="Do not print MCP tool-call trace lines to stderr.",
    )

    args = parser.parse_args()

    if args.command == "doctor":
        sys.exit(run_doctor(shell_env))

    if args.command == "list-tools":
        with MCPProcess() as mcp:
            print(json.dumps(mcp.list_tools(), indent=2, ensure_ascii=False))
        return

    if args.command == "call":
        with MCPProcess() as mcp:
            print_tool_result(mcp.call_tool(args.name, args.arguments))
        return

    if args.command == "chat":
        try:
            print(run_chat(args.prompt, args.model, trace=not args.no_trace))
        except OpenAIAPIError as exc:
            print(str(exc), file=sys.stderr)
            sys.exit(1)
        return


if __name__ == "__main__":
    main()
