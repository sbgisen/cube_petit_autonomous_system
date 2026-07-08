"""センサーブリッジの純ロジック(ROS非依存・標準ライブラリのみ)。

sensor_bridge_node.py のrclpyコールバックはここの薄いラッパに徹する。
テストは test/test_sensor_bridge_core.py(ROS不要)。
"""
from __future__ import annotations

import json
import math
from datetime import datetime
from pathlib import Path

PRESENT_WINDOW_S = 30.0        # 最後の人検知からこの秒数は「人がいる」扱い
VOICE_RECENT_S = 60.0          # 最後のVAD(声あり)からこの秒数は「最近声がした」
ABSENCE_FOR_EVENT_S = 30 * 60  # この秒数以上の不在からの出現を「人が来た」イベントにする
BATTERY_LOW_THRESHOLD = 20.0   # これ未満に下がった瞬間をイベントにする(%)
ODOM_MIN_STEP_M = 0.01         # これ未満の移動はノイズとして積算しない
EVENT_COOLDOWN_S = 10 * 60     # イベント起動tickの最小間隔


class BridgeState:
    """センサー入力のローリング状態。

    - コールバックから on_*() を呼ぶ。イベント(人が来た等)があれば説明文字列を返す
    - snapshot() が sensors.json に書く内容を返す
    - 「今日」のカウンタは日付が変わると自動リセット
    """

    def __init__(self, now: datetime, persisted: dict | None = None):
        self.day = now.date()
        self.person_last_seen: datetime | None = None
        self.voice_last_active: datetime | None = None
        self.hotword_count_today = 0
        self.moved_distance_today = 0.0
        self.battery_percent: float | None = None
        self._battery_low = False
        self._prev_pos: tuple[float, float] | None = None
        if persisted:
            self._restore(persisted, now)

    def _restore(self, snap: dict, now: datetime) -> None:
        """前回のsensors.jsonから同日のカウンタ等を引き継ぐ(再起動対応)。"""
        try:
            ts = datetime.fromisoformat(snap["timestamp"])
        except (KeyError, TypeError, ValueError):
            return
        if ts.date() != now.date():
            return  # 日付が変わっていたら引き継がない
        try:
            self.hotword_count_today = int(snap.get("hotword_count_today") or 0)
            self.moved_distance_today = float(snap.get("moved_distance_today") or 0.0)
        except (TypeError, ValueError):
            pass
        pls = snap.get("person_last_seen")
        if isinstance(pls, str):
            try:
                self.person_last_seen = datetime.fromisoformat(pls)
            except ValueError:
                pass
        bp = snap.get("battery_percent")
        if isinstance(bp, (int, float)) and not isinstance(bp, bool):
            self.battery_percent = float(bp)
            self._battery_low = self.battery_percent < BATTERY_LOW_THRESHOLD

    def _roll_day(self, now: datetime) -> None:
        if now.date() != self.day:
            self.day = now.date()
            self.hotword_count_today = 0
            self.moved_distance_today = 0.0

    # --- センサー入力 ---

    def on_person(self, now: datetime) -> str | None:
        """人検知(脚検出で1人以上)。長い不在からの出現ならイベント文字列を返す。"""
        self._roll_day(now)
        prev = self.person_last_seen
        self.person_last_seen = now
        if prev is None:
            return "人が来た(起動後はじめて)"
        absent_s = (now - prev).total_seconds()
        if absent_s >= ABSENCE_FOR_EVENT_S:
            return f"人が来た({int(absent_s // 60)}分ぶり)"
        return None

    def on_hotword(self, now: datetime) -> str:
        """ホットワード検出。常にイベント(声をかけられた=人もいる扱い)。"""
        self._roll_day(now)
        self.hotword_count_today += 1
        self.person_last_seen = now  # 声をかけた人がいる
        self.voice_last_active = now
        return "名前を呼ばれた(ホットワード)"

    def on_vad(self, active: bool, now: datetime) -> None:
        """音声活動検出(声あり/なし)。"""
        if active:
            self.voice_last_active = now

    def on_odom(self, x: float, y: float, now: datetime) -> None:
        """オドメトリ。前回位置との差分を今日の移動距離に積算する。"""
        self._roll_day(now)
        if self._prev_pos is not None:
            d = math.hypot(x - self._prev_pos[0], y - self._prev_pos[1])
            if d >= ODOM_MIN_STEP_M:
                self.moved_distance_today += d
        self._prev_pos = (x, y)

    def on_battery(self, value: float, now: datetime) -> str | None:
        """バッテリー残量。0-1なら比率とみなして%に正規化。

        閾値(20%)を下回った瞬間だけイベント文字列を返す(下回り続けても再発しない)。
        """
        pct = float(value)
        if 0.0 <= pct <= 1.0:
            pct *= 100.0  # BatteryState.percentageはドライバにより0-1のことがある
        self.battery_percent = pct
        was_low = self._battery_low
        self._battery_low = pct < BATTERY_LOW_THRESHOLD
        if self._battery_low and not was_low:
            return f"バッテリー低下({pct:.0f}%)"
        return None

    # --- 出力 ---

    def person_present(self, now: datetime) -> bool:
        return (self.person_last_seen is not None
                and (now - self.person_last_seen).total_seconds() <= PRESENT_WINDOW_S)

    def voice_activity_recent(self, now: datetime) -> bool:
        return (self.voice_last_active is not None
                and (now - self.voice_last_active).total_seconds() <= VOICE_RECENT_S)

    def snapshot(self, now: datetime) -> dict:
        """sensors.json に書くスナップショットを返す。"""
        self._roll_day(now)
        return {
            "timestamp": now.isoformat(timespec="seconds"),
            "person_present": self.person_present(now),
            "person_last_seen": (self.person_last_seen.isoformat(timespec="seconds")
                                 if self.person_last_seen else None),
            "voice_activity_recent": self.voice_activity_recent(now),
            "hotword_count_today": self.hotword_count_today,
            "moved_distance_today": round(self.moved_distance_today, 2),
            "battery_percent": (round(self.battery_percent, 1)
                                if self.battery_percent is not None else None),
        }


