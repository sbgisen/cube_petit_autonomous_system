"""sensor_bridge/bridge_core の純ロジックテスト(ROS不要、stdlib+pytestのみ)。"""
import json
from datetime import datetime, timedelta

from bridge_core import (
    BridgeState,
    EventGate,
    format_event_line,
    load_snapshot,
    write_snapshot,
)

NOON = datetime(2026, 7, 9, 12, 0, 0)


# --- 人検知(出現イベント) ---

def test_person_first_appearance_is_event():
    st = BridgeState(NOON)
    event = st.on_person(NOON)
    assert event is not None and "人が来た" in event


def test_person_reappear_short_absence_no_event():
    st = BridgeState(NOON)
    st.on_person(NOON)
    assert st.on_person(NOON + timedelta(minutes=10)) is None


def test_person_reappear_long_absence_is_event():
    st = BridgeState(NOON)
    st.on_person(NOON)
    event = st.on_person(NOON + timedelta(minutes=31))
    assert event is not None and "31分ぶり" in event


def test_person_present_window():
    st = BridgeState(NOON)
    st.on_person(NOON)
    assert st.person_present(NOON + timedelta(seconds=10)) is True
    assert st.person_present(NOON + timedelta(seconds=31)) is False


# --- ホットワード・VAD ---

def test_hotword_counts_and_event():
    st = BridgeState(NOON)
    assert "呼ばれた" in st.on_hotword(NOON)
    st.on_hotword(NOON + timedelta(minutes=1))
    assert st.hotword_count_today == 2


def test_hotword_marks_person_present():
    """声をかけた人がいる扱い → 直後の脚検出で出現イベントは出ない。"""
    st = BridgeState(NOON)
    st.on_hotword(NOON)
    assert st.on_person(NOON + timedelta(seconds=5)) is None


def test_voice_activity_recent_window():
    st = BridgeState(NOON)
    st.on_vad(True, NOON)
    assert st.voice_activity_recent(NOON + timedelta(seconds=30)) is True
    assert st.voice_activity_recent(NOON + timedelta(seconds=61)) is False
    st.on_vad(False, NOON + timedelta(seconds=90))  # 声なしは更新しない
    assert st.voice_activity_recent(NOON + timedelta(seconds=91)) is False


# --- オドメトリ ---

def test_odom_distance_accumulates_and_ignores_jitter():
    st = BridgeState(NOON)
    st.on_odom(0.0, 0.0, NOON)
    st.on_odom(0.005, 0.0, NOON)  # 5mm: ノイズとして無視
    st.on_odom(1.005, 0.0, NOON)  # +1.0m
    st.on_odom(1.005, 2.005, NOON)  # +2.0m
    assert abs(st.moved_distance_today - 3.0) < 0.02


# --- バッテリー ---

def test_battery_normalizes_fraction_to_percent():
    st = BridgeState(NOON)
    st.on_battery(0.85, NOON)
    assert st.battery_percent == 85.0
    st.on_battery(85.0, NOON)
    assert st.battery_percent == 85.0


def test_battery_low_event_fires_once_per_crossing():
    st = BridgeState(NOON)
    assert st.on_battery(50.0, NOON) is None
    event = st.on_battery(19.0, NOON)
    assert event is not None and "バッテリー低下" in event
    assert st.on_battery(18.0, NOON) is None  # 下回り続けても再発しない
    st.on_battery(80.0, NOON)  # 充電で回復
    assert st.on_battery(15.0, NOON) is not None  # 再び割ればまたイベント


# --- 日付リセット・スナップショット・永続化 ---

def test_day_rollover_resets_counters():
    st = BridgeState(NOON)
    st.on_hotword(NOON)
    st.on_odom(0.0, 0.0, NOON)
    st.on_odom(1.0, 0.0, NOON)
    next_day = NOON + timedelta(days=1)
    snap = st.snapshot(next_day)
    assert snap["hotword_count_today"] == 0
    assert snap["moved_distance_today"] == 0.0


def test_snapshot_has_required_keys():
    st = BridgeState(NOON)
    snap = st.snapshot(NOON)
    assert set(snap) == {
        "timestamp", "person_present", "person_last_seen", "voice_activity_recent",
        "hotword_count_today", "moved_distance_today", "battery_percent",
    }
    assert snap["person_present"] is False
    assert snap["battery_percent"] is None


def test_restore_same_day_keeps_counters():
    st = BridgeState(NOON)
    st.on_hotword(NOON)
    st.on_battery(15.0, NOON)
    snap = st.snapshot(NOON)
    st2 = BridgeState(NOON + timedelta(minutes=5), persisted=snap)
    assert st2.hotword_count_today == 1
    assert st2.battery_percent == 15.0
    # 低下状態も引き継ぐ → 再起動直後に低下イベントを重複発火しない
    assert st2.on_battery(14.0, NOON + timedelta(minutes=5)) is None


def test_restore_other_day_starts_fresh():
    st = BridgeState(NOON)
    st.on_hotword(NOON)
    snap = st.snapshot(NOON)
    st2 = BridgeState(NOON + timedelta(days=1), persisted=snap)
    assert st2.hotword_count_today == 0
    assert st2.person_last_seen is None


def test_snapshot_write_load_roundtrip(tmp_path):
    path = tmp_path / "sensors.json"
    st = BridgeState(NOON)
    st.on_person(NOON)
    write_snapshot(path, st.snapshot(NOON))
    loaded = load_snapshot(path)
    assert loaded["person_present"] is True
    assert load_snapshot(tmp_path / "nai.json") is None
    (tmp_path / "broken.json").write_text("{{{", encoding="utf-8")
    assert load_snapshot(tmp_path / "broken.json") is None


# --- イベント起動クールダウン ---

def test_event_gate_cooldown(tmp_path):
    gate = EventGate(tmp_path / ".event_tick_last", cooldown_s=600)
    assert gate.allow(NOON) is True
    assert gate.allow(NOON + timedelta(minutes=5)) is False
    assert gate.allow(NOON + timedelta(minutes=10, seconds=1)) is True


def test_event_gate_persists_across_instances(tmp_path):
    path = tmp_path / ".event_tick_last"
    EventGate(path, cooldown_s=600).allow(NOON)
    gate2 = EventGate(path, cooldown_s=600)  # 再起動を模す
    assert gate2.allow(NOON + timedelta(minutes=5)) is False
    assert gate2.allow(NOON + timedelta(minutes=11)) is True


def test_format_event_line():
    line = format_event_line(NOON, "hotword", "名前を呼ばれた", "fired")
    assert line == "2026-07-09T12:00:00\thotword\t名前を呼ばれた\ttick=fired"
