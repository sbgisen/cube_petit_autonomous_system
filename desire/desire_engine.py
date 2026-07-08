#!/usr/bin/env python3
"""オレンジプチの欲求エンジン(標準ライブラリのみ)。

欲求は 0-100 の値を持ち、時間経過で変化する(drift_per_hour)。
夜間帯(night_hours)は night_drift_per_hour が加算される。
状態は desires.json に保存し、読み込み時に経過時間ぶんをまとめて反映する
(lazy decay: 常駐デーモンは不要)。

CLI:
  desire_engine.py show                   現在の欲求をJSONで表示(状態も更新保存)
  desire_engine.py tick                   showと同じ(cron等での明示更新用)
  desire_engine.py satisfy <name> <amt>   欲求を amt ぶん満たす(負なら高める)
  desire_engine.py on-action <action>     行動に紐づく効果(action_effects)を適用
"""
from __future__ import annotations

import json
import shutil
import sys
from datetime import datetime, timedelta
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[1]
DEFAULT_CONFIG = REPO_DIR / "config" / "desire_config.json"
MAX_ELAPSED = timedelta(days=7)  # これ以上古い状態は7日ぶんとして扱う


def clamp(v: float) -> float:
    return max(0.0, min(100.0, v))


def night_hours_between(t0: datetime, t1: datetime, start: int, end: int) -> float:
    """t0からt1のうち、夜間帯([start時,end時)、日またぎ可)に含まれる時間数を返す。"""
    if t1 <= t0:
        return 0.0
    total = 0.0
    cur = t0
    while cur < t1:
        # curが属する「時」の終わりまでを1セグメントとして進む
        seg_end = min(t1, cur.replace(minute=0, second=0, microsecond=0) + timedelta(hours=1))
        if start <= end:
            is_night = start <= cur.hour < end
        else:  # 日またぎ(例: 21時〜翌7時)
            is_night = cur.hour >= start or cur.hour < end
        if is_night:
            total += (seg_end - cur).total_seconds() / 3600.0
        cur = seg_end
    return total


class DesireEngine:
    def __init__(self, data_dir: Path, config_path: Path | None = None):
        self.data_dir = Path(data_dir)
        self.config_path = config_path or self.data_dir / "desire_config.json"
        self.state_path = self.data_dir / "desires.json"
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if not self.config_path.exists():
            shutil.copy(DEFAULT_CONFIG, self.config_path)
        self.config = json.loads(self.config_path.read_text(encoding="utf-8"))

    # --- 状態の読み書き ---

    def _initial_values(self) -> dict[str, float]:
        return {name: float(d.get("initial", 50)) for name, d in self.config["desires"].items()}

    def load(self, now: datetime | None = None) -> dict[str, float]:
        """状態を読み、経過時間ぶんのdriftを反映した現在値を返す(保存はしない)。"""
        now = now or datetime.now()
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            values = {k: float(v) for k, v in state["values"].items()}
            updated_at = datetime.fromisoformat(state["updated_at"])
        except (OSError, ValueError, KeyError, TypeError):
            # ファイルなし・壊れている → 初期値から開始
            return self._initial_values()

        if now <= updated_at:
            return {n: clamp(values.get(n, self._initial_values()[n]))
                    for n in self.config["desires"]}
        if now - updated_at > MAX_ELAPSED:
            updated_at = now - MAX_ELAPSED
        elapsed_h = (now - updated_at).total_seconds() / 3600.0
        night = self.config.get("night_hours", {"start": 21, "end": 7})
        night_h = night_hours_between(updated_at, now, int(night["start"]), int(night["end"]))

        result = {}
        for name, d in self.config["desires"].items():
            v = values.get(name, float(d.get("initial", 50)))
            v += float(d.get("drift_per_hour", 0)) * elapsed_h
            v += float(d.get("night_drift_per_hour", 0)) * night_h
            result[name] = clamp(v)
        return result

    def save(self, values: dict[str, float], now: datetime | None = None) -> None:
        now = now or datetime.now()
        state = {"values": {k: round(v, 3) for k, v in values.items()},
                 "updated_at": now.isoformat(timespec="seconds")}
        self.state_path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    # --- 操作 ---

    def show(self, now: datetime | None = None) -> dict[str, float]:
        """現在値を計算して保存し、返す。"""
        now = now or datetime.now()
        values = self.load(now)
        self.save(values, now)
        return values

    def satisfy(self, name: str, amount: float, now: datetime | None = None) -> dict[str, float]:
        """欲求を amount ぶん満たす(値を下げる)。負のamountは欲求を高める。"""
        if name not in self.config["desires"]:
            raise KeyError(f"unknown desire: {name}")
        now = now or datetime.now()
        values = self.load(now)
        values[name] = clamp(values[name] - float(amount))
        self.save(values, now)
        return values

    def on_action(self, action: str, now: datetime | None = None) -> dict[str, float]:
        """行動に対応する効果(action_effects)をまとめて適用する。"""
        now = now or datetime.now()
        values = self.load(now)
        for name, amount in self.config.get("action_effects", {}).get(action, {}).items():
            if name in values:
                values[name] = clamp(values[name] - float(amount))
        self.save(values, now)
        return values


def default_data_dir() -> Path:
    import os
    base = Path(os.environ.get("PETIT_DATA_DIR", Path.home() / "petit_claude"))
    return base / "orange_petit"


def main(argv: list[str]) -> int:
    engine = DesireEngine(default_data_dir())
    cmd = argv[0] if argv else "show"
    if cmd in ("show", "tick"):
        values = engine.show()
        print(json.dumps({k: round(v) for k, v in values.items()}, ensure_ascii=False))
    elif cmd == "satisfy" and len(argv) == 3:
        try:
            values = engine.satisfy(argv[1], float(argv[2]))
        except KeyError as e:
            print(f"error: {e}", file=sys.stderr)
            return 1
        print(json.dumps({k: round(v) for k, v in values.items()}, ensure_ascii=False))
    elif cmd == "on-action" and len(argv) == 2:
        values = engine.on_action(argv[1])
        print(json.dumps({k: round(v) for k, v in values.items()}, ensure_ascii=False))
    else:
        print(__doc__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