class EventGate:
    """イベント起動tickのクールダウン(既定10分)。メモリとファイルの両方で管理。"""

    def __init__(self, state_path: Path | None, cooldown_s: float = EVENT_COOLDOWN_S):
        self.state_path = Path(state_path) if state_path else None
        self.cooldown_s = float(cooldown_s)
        self._last: datetime | None = None

    def _read_file(self) -> datetime | None:
        if self.state_path is None:
            return None
        try:
            return datetime.fromisoformat(self.state_path.read_text(encoding="utf-8").strip())
        except (OSError, ValueError):
            return None

    def allow(self, now: datetime) -> bool:
        """tickを起動してよければTrue(このときlastを更新する)。"""
        candidates = [t for t in (self._last, self._read_file()) if t is not None]
        last = max(candidates) if candidates else None
        if last is not None and (now - last).total_seconds() < self.cooldown_s:
            return False
        self._last = now
        if self.state_path is not None:
            try:
                self.state_path.write_text(now.isoformat(timespec="seconds"), encoding="utf-8")
            except OSError:
                pass
        return True


def write_snapshot(path: Path, snap: dict) -> None:
    """スナップショットをアトミックに書く(tmp→rename)。"""
    path = Path(path)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(snap, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(path)


def load_snapshot(path: Path) -> dict | None:
    """前回のスナップショットを読む。無い・壊れている場合はNone。"""
    try:
        snap = json.loads(Path(path).read_text(encoding="utf-8"))
        return snap if isinstance(snap, dict) else None
    except (OSError, ValueError):
        return None


def format_event_line(now: datetime, kind: str, desc: str, action: str) -> str:
    """events.log の1行(タブ区切り: 時刻 種別 説明 tick=起動結果)。"""
    return f"{now.isoformat(timespec='seconds')}\t{kind}\t{desc}\ttick={action}"
