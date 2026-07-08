#!/usr/bin/env python3
"""閉じた行動メニューの実装本体(MCP非依存の素のPython関数)。

ros_mcp/server.py(Claude用MCPサーバー)と runner/openai_runner.py
(ローカルLLM用のOpenAI互換ツールループ)の両方がここを呼ぶ。
頭脳(バックエンド)が変わっても行動メニューは同一。

すべてのROS呼び出しはタイムアウトつきで、ロボットが動いていなくても
フレンドリーなエラー文字列を返すだけで落ちない。
"""
from __future__ import annotations

import json
import math
import re
import shlex
import subprocess
import sys
from datetime import datetime
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_DIR / "desire"))
sys.path.insert(0, str(REPO_DIR / "ros_mcp"))

from desire_engine import DesireEngine, default_data_dir  # noqa: E402
from diary import append_diary_entry  # noqa: E402

NS = "cube_petit_orange"
ROS_SETUP = "/home/cube-petit/ros/install/setup.bash"
API_BASE = "http://localhost:8000"
SPEECH_ACTION = f"/{NS}/speech_action_server"
NAV_GOAL_TOPIC = f"/{NS}/navigation/goal_pose"

# Speech.action の emotion 定数へのマッピング
EMOTION_MAP = {
    "normal": "default", "default": "default",
    "happy": "happiness", "happiness": "happiness",
    "sad": "sadness", "sadness": "sadness",
    "angry": "anger", "anger": "anger",
    "shout": "shout",
}

DATA_DIR = default_data_dir()


def _engine() -> DesireEngine:
    return DesireEngine(DATA_DIR)


