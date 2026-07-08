#!/usr/bin/env python3
"""OpenAI互換エンドポイント(Ollama等のローカルLLM)で自律tickを回すランナー。

claude -p の代わりに chat/completions のツール呼び出しループを実行する。
ツール実装は ros_mcp/tools_impl.py(MCPサーバーと共有)、プロンプトは
runner/build_prompt.py(claude backendと共有)。標準ライブラリのみ(依存追加なし)。

設定: ~/petit_claude/orange_petit/settings.json
  {
    "backend": "openai_compat",
    "openai_compat": {
      "base_url": "http://localhost:11434/v1",
      "model": "qwen3:8b",
      "api_key": "ollama"
    }
  }

CLI(autonomous_tick.sh から呼ばれる):
  プロンプトを標準入力から受け取り、結果サマリJSONを標準出力に出す。
    printf '%s' "$PROMPT" | python3 runner/openai_runner.py
"""
from __future__ import annotations

import json
import sys
import urllib.error
import urllib.request
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_DIR / "ros_mcp"))
sys.path.insert(0, str(REPO_DIR / "desire"))

import tools_impl  # noqa: E402
from desire_engine import default_data_dir  # noqa: E402

VALID_BACKENDS = ("claude", "openai_compat")
DEFAULT_OPENAI_CONFIG = {
    "base_url": "http://localhost:11434/v1",
    "model": "",
    "api_key": "ollama",
}
MAX_TOOL_CALLS = 15  # 暴走防止のハードキャップ
HTTP_TIMEOUT = 300   # ローカルLLMは遅いことがある


# --- 設定 -------------------------------------------------------------------

def load_settings(path: Path) -> dict:
    """settings.json を読む。なければ空dict。"""
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def resolve_backend(settings: dict) -> str:
    """backend設定を返す。未指定・不明な値は警告してclaude(デフォルト)。"""
    backend = settings.get("backend", "claude")
    if backend not in VALID_BACKENDS:
        print(f"警告: 不明なbackend「{backend}」。claudeにフォールバックします "
              f"(有効値: {', '.join(VALID_BACKENDS)})", file=sys.stderr)
        return "claude"
    return backend


def resolve_openai_config(settings: dict) -> dict:
    """openai_compat設定をデフォルトで埋めて返す。"""
    cfg = dict(DEFAULT_OPENAI_CONFIG)
    user = settings.get("openai_compat") or {}
    if isinstance(user, dict):
        cfg.update({k: v for k, v in user.items() if k in cfg})
    return cfg


# --- モデル呼び出し(注入可能) ----------------------------------------------

def make_call_model(cfg: dict):
    """OpenAI互換 chat/completions を叩く call_model(messages, tools) を作る。"""
    url = cfg["base_url"].rstrip("/") + "/chat/completions"

    def call_model(messages: list[dict], tools: list[dict]) -> dict:
        payload = {"model": cfg["model"], "messages": messages,
                   "tools": tools, "tool_choice": "auto"}
        req = urllib.request.Request(
            url, data=json.dumps(payload).encode("utf-8"),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {cfg['api_key']}"})
        with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as res:
            data = json.loads(res.read().decode("utf-8"))
        return data["choices"][0]["message"]

    return call_model


# --- ツールループ -------------------------------------------------------------

def _execute_tool_call(tc: dict, tool_functions: dict) -> str:
    """ツール呼び出し1件を実行して結果文字列を返す(例外でも落とさない)。"""
    name = (tc.get("function") or {}).get("name", "")
    raw_args = (tc.get("function") or {}).get("arguments") or "{}"
    fn = tool_functions.get(name)
    if fn is None:
        return f"エラー: 「{name}」というツールはありません。使えるのは: " \
               + ", ".join(tool_functions)
    try:
        args = json.loads(raw_args) if isinstance(raw_args, str) else dict(raw_args)
    except ValueError:
        return f"エラー: 引数がJSONとして読めません: {raw_args[:200]}"
    try:
        return str(fn(**args))
    except TypeError as e:
        return f"エラー: 引数が不正です: {e}"
    except Exception as e:
        return f"ツール実行エラー: {e}"


def run_loop(call_model, prompt: str, tool_functions: dict | None = None,
             tool_schemas: list | None = None,
             max_tool_calls: int = MAX_TOOL_CALLS) -> dict:
    """モデル呼び出し→ツール実行→結果返却 のループを回す。

    call_model(messages, tools) -> assistant message dict(OpenAI互換の
    choices[0].message 形式)。テストではここに偽物を注入する。
    ツール呼び出しが max_tool_calls に達したら打ち切る。
    """
    tool_functions = tool_functions if tool_functions is not None else tools_impl.TOOL_FUNCTIONS
    tool_schemas = tool_schemas if tool_schemas is not None else tools_impl.TOOL_SCHEMAS
    messages: list[dict] = [{"role": "user", "content": prompt}]
    calls = 0
    tool_names_used: list[str] = []

    while True:
        msg = call_model(messages, tool_schemas)
        messages.append(msg)
        tool_calls = msg.get("tool_calls") or []
        if not tool_calls:
            return {"result": msg.get("content") or "", "num_tool_calls": calls,
                    "tools_used": tool_names_used, "capped": False}
        for tc in tool_calls:
            if calls >= max_tool_calls:
                return {"result": "(ツール呼び出し上限で打ち切り)",
                        "num_tool_calls": calls, "tools_used": tool_names_used,
                        "capped": True}
            calls += 1
            tool_names_used.append((tc.get("function") or {}).get("name", "?"))
            result = _execute_tool_call(tc, tool_functions)
            messages.append({"role": "tool",
                             "tool_call_id": tc.get("id", f"call_{calls}"),
                             "content": result})


# --- CLI ---------------------------------------------------------------------

def main() -> int:
    prompt = sys.stdin.read()
    if not prompt.strip():
        print(json.dumps({"error": "プロンプトが空です(標準入力から渡す)"},
                         ensure_ascii=False))
        return 1
    settings = load_settings(default_data_dir() / "settings.json")
    cfg = resolve_openai_config(settings)
    if not cfg["model"]:
        print(json.dumps({"error": "settings.json の openai_compat.model が未設定です"},
                         ensure_ascii=False))
        return 1
    try:
        summary = run_loop(make_call_model(cfg), prompt)
    except (urllib.error.URLError, OSError, KeyError, ValueError) as e:
        print(json.dumps({"error": f"モデル呼び出しに失敗: {e}",
                          "base_url": cfg["base_url"], "model": cfg["model"]},
                         ensure_ascii=False))
        return 1
    summary["model"] = cfg["model"]
    print(json.dumps(summary, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())
