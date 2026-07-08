#!/usr/bin/env python3
"""tick用プロンプトの組み立て(バックエンド共通)。

SOUL.md + いまの欲求 + 最近の日記 + ハードルール を1つのプロンプトにする。
claude -p(autonomous_tick.sh)と runner/openai_runner.py の両方がここを使う
ことで、どの頭脳でも同じ人格・同じルールになる(personality parity)。

CLI: python3 runner/build_prompt.py [--event "<desc>"]   → プロンプトを標準出力に表示
     --event はセンサーブリッジ等からの「きっかけ」。指定時は欲求セクションの
     直後に「## きっかけ」として注入する(なければ従来と同一のプロンプト)。
"""
from __future__ import annotations

import argparse
import json
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_DIR / "desire"))

from desire_engine import DesireEngine, default_data_dir  # noqa: E402

DIARY_TAIL_LINES = 12

# ハードルール(バックエンドによらず同一の文面。変更時は README も確認)
HARD_RULES = """## ハードルール(必ず守る)
- 使えるのは提供されたツール(閉じた行動メニュー)だけ。それ以外の手段は使わない
- まず get_state で状況を確認してから行動を選ぶ
- 行動(say / move_to / satisfy_desire)は合計2つまで。少ないのは構わない
- 最後に必ず write_diary で一行だけ日記を書く(何をしたか・なぜか)。書いたら即終了
- 日記は日本語で書き、同じ内容の英語版を text_en に渡す(一人称の自然な英文。直訳しない)
- get_state でロボットが動いていない(robot_running: false)なら、行動せず日記だけ書く
- say は60文字以内の短い日本語
- move_to は list_places に出た場所だけ。移動の完了は待たなくてよい
- 同じツールを繰り返さない。ループしない。迷ったら日記を書いて終わる"""


def _read_soul(data_dir: Path) -> str:
    """SOUL.md を読む。なければ example をコピーして読む(tickと同じ挙動)。"""
    soul_path = data_dir / "SOUL.md"
    if not soul_path.exists():
        example = REPO_DIR / "SOUL.md.example"
        data_dir.mkdir(parents=True, exist_ok=True)
        shutil.copy(example, soul_path)
    return soul_path.read_text(encoding="utf-8").strip()


def _read_desires(data_dir: Path) -> str:
    try:
        values = DesireEngine(data_dir).show()
        return json.dumps({k: round(v) for k, v in values.items()}, ensure_ascii=False)
    except Exception as e:  # 欲求が読めなくてもtickは続ける
        print(f"欲求の取得に失敗: {e}", file=sys.stderr)
        return "(欲求の取得に失敗)"


def _read_diary_digest(data_dir: Path, now: datetime) -> str:
    """昨日+今日の日記の末尾(各12行)をダイジェストとして返す。"""
    parts = []
    for day in (now - timedelta(days=1), now):
        path = data_dir / "diary" / f"{day:%Y-%m-%d}.md"
        if path.exists():
            lines = path.read_text(encoding="utf-8").splitlines()
            tail = "\n".join(lines[-DIARY_TAIL_LINES:])
            parts.append(f"### {day:%Y-%m-%d}\n{tail}")
    if not parts:
        return "(まだ日記がない。今日から書き始める)"
    return "\n".join(parts)


def build_prompt(
    data_dir: Path | None = None,
    now: datetime | None = None,
    event: str | None = None,
) -> str:
    data_dir = Path(data_dir) if data_dir else default_data_dir()
    now = now or datetime.now()
    soul = _read_soul(data_dir)
    desires = _read_desires(data_dir)
    diary = _read_diary_digest(data_dir, now)
    # きっかけ(センサーイベント等)。あれば欲求セクションの直後に注入する
    event_section = ""
    if event:
        event_section = f"""
## きっかけ
きっかけ: {event}(いま起きたこと。これに反応してよい)
"""
    return f"""自律行動の時間(オレンジプチとして行動する)

{soul}

## いまの欲求(0-100。高いほど強い気持ち)
{desires}
{event_section}
## 最近の日記(自分の記憶)
{diary}

{HARD_RULES}"""


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="tick用プロンプトの組み立て")
    parser.add_argument("--event", default=None,
                        help="きっかけ(センサーイベント等の説明)。プロンプトに注入する")
    args = parser.parse_args()
    print(build_prompt(event=args.event))