def _ros(cmd: str, timeout: int = 10) -> tuple[bool, str]:
    """ROS環境をsourceしてコマンドを実行。(成功?, 出力) を返す。"""
    full = (f"source {ROS_SETUP} && export RMW_IMPLEMENTATION=rmw_cyclonedds_cpp && {cmd}")
    try:
        r = subprocess.run(["bash", "-c", full], capture_output=True, text=True,
                           timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"timeout ({timeout}s)"
    out = (r.stdout + r.stderr).strip()
    return r.returncode == 0, out


def _http_get(path: str, timeout: float = 3.0):
    """web_interface API(port 8000)へのGET。失敗時はNone。"""
    import urllib.request
    try:
        with urllib.request.urlopen(API_BASE + path, timeout=timeout) as res:
            return json.loads(res.read().decode("utf-8"))
    except Exception:
        return None


def get_state() -> str:
    """現在の状況(欲求・時刻・動いているROSノード・バッテリー)をまとめて返す。
    行動を選ぶ前に必ず1回呼ぶこと。"""
    values = _engine().show()
    state: dict = {
        "time": datetime.now().strftime("%Y-%m-%d %H:%M (%a)"),
        "desires": {k: round(v) for k, v in values.items()},
    }
    ok, out = _ros("ros2 node list 2>/dev/null", timeout=10)
    nodes = [n for n in out.splitlines() if n.startswith("/")] if ok else []
    state["ros_nodes_up"] = len(nodes)
    state["ros_nodes"] = nodes[:20]
    state["robot_running"] = len(nodes) > 0
    if nodes:
        ok, out = _ros(
            f"timeout 4 ros2 topic echo /{NS}/battery_state sensor_msgs/msg/BatteryState "
            "--once --field percentage 2>/dev/null", timeout=8)
        state["battery"] = out.strip() if ok and out.strip() else "unknown"
    return json.dumps(state, ensure_ascii=False, indent=1)


def say(text: str, emotion: str = "normal") -> str:
    """ロボットに短い日本語をしゃべらせる(60文字以内)。
    emotion: normal / happy / sad / angry / shout"""
    text = text.strip()[:60]
    if not text:
        return "エラー: textが空です"
    emo = EMOTION_MAP.get(emotion, "default")
    ok, out = _ros(f"ros2 action list 2>/dev/null | grep -x {shlex.quote(SPEECH_ACTION)}",
                   timeout=10)
    if not ok:
        return "TTSが起動していません(speech_action_serverが見つかりません)。日記だけ書いてください"
    goal = json.dumps({"text": text, "emotion": emo, "emotion_level": 2,
                       "pitch": 100, "speed": 100, "volume": 30}, ensure_ascii=False)
    ok, out = _ros(
        f"ros2 action send_goal {SPEECH_ACTION} cube_petit_speech_msgs/action/Speech "
        f"{shlex.quote(goal)}", timeout=60)
    if not ok:
        return f"発話に失敗しました: {out[:200]}"
    _engine().on_action("say")
    return f"しゃべりました: 「{text}」"


def list_places() -> str:
    """移動できる場所の一覧を返す。move_toの前に呼ぶこと。"""
    data = _http_get("/places")
    if data is None:
        return "場所一覧を取得できません(web APIが起動していません)"
    places = [f"{p['name']} ({p['category']})" for p in data.get("places", [])]
    if not places:
        return "登録された場所がありません"
    return "移動できる場所:\n" + "\n".join(places)


def move_to(place: str) -> str:
    """指定した場所(list_placesで返った名前のみ)へナビゲーション移動する。
    ゴール送信のみで到着は待たない。"""
    data = _http_get("/places")
    if data is None:
        return "移動できません(web APIが起動していないため場所が引けません)"
    match = next((p for p in data.get("places", []) if p["name"] == place), None)
    if match is None:
        names = ", ".join(p["name"] for p in data.get("places", []))
        return f"「{place}」は登録されていません。移動できるのは: {names}"
    pose = match.get("pose") or []
    if len(pose) < 3:
        return f"「{place}」のposeが不正です"
    # ナビスタックが動いているか(goal_poseの購読者がいるか)を確認
    ok, out = _ros(f"ros2 topic info {NAV_GOAL_TOPIC} 2>/dev/null", timeout=10)
    m = re.search(r"Subscription count:\s*(\d+)", out) if ok else None
    if not m or int(m.group(1)) == 0:
        return "ナビゲーションが起動していないので移動できません。日記だけ書いてください"
    x, y, yaw = float(pose[0]), float(pose[1]), float(pose[2])
    msg = json.dumps({
        "header": {"frame_id": "map"},
        "pose": {"position": {"x": x, "y": y, "z": 0.0},
                 "orientation": {"z": math.sin(yaw / 2), "w": math.cos(yaw / 2)}}})
    ok, out = _ros(
        f"ros2 topic pub --once {NAV_GOAL_TOPIC} geometry_msgs/msg/PoseStamped "
        f"{shlex.quote(msg)}", timeout=15)
    if not ok:
        return f"ゴール送信に失敗しました: {out[:200]}"
    _engine().on_action("move_to")
    return f"「{place}」へのゴールを送信しました(移動には少し時間がかかります)"


def write_diary(text: str, text_en: str = "") -> str:
    """今日の日記に1行追記する。毎回のセッションの最後に必ず呼ぶこと。
    text: 日本語の日記(必須)。text_en: 同じ内容の自然な英語版(任意、推奨)。"""
    text = text.strip().replace("\n", " ")
    if not text:
        return "エラー: textが空です"
    now = datetime.now()
    append_diary_entry(DATA_DIR, text, now, subdir="diary")
    wrote_en = bool(append_diary_entry(DATA_DIR, text_en, now, subdir="diary_en"))
    suffix = "(英語版も書きました)" if wrote_en else ""
    return f"日記に書きました: {text}{suffix}"


def satisfy_desire(name: str, amount: float) -> str:
    """欲求をamountぶん満たす(値を下げる)。say/move_toは自動で満たされるので、
    それ以外に気持ちが変わったときだけ使う。"""
    try:
        values = _engine().satisfy(name, float(amount))
    except KeyError:
        names = ", ".join(_engine().config["desires"])
        return f"「{name}」という欲求はありません。あるのは: {names}"
    return json.dumps({k: round(v) for k, v in values.items()}, ensure_ascii=False)


# --- OpenAI互換バックエンド用のツール定義 ---------------------------------
# 実装関数と同じファイルに置いて同期を保つ(名前・引数を変えたらここも直す)。
# テスト test_openai_runner.py が「スキーマ⇔実装の対応」を検証している。

TOOL_FUNCTIONS = {
    "get_state": get_state,
    "say": say,
    "list_places": list_places,
    "move_to": move_to,
    "write_diary": write_diary,
    "satisfy_desire": satisfy_desire,
}

TOOL_SCHEMAS = [
    {"type": "function", "function": {
        "name": "get_state",
        "description": "現在の状況(欲求・時刻・動いているROSノード・バッテリー)をまとめて返す。"
                       "行動を選ぶ前に必ず1回呼ぶこと。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    }},
    {"type": "function", "function": {
        "name": "say",
        "description": "ロボットに短い日本語をしゃべらせる(60文字以内)。",
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string", "description": "しゃべる内容(60文字以内の日本語)"},
            "emotion": {"type": "string",
                        "enum": ["normal", "happy", "sad", "angry", "shout"],
                        "description": "感情(省略時 normal)"},
        }, "required": ["text"]},
    }},
    {"type": "function", "function": {
        "name": "list_places",
        "description": "移動できる場所の一覧を返す。move_toの前に呼ぶこと。",
        "parameters": {"type": "object", "properties": {}, "required": []},
    }},
    {"type": "function", "function": {
        "name": "move_to",
        "description": "指定した場所(list_placesで返った名前のみ)へナビゲーション移動する。"
                       "ゴール送信のみで到着は待たない。",
        "parameters": {"type": "object", "properties": {
            "place": {"type": "string", "description": "list_placesで返った場所の名前"},
        }, "required": ["place"]},
    }},
    {"type": "function", "function": {
        "name": "write_diary",
        "description": "今日の日記に1行追記する。毎回のセッションの最後に必ず呼ぶこと。",
        "parameters": {"type": "object", "properties": {
            "text": {"type": "string", "description": "日本語の日記(必須)"},
            "text_en": {"type": "string", "description": "同じ内容の自然な英語版(任意、推奨)"},
        }, "required": ["text"]},
    }},
    {"type": "function", "function": {
        "name": "satisfy_desire",
        "description": "欲求をamountぶん満たす(値を下げる)。say/move_toは自動で満たされるので、"
                       "それ以外に気持ちが変わったときだけ使う。",
        "parameters": {"type": "object", "properties": {
            "name": {"type": "string", "description": "欲求の名前"},
            "amount": {"type": "number", "description": "満たす量(0-100)"},
        }, "required": ["name", "amount"]},
    }},
]
