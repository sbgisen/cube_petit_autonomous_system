#!/usr/bin/env python3
"""オレンジプチの欲求エンジン(標準ライブラリのみ)。

欲求は 0-100 の値を持ち、時間経過で変化する(drift_per_hour)。
夜間帯(night_hours)は night_drift_per_hour が加算される。
状態は desires.json に保存し、読み込み時に経過時間ぶんをまとめて反映する
(lazy decay: 常駐デーモンは不要)。

センサー連動(Phase 1): sensor_bridge が書く sensors.json を読み込み時に消費し、
configの sensor_effects ルールに従って欲求へ反映する(これもlazy)。
sensor_effects の値は欲求に**加算**(正=高まる)。action_effects(正=満たす=下がる)
とは向きが逆なので注意。

CLI:
  desire_engine.py show                   現在の欲求をJSONで表示(状態も更新保存)
  desire_engine.py tick                   showと同じ(cron等での明示更新用)
  desire_engine.py satisfy <name> <amt>   欲求を amt ぶん満たす(負なら高める)
  desire_engine.py on-action <action>     行動に紐づく効果(action_effects)を適用
  desire_engine.py apply-sensors          sensors.jsonのセンサー影響を明示的に適用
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


def _cmp(cur, op: str, ref) -> bool:
    """sensor_effects ルールの比較(型が合わなければFalse)。"""
    try:
        if op == "==":
            return cur == ref
        if op == "!=":
            return cur != ref
        if op == "<":
            return cur < ref
        if op == "<=":
            return cur <= ref
        if op == ">":
            return cur > ref
        if op == ">=":
            return cur >= ref
    except TypeError:
        return False
    return False


def compute_sensor_deltas(
    rules: list[dict],
    snapshot: dict,
    last_values: dict,
    elapsed_h: float,
) -> tuple[dict[str, float], dict]:
    """センサースナップショットにルールを適用した欲求増分を計算する(純関数)。

    増分は欲求に**加算**される(正=欲求が高まる。action_effectsとは逆向き)。
    ルールの形:
      per_hour:  {"when": {"key","op","value"}, "per_hour": {欲求: 増分/時}}
                 条件成立中、elapsed_h 時間ぶん適用
      per_event: {"when": {"key","op": "increased"}, "per_event": {欲求: 増分/1}}
                 カウンタ(前回値はlast_values)の増加ぶん × 増分。初回は基準値の記録のみ。
                 前回より減っていたら日付リセットとみなし現在値を増加ぶんとして扱う
    返り値: (欲求ごとの増分, 更新後のlast_values)
    """
    deltas: dict[str, float] = {}
    new_last = dict(last_values)
    for rule in rules:
        when = rule.get("when", {})
        key = when.get("key")
        cur = snapshot.get(key)
        if when.get("op") == "increased":
            if not isinstance(cur, (int, float)) or isinstance(cur, bool):
                continue
            prev = last_values.get(key)
            new_last[key] = cur
            if not isinstance(prev, (int, float)) or isinstance(prev, bool):
                continue  # 初回は基準値を記録するだけ
            n = cur - prev if cur >= prev else cur
            if n <= 0:
                continue
            for name, amt in rule.get("per_event", {}).items():
                deltas[name] = deltas.get(name, 0.0) + float(amt) * n
        else:
            if cur is None or not _cmp(cur, when.get("op", "=="), when.get("value")):
                continue
            for name, amt in rule.get("per_hour", {}).items():
                deltas[name] = deltas.get(name, 0.0) + float(amt) * elapsed_h
    return deltas, new_last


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
        # センサー適用のメタ情報(desires.jsonの"sensors"キー。load()で読み込む)
        self._sensors_meta: dict | None = None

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
            self._sensors_meta = state.get("sensors")
        except (OSError, ValueError, KeyError, TypeError):
            # ファイルなし・壊れている → 初期値から開始
            self._sensors_meta = None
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
        if self._sensors_meta:
            state["sensors"] = self._sensors_meta
        self.state_path.write_text(
            json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")

    # --- 操作 ---

    def show(self, now: datetime | None = None) -> dict[str, float]:
        """現在値を計算して保存し、返す(sensor_effects設定があればセンサー影響も反映)。"""
        now = now or datetime.now()
        if self.config.get("sensor_effects", {}).get("rules"):
            return self.apply_sensors(now)
        values = self.load(now)
        self.save(values, now)
        return values

    def apply_sensors(self, now: datetime | None = None) -> dict[str, float]:
        """sensors.json(センサーブリッジの出力)を読み、sensor_effectsを欲求に反映して保存する。

        sensors.json が無い・壊れている・古い(stale_after_minutesより古い=ブリッジ停止中)
        場合はセンサー反映をスキップし、通常のshowと同じ動作になる。
        """
        now = now or datetime.now()
        values = self.load(now)
        cfg = self.config.get("sensor_effects", {})
        rules = cfg.get("rules", [])
        snapshot = None
        snap_ts = None
        try:
            snapshot = json.loads((self.data_dir / "sensors.json").read_text(encoding="utf-8"))
            snap_ts = datetime.fromisoformat(snapshot["timestamp"])
        except (OSError, ValueError, KeyError, TypeError):
            snapshot = None
        if rules and snapshot is not None:
            stale_s = float(cfg.get("stale_after_minutes", 10)) * 60.0
            if 0 <= (now - snap_ts).total_seconds() <= stale_s:
                meta = self._sensors_meta or {}
                last_values = meta.get("last_values", {})
                if not isinstance(last_values, dict):
                    last_values = {}
                elapsed_h = 0.0  # 初回適用は基準値の記録のみ
                try:
                    applied_at = datetime.fromisoformat(meta["applied_at"])
                    if now > applied_at:
                        elapsed_h = min((now - applied_at).total_seconds() / 3600.0,
                                        float(cfg.get("max_elapsed_hours", 2)))
                except (KeyError, ValueError, TypeError):
                    pass
                deltas, new_last = compute_sensor_deltas(rules, snapshot, last_values, elapsed_h)
                for name, d in deltas.items():
                    if name in values:
                        values[name] = clamp(values[name] + d)
                self._sensors_meta = {"applied_at": now.isoformat(timespec="seconds"),
                                      "last_values": new_last}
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
    elif cmd == "apply-sensors":
        values = engine.apply_sensors()
        print(json.dumps({k: round(v) for k, v in values.items()}, ensure_ascii=False))
    else:
        print(__doc__, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
