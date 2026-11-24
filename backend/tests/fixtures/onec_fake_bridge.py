"""Synthetic MCP server exercising the real Windows stdio transport."""

import json
import sys
import time
from pathlib import Path


def schema(required=(), **properties):
    return {
        "type": "object",
        "properties": {k: {"type": v} for k, v in properties.items()},
        "required": list(required),
        "additionalProperties": False,
    }


TOOLS = {
    "ping": schema(),
    "config": schema(),
    "describe": schema(find="string"),
    "get_structure": schema(("object",), object="string"),
    "query": schema(
        ("table", "fields"),
        table="string",
        fields="array",
        offset="integer",
        limit="integer",
        filters="array",
        period="string",
    ),
    "execute_query": schema(("query",), query="string", parameters="object", limit="integer"),
    "reveal": schema(text="string"),
}


def respond(id_, result):
    print(json.dumps({"jsonrpc": "2.0", "id": id_, "result": result}, ensure_ascii=False), flush=True)


def main():
    config = Path(sys.argv[1])
    options = json.loads(config.read_text(encoding="utf-8"))
    mode, secret = options.get("test_mode"), options["password"]
    if mode == "recover":
        marker = config.with_suffix(".attempt")
        if not marker.exists():
            marker.touch()
            raise SystemExit(7)
    if mode in {"auth", "offline", "crash"}:
        if mode != "crash":
            cause = "ошибка аутентификации" if mode == "auth" else "сервер недоступен"
            print(f"Мост: подключение к 1С не удалось: {cause}: {secret}", file=sys.stderr, flush=True)
        raise SystemExit(7)
    if mode == "stderr":
        print(secret * 8192, file=sys.stderr, flush=True)
    for line in sys.stdin:
        request = json.loads(line)
        method = request["method"]
        if "id" not in request:
            continue
        if mode == "timeout":
            time.sleep(30)
        if mode == "malformed":
            print(f"{{ malformed {secret}", flush=True)
            continue
        if method == "initialize":
            result = {
                "protocolVersion": "2024-11-05",
                "capabilities": {"tools": {}},
                "serverInfo": {"name": "synthetic-bridge", "version": "1"},
            }
        elif method == "tools/list":
            tools = [{"name": name, "inputSchema": item} for name, item in TOOLS.items()]
            if mode == "changed_schema":
                tools[1]["inputSchema"] = schema(("detail",), detail="boolean")
            if (request.get("params") or {}).get("cursor") == "next":
                result = {"tools": tools[2:]}
            else:
                result = {"tools": tools[:2], "nextCursor": "next"}
        else:
            arguments = request["params"]
            name = arguments["name"]
            payloads = {
                "ping": "pong",
                "config": {"Конфигурация": {"Имя": "Тест"}},
                "describe": {"Категории": ["Справочники"]},
                "get_structure": {"Таблицы": [{"Имя": arguments.get("arguments", {}).get("object")}]},
                "query": {
                    "Колонки": [{"Имя": "Количество", "Тип": "Число"}],
                    "Строки": [{"Количество": 17.25, "Наименование": "Тестовая позиция", "Активен": True}],
                },
                "execute_query": {"Строки": [{"Итого": 17.25}]},
            }
            payload = payloads[name]
            if name == "query":
                result = {"structuredContent": payload, "content": []}
            else:
                content = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
                result = {"content": [{"type": "text", "text": content}]}
            if mode == "auth_tool":
                result = {"isError": True, "content": [{"type": "text", "text": f"access denied: {secret}"}]}
        respond(request["id"], result)


if __name__ == "__main__":
    main()
