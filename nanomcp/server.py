from __future__ import annotations

import fnmatch
import hashlib
import json
import os
import sys
import urllib.parse
import urllib.request
from datetime import date, datetime
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


PROTOCOL_VERSION = "2025-11-25"


class ToolError(Exception):
    pass


TOOLS: list[dict[str, Any]] = [
    {
        "name": "get_weather",
        "title": "Weather lookup",
        "description": (
            "Get current weather for a city. By default this returns deterministic "
            "demo data. Set NANOMCP_LIVE_WEATHER=1 to try wttr.in."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "location": {
                    "type": "string",
                    "description": "City or place name, for example Shanghai.",
                },
                "unit": {
                    "type": "string",
                    "enum": ["celsius", "fahrenheit"],
                    "description": "Temperature unit.",
                    "default": "celsius",
                },
            },
            "required": ["location"],
            "additionalProperties": False,
        },
    },
    {
        "name": "find_files",
        "title": "Local file finder",
        "description": (
            "Find local files by name under the allowed root. The default root is "
            "~/Desktop. Set NANOMCP_FILE_ROOT to change it."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "query": {
                    "type": "string",
                    "description": "Filename substring or glob pattern, such as *.pdf.",
                },
                "root": {
                    "type": "string",
                    "description": "Optional subdirectory under NANOMCP_FILE_ROOT.",
                },
                "max_results": {
                    "type": "integer",
                    "minimum": 1,
                    "maximum": 100,
                    "default": 20,
                },
            },
            "required": ["query"],
            "additionalProperties": False,
        },
    },
    {
        "name": "get_current_datetime",
        "title": "Current date and time",
        "description": (
            "Get the current date, time, and weekday. Use this for questions about "
            "today, current time, current date, or weekday."
        ),
        "inputSchema": {
            "type": "object",
            "properties": {
                "timezone": {
                    "type": "string",
                    "description": (
                        "IANA timezone name, such as Asia/Shanghai or America/New_York. "
                        "Defaults to NANOMCP_TIMEZONE or Asia/Shanghai."
                    ),
                    "default": "Asia/Shanghai",
                }
            },
            "additionalProperties": False,
        },
    },
]


def write_message(message: dict[str, Any] | list[dict[str, Any]]) -> None:
    sys.stdout.write(json.dumps(message, ensure_ascii=False, separators=(",", ":")) + "\n")
    sys.stdout.flush()


def error_response(
    request_id: Any,
    code: int,
    message: str,
    data: Any | None = None,
) -> dict[str, Any]:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}


def result_response(request_id: Any, result: dict[str, Any]) -> dict[str, Any]:
    return {"jsonrpc": "2.0", "id": request_id, "result": result}


def initialize() -> dict[str, Any]:
    return {
        "protocolVersion": PROTOCOL_VERSION,
        "capabilities": {"tools": {"listChanged": False}},
        "serverInfo": {"name": "nanomcp", "version": "0.1.0"},
    }


