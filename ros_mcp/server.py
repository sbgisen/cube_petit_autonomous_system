#!/usr/bin/env python3
"""オレンジプチ制御MCPサーバー(stdio)。

熟考層(claude -p)に閉じた行動メニューを提供する薄いラッパー。
実装本体は ros_mcp/tools_impl.py(MCP非依存)にあり、OpenAI互換バックエンド
(runner/openai_runner.py)と共有する。

起動: .venv/bin/python ros_mcp/server.py  (.mcp.json 経由でclaudeが起動する)
"""
from __future__ import annotations

import sys
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_DIR / "ros_mcp"))

import tools_impl  # noqa: E402

from mcp.server.fastmcp import FastMCP  # noqa: E402

mcp = FastMCP("ros")


@mcp.tool()
def get_state() -> str:
    """現在の状況(欲求・時刻・動いているROSノード・バッテリー)をまとめて返す。
    行動を選ぶ前に必ず1回呼ぶこと。"""
    return tools_impl.get_state()


@mcp.tool()
def say(text: str, emotion: str = "normal") -> str:
    """ロボットに短い日本語をしゃべらせる(60文字以内)。
    emotion: normal / happy / sad / angry / shout"""
    return tools_impl.say(text, emotion)


@mcp.tool()
def list_places() -> str:
    """移動できる場所の一覧を返す。move_toの前に呼ぶこと。"""
    return tools_impl.list_places()


@mcp.tool()
def move_to(place: str) -> str:
    """指定した場所(list_placesで返った名前のみ)へナビゲーション移動する。
    ゴール送信のみで到着は待たない。"""
    return tools_impl.move_to(place)


@mcp.tool()
def write_diary(text: str, text_en: str = "") -> str:
    """今日の日記に1行追記する。毎回のセッションの最後に必ず呼ぶこと。
    text: 日本語の日記(必須)。text_en: 同じ内容の自然な英語版(任意、推奨)。"""
    return tools_impl.write_diary(text, text_en)


@mcp.tool()
def satisfy_desire(name: str, amount: float) -> str:
    """欲求をamountぶん満たす(値を下げる)。say/move_toは自動で満たされるので、
    それ以外に気持ちが変わったときだけ使う。"""
    return tools_impl.satisfy_desire(name, amount)


if __name__ == "__main__":
    mcp.run()
