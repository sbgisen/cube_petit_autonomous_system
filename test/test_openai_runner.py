"""runner/openai_runner.py(OpenAI互換ツールループ)のテスト。

実HTTPは使わず、call_model に偽物を注入してループの挙動を検証する。
"""
import inspect
import json

import openai_runner
import tools_impl
from openai_runner import (resolve_backend, resolve_openai_config, run_loop,
                           load_settings)


# --- スキーマ⇔実装の対応 ------------------------------------------------------

def test_every_schema_has_impl_and_vice_versa():
    schema_names = {s["function"]["name"] for s in tools_impl.TOOL_SCHEMAS}
    impl_names = set(tools_impl.TOOL_FUNCTIONS)
    assert schema_names == impl_names


def test_schema_params_match_function_signatures():
    by_name = {s["function"]["name"]: s["function"] for s in tools_impl.TOOL_SCHEMAS}
    for name, fn in tools_impl.TOOL_FUNCTIONS.items():
        assert callable(fn)
        sig = inspect.signature(fn)
        fn_params = set(sig.parameters)
        fn_required = {p for p, v in sig.parameters.items()
                       if v.default is inspect.Parameter.empty}
        schema = by_name[name]["parameters"]
        assert set(schema["properties"]) == fn_params, name
        assert set(schema["required"]) == fn_required, name


# --- ツールディスパッチ(偽call_model注入) ------------------------------------

def _tool_call(cid, name, args):
    return {"id": cid, "type": "function",
            "function": {"name": name, "arguments": json.dumps(args, ensure_ascii=False)}}


def make_fake_model(script):
    """scriptのassistantメッセージを順に返す偽call_model。呼び出し履歴も記録。"""
    calls = []

    def call_model(messages, tools):
        calls.append([dict(m) for m in messages])
        return script[len(calls) - 1]

    return call_model, calls


def test_run_loop_dispatches_tools_and_returns_result():
    executed = []
    fake_tools = {
        "get_state": lambda: (executed.append("get_state") or '{"robot_running": false}'),
        "write_diary": lambda text, text_en="": (
            executed.append(f"write_diary:{text}") or f"日記に書きました: {text}"),
    }
    script = [
        {"role": "assistant", "content": None,
         "tool_calls": [_tool_call("c1", "get_state", {})]},
        {"role": "assistant", "content": None,
         "tool_calls": [_tool_call("c2", "write_diary",
                                   {"text": "きょうは静かだった", "text_en": "Quiet day."})]},
        {"role": "assistant", "content": "おやすみなさい", "tool_calls": []},
    ]
    call_model, seen = make_fake_model(script)
    summary = run_loop(call_model, "プロンプト", tool_functions=fake_tools)

    assert executed == ["get_state", "write_diary:きょうは静かだった"]
    assert summary == {"result": "おやすみなさい", "num_tool_calls": 2,
                       "tools_used": ["get_state", "write_diary"], "capped": False}
    # 2回目のモデル呼び出しにはツール結果(role=tool)が渡っている
    second = seen[1]
    assert second[0] == {"role": "user", "content": "プロンプト"}
    assert second[-1]["role"] == "tool"
    assert second[-1]["tool_call_id"] == "c1"
    assert "robot_running" in second[-1]["content"]


def test_run_loop_unknown_tool_returns_error_string_not_crash():
    script = [
        {"role": "assistant", "tool_calls": [_tool_call("c1", "rm_rf", {})]},
        {"role": "assistant", "content": "done"},
    ]
    call_model, seen = make_fake_model(script)
    summary = run_loop(call_model, "p", tool_functions={"say": lambda text: "ok"})
    assert summary["num_tool_calls"] == 1
    assert "rm_rf" in seen[1][-1]["content"]
    assert "ありません" in seen[1][-1]["content"]


def test_run_loop_tool_exception_becomes_error_message():
    def boom(text):
        raise RuntimeError("bang")

    script = [
        {"role": "assistant", "tool_calls": [_tool_call("c1", "say", {"text": "hi"})]},
        {"role": "assistant", "content": "end"},
    ]
    call_model, seen = make_fake_model(script)
    summary = run_loop(call_model, "p", tool_functions={"say": boom})
    assert summary["result"] == "end"
    assert "ツール実行エラー" in seen[1][-1]["content"]


def test_run_loop_bad_json_arguments_reported():
    script = [
        {"role": "assistant", "tool_calls": [
            {"id": "c1", "type": "function",
             "function": {"name": "say", "arguments": "{not json"}}]},
        {"role": "assistant", "content": "end"},
    ]
    call_model, seen = make_fake_model(script)
    run_loop(call_model, "p", tool_functions={"say": lambda text: "ok"})
    assert "JSONとして読めません" in seen[1][-1]["content"]


def test_run_loop_hard_cap_stops_runaway_model():
    # 毎回ツールを要求し続けるモデル → max_tool_callsで打ち切り
    def call_model(messages, tools):
        return {"role": "assistant",
                "tool_calls": [_tool_call("x", "get_state", {})]}

    n = {"count": 0}
    fake_tools = {"get_state": lambda: (n.__setitem__("count", n["count"] + 1) or "{}")}
    summary = run_loop(call_model, "p", tool_functions=fake_tools, max_tool_calls=15)
    assert summary["capped"] is True
    assert summary["num_tool_calls"] == 15
    assert n["count"] == 15


# --- 設定パース ----------------------------------------------------------------

def test_resolve_backend_default_is_claude():
    assert resolve_backend({}) == "claude"
    assert resolve_backend({"active_hours": {"start": "09:00"}}) == "claude"


def test_resolve_backend_valid_values():
    assert resolve_backend({"backend": "claude"}) == "claude"
    assert resolve_backend({"backend": "openai_compat"}) == "openai_compat"


def test_resolve_backend_unknown_warns_and_falls_back(capsys):
    assert resolve_backend({"backend": "gemini"}) == "claude"
    assert "gemini" in capsys.readouterr().err


def test_resolve_openai_config_defaults_and_override():
    cfg = resolve_openai_config({})
    assert cfg == {"base_url": "http://localhost:11434/v1", "model": "",
                   "api_key": "ollama"}
    cfg = resolve_openai_config({"openai_compat": {
        "base_url": "http://gpu-box:8080/v1", "model": "qwen3:8b",
        "unknown_key": "ignored"}})
    assert cfg["base_url"] == "http://gpu-box:8080/v1"
    assert cfg["model"] == "qwen3:8b"
    assert cfg["api_key"] == "ollama"
    assert "unknown_key" not in cfg


def test_load_settings_missing_or_broken_file(tmp_path):
    assert load_settings(tmp_path / "nope.json") == {}
    bad = tmp_path / "settings.json"
    bad.write_text("{broken", encoding="utf-8")
    assert load_settings(bad) == {}
    good = tmp_path / "good.json"
    good.write_text('{"backend": "openai_compat"}', encoding="utf-8")
    assert load_settings(good) == {"backend": "openai_compat"}


def test_default_tools_are_shared_with_mcp_impl():
    """ランナーのデフォルトツール表がtools_implと同一オブジェクトであること。"""
    assert openai_runner.tools_impl.TOOL_FUNCTIONS is tools_impl.TOOL_FUNCTIONS