def tool_result(text: str, is_error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": is_error}


def call_tool(name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    try:
        if name == "get_weather":
            return tool_result(get_weather(arguments))
        if name == "find_files":
            return tool_result(find_files(arguments))
        if name == "get_current_datetime":
            return tool_result(get_current_datetime(arguments))
        return tool_result(f"Unknown tool: {name}", is_error=True)
    except ToolError as exc:
        return tool_result(str(exc), is_error=True)
    except Exception as exc:
        return tool_result(f"Tool failed: {exc}", is_error=True)


def get_weather(arguments: dict[str, Any]) -> str:
    location = str(arguments.get("location", "")).strip()
    if not location:
        raise ToolError("location is required")

    unit = str(arguments.get("unit", "celsius"))
    if unit not in {"celsius", "fahrenheit"}:
        raise ToolError("unit must be celsius or fahrenheit")

    if os.environ.get("NANOMCP_LIVE_WEATHER") == "1":
        try:
            return live_weather(location, unit)
        except Exception as exc:
            offline = offline_weather(location, unit)
            return f"Live weather lookup failed ({exc}).\n\n{offline}"

    return offline_weather(location, unit)


def live_weather(location: str, unit: str) -> str:
    encoded = urllib.parse.quote(location)
    url = f"https://wttr.in/{encoded}?format=j1"
    request = urllib.request.Request(url, headers={"User-Agent": "nanomcp/0.1"})
    with urllib.request.urlopen(request, timeout=5) as response:
        payload = json.loads(response.read().decode("utf-8"))

    current = payload["current_condition"][0]
    temp_key = "temp_C" if unit == "celsius" else "temp_F"
    suffix = "C" if unit == "celsius" else "F"
    condition = current["weatherDesc"][0]["value"]
    humidity = current.get("humidity", "unknown")
    wind = current.get("windspeedKmph", "unknown")
    return (
        f"Live weather for {location} from wttr.in:\n"
        f"- Temperature: {current[temp_key]}°{suffix}\n"
        f"- Condition: {condition}\n"
        f"- Humidity: {humidity}%\n"
        f"- Wind: {wind} km/h"
    )


def offline_weather(location: str, unit: str) -> str:
    seed = f"{location.lower()}:{date.today().isoformat()}".encode("utf-8")
    digest = hashlib.sha256(seed).digest()
    celsius = 6 + digest[0] % 29
    humidity = 35 + digest[1] % 55
    conditions = ["sunny", "cloudy", "light rain", "windy", "hazy", "clear"]
    condition = conditions[digest[2] % len(conditions)]

    if unit == "fahrenheit":
        temperature = round(celsius * 9 / 5 + 32)
        suffix = "F"
    else:
        temperature = celsius
        suffix = "C"

    return (
        f"Demo weather for {location}:\n"
        f"- Temperature: {temperature}°{suffix}\n"
        f"- Condition: {condition}\n"
        f"- Humidity: {humidity}%\n"
        "\nThis is deterministic demo data. Set NANOMCP_LIVE_WEATHER=1 "
        "to try a live wttr.in lookup."
    )


def get_current_datetime(arguments: dict[str, Any]) -> str:
    timezone_name = str(
        arguments.get("timezone") or os.environ.get("NANOMCP_TIMEZONE", "Asia/Shanghai")
    ).strip()
    if not timezone_name:
        timezone_name = "Asia/Shanghai"

    try:
        timezone = ZoneInfo(timezone_name)
    except ZoneInfoNotFoundError as exc:
        raise ToolError(f"unknown timezone: {timezone_name}") from exc

    now = datetime.now(timezone)
    weekdays_zh = ["星期一", "星期二", "星期三", "星期四", "星期五", "星期六", "星期日"]

    return (
        f"Current date and time for {timezone_name}:\n"
        f"- Date: {now.date().isoformat()}\n"
        f"- Time: {now.strftime('%H:%M:%S')}\n"
        f"- Weekday: {now.strftime('%A')}\n"
        f"- Weekday zh: {weekdays_zh[now.weekday()]}\n"
        f"- UTC offset: {now.strftime('%z')}"
    )


def allowed_root() -> Path:
    default_root = Path.home() / "Desktop"
    configured = os.environ.get("NANOMCP_FILE_ROOT", str(default_root))
    return Path(configured).expanduser().resolve()


def search_root(root_arg: Any) -> Path:
    base = allowed_root()
    if root_arg is None or str(root_arg).strip() == "":
        root = base
    else:
        candidate = Path(str(root_arg)).expanduser()
        root = candidate if candidate.is_absolute() else base / candidate
        root = root.resolve()

    try:
        root.relative_to(base)
    except ValueError as exc:
        raise ToolError(f"root must be inside allowed root: {base}") from exc

    if not root.exists():
        raise ToolError(f"root does not exist: {root}")
    if not root.is_dir():
        raise ToolError(f"root is not a directory: {root}")
    return root


def find_files(arguments: dict[str, Any]) -> str:
    query = str(arguments.get("query", "")).strip()
    if not query:
        raise ToolError("query is required")

    root = search_root(arguments.get("root"))
    max_results = clamp_int(arguments.get("max_results", 20), 1, 100)
    query_lower = query.lower()
    use_glob = any(char in query for char in "*?[]")

    matches: list[str] = []
    visited = 0
    limit = 20_000

    for current, dirs, files in os.walk(root):
        dirs[:] = [
            d
            for d in dirs
            if d not in {".git", "__pycache__", "node_modules"}
            and not d.startswith(".")
        ]
        visited += len(files)

        for filename in files:
            filename_lower = filename.lower()
            if use_glob:
                ok = fnmatch.fnmatch(filename_lower, query_lower)
            else:
                ok = query_lower in filename_lower
            if ok:
                path = Path(current) / filename
                matches.append(str(path))
                if len(matches) >= max_results:
                    return format_file_matches(query, root, matches, truncated=True)

        if visited >= limit:
            return format_file_matches(query, root, matches, truncated=True)

    return format_file_matches(query, root, matches, truncated=False)


def clamp_int(value: Any, minimum: int, maximum: int) -> int:
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        parsed = minimum
    return max(minimum, min(maximum, parsed))


def format_file_matches(
    query: str,
    root: Path,
    matches: list[str],
    truncated: bool,
) -> str:
    if not matches:
        return f"No files matching {query!r} under {root}."

    lines = [f"Files matching {query!r} under {root}:"]
    lines.extend(f"- {path}" for path in matches)
    if truncated:
        lines.append("- Search stopped after reaching the result or scan limit.")
    return "\n".join(lines)


def handle_request(message: dict[str, Any]) -> dict[str, Any] | None:
    request_id = message.get("id")
    method = message.get("method")
    params = message.get("params") or {}

    if "id" not in message:
        return None
    if message.get("jsonrpc") != "2.0" or not isinstance(method, str):
        return error_response(request_id, -32600, "Invalid Request")

    if method == "initialize":
        return result_response(request_id, initialize())
    if method == "ping":
        return result_response(request_id, {})
    if method == "tools/list":
        return result_response(request_id, {"tools": TOOLS})
    if method == "tools/call":
        if not isinstance(params, dict):
            return error_response(request_id, -32602, "Invalid params")
        name = params.get("name")
        arguments = params.get("arguments") or {}
        if not isinstance(name, str) or not isinstance(arguments, dict):
            return error_response(request_id, -32602, "Invalid tool call params")
        return result_response(request_id, call_tool(name, arguments))

    return error_response(request_id, -32601, f"Method not found: {method}")


def handle_message(message: Any) -> dict[str, Any] | None:
    if not isinstance(message, dict):
        return error_response(None, -32600, "Invalid Request")
    try:
        return handle_request(message)
    except Exception as exc:
        return error_response(message.get("id"), -32603, "Internal error", str(exc))


def main() -> None:
    for raw_line in sys.stdin:
        raw_line = raw_line.strip()
        if not raw_line:
            continue

        try:
            incoming = json.loads(raw_line)
        except json.JSONDecodeError as exc:
            write_message(error_response(None, -32700, "Parse error", str(exc)))
            continue

        if isinstance(incoming, list):
            responses = [
                response
                for response in (handle_message(item) for item in incoming)
                if response is not None
            ]
            if responses:
                write_message(responses)
            continue

        response = handle_message(incoming)
        if response is not None:
            write_message(response)


if __name__ == "__main__":
    main()
