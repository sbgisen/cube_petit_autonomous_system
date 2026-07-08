"""desire_engine の sensor_effects(センサー→欲求)テスト(ROS不要)。"""
import json
from datetime import datetime, timedelta

from desire_engine import DesireEngine, compute_sensor_deltas

NOON = datetime(2026, 7, 9, 12, 0, 0)

# driftゼロにしてセンサー影響だけを観測する
SENSOR_CONFIG = {
    "night_hours": {"start": 21, "end": 7},
    "desires": {
        "かまってほしい": {"initial": 40},
        "おしゃべりしたい": {"initial": 40},
        "眠い": {"initial": 10},
    },
    "sensor_effects": {
        "stale_after_minutes": 10,
        "max_elapsed_hours": 2,
        "rules": [
            {"when": {"key": "person_present", "op": "==", "value": False},
             "per_hour": {"かまってほしい": 4}},
            {"when": {"key": "battery_percent", "op": "<", "value": 20},
             "per_hour": {"眠い": 15}},
            {"when": {"key": "hotword_count_today", "op": "increased"},
             "per_event": {"おしゃべりしたい": 8}},
        ],
    },
}


def make_engine(tmp_path, config=SENSOR_CONFIG):
    cfg = tmp_path / "desire_config.json"
    cfg.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
    return DesireEngine(tmp_path, config_path=cfg)


def snapshot(ts, **kw):
    snap = {"timestamp": ts.isoformat(timespec="seconds"),
            "person_present": True, "person_last_seen": None,
            "voice_activity_recent": False, "hotword_count_today": 0,
            "moved_distance_today": 0.0, "battery_percent": None}
    snap.update(kw)
    return snap


def write_sensors(tmp_path, snap):
    (tmp_path / "sensors.json").write_text(
        json.dumps(snap, ensure_ascii=False), encoding="utf-8")


# --- compute_sensor_deltas(純関数) ---

def test_per_hour_condition_true():
    rules = SENSOR_CONFIG["sensor_effects"]["rules"]
    deltas, _ = compute_sensor_deltas(rules, snapshot(NOON, person_present=False), {}, 2.0)
    assert deltas == {"かまってほしい": 8.0}


def test_per_hour_condition_false_no_delta():
    rules = SENSOR_CONFIG["sensor_effects"]["rules"]
    deltas, _ = compute_sensor_deltas(rules, snapshot(NOON, person_present=True), {}, 2.0)
    assert deltas == {}


def test_per_hour_comparator_less_than():
    rules = SENSOR_CONFIG["sensor_effects"]["rules"]
    deltas, _ = compute_sensor_deltas(rules, snapshot(NOON, battery_percent=15.0), {}, 1.0)
    assert deltas["眠い"] == 15.0
    deltas, _ = compute_sensor_deltas(rules, snapshot(NOON, battery_percent=50.0), {}, 1.0)
    assert "眠い" not in deltas


def test_per_event_counts_increase():
    rules = SENSOR_CONFIG["sensor_effects"]["rules"]
    deltas, last = compute_sensor_deltas(
        rules, snapshot(NOON, hotword_count_today=5), {"hotword_count_today": 3}, 0.0)
    assert deltas["おしゃべりしたい"] == 16.0  # 2回ぶん
    assert last["hotword_count_today"] == 5


def test_per_event_first_time_records_baseline_only():
    rules = SENSOR_CONFIG["sensor_effects"]["rules"]
    deltas, last = compute_sensor_deltas(
        rules, snapshot(NOON, hotword_count_today=7), {}, 0.0)
    assert deltas == {}  # 初回は基準値の記録だけ
    assert last["hotword_count_today"] == 7


def test_per_event_counter_reset_treated_as_new_value():
    """日付が変わってカウンタが減った場合、現在値ぶんを増加として扱う。"""
    rules = SENSOR_CONFIG["sensor_effects"]["rules"]
    deltas, last = compute_sensor_deltas(
        rules, snapshot(NOON, hotword_count_today=2), {"hotword_count_today": 9}, 0.0)
    assert deltas["おしゃべりしたい"] == 16.0
    assert last["hotword_count_today"] == 2


def test_missing_key_and_bad_types_are_safe():
    rules = [{"when": {"key": "battery_percent", "op": "<", "value": 20},
              "per_hour": {"眠い": 15}}]
    deltas, _ = compute_sensor_deltas(rules, {"battery_percent": None}, {}, 1.0)
    assert deltas == {}
    deltas, _ = compute_sensor_deltas(rules, {}, {}, 1.0)
    assert deltas == {}


# --- DesireEngine.apply_sensors(統合) ---

def test_apply_sensors_end_to_end(tmp_path):
    engine = make_engine(tmp_path)
    write_sensors(tmp_path, snapshot(NOON, person_present=False))
    v1 = engine.apply_sensors(NOON)  # 初回: 基準値の記録のみ
    assert v1["かまってほしい"] == 40.0
    later = NOON + timedelta(hours=1)
    write_sensors(tmp_path, snapshot(later, person_present=False, hotword_count_today=1))
    v2 = engine.apply_sensors(later)
    assert v2["かまってほしい"] == 44.0   # 不在1時間 × 4/h
    assert v2["おしゃべりしたい"] == 48.0  # ホットワード1回 × 8
    state = json.loads((tmp_path / "desires.json").read_text(encoding="utf-8"))
    assert state["sensors"]["last_values"]["hotword_count_today"] == 1


def test_apply_sensors_elapsed_capped(tmp_path):
    engine = make_engine(tmp_path)
    write_sensors(tmp_path, snapshot(NOON, person_present=False))
    engine.apply_sensors(NOON)
    later = NOON + timedelta(hours=10)  # ずっと放置されていた
    write_sensors(tmp_path, snapshot(later, person_present=False))
    v = engine.apply_sensors(later)
    assert v["かまってほしい"] == 48.0  # max_elapsed_hours=2 で頭打ち(4×2)


def test_stale_snapshot_is_ignored(tmp_path):
    """ブリッジが止まっていて古いsensors.jsonしか無い → センサー反映しない。"""
    engine = make_engine(tmp_path)
    write_sensors(tmp_path, snapshot(NOON, person_present=False))
    engine.apply_sensors(NOON)
    later = NOON + timedelta(hours=1)  # snapshotはNOONのまま(stale_after=10min超)
    v = engine.apply_sensors(later)
    assert v["かまってほしい"] == 40.0


def test_missing_sensors_json_behaves_like_show(tmp_path):
    engine = make_engine(tmp_path)
    v = engine.apply_sensors(NOON)
    assert v == {"かまってほしい": 40.0, "おしゃべりしたい": 40.0, "眠い": 10.0}
    v = engine.show(NOON)  # showも通常動作のまま
    assert v["かまってほしい"] == 40.0


def test_show_integrates_sensor_effects(tmp_path):
    """rulesがあるconfigでは show() がセンサー影響も反映する(tickは無編集でOK)。"""
    engine = make_engine(tmp_path)
    write_sensors(tmp_path, snapshot(NOON, person_present=False))
    engine.show(NOON)
    later = NOON + timedelta(minutes=30)
    write_sensors(tmp_path, snapshot(later, person_present=False))
    v = engine.show(later)
    assert v["かまってほしい"] == 42.0  # 0.5h × 4/h


def test_sensor_delta_clamped(tmp_path):
    config = json.loads(json.dumps(SENSOR_CONFIG))
    config["sensor_effects"]["rules"] = [
        {"when": {"key": "person_present", "op": "==", "value": False},
         "per_hour": {"かまってほしい": 1000}}]
    engine = make_engine(tmp_path, config)
    write_sensors(tmp_path, snapshot(NOON, person_present=False))
    engine.apply_sensors(NOON)
    later = NOON + timedelta(hours=1)
    write_sensors(tmp_path, snapshot(later, person_present=False))
    v = engine.apply_sensors(later)
    assert v["かまってほしい"] == 100.0  # 0-100にクランプ


def test_default_config_has_sensor_effects(tmp_path):
    """リポジトリ既定configのsensor_effectsが妥当な形をしている。"""
    engine = DesireEngine(tmp_path)  # 既定configがコピーされる
    cfg = engine.config["sensor_effects"]
    assert cfg["rules"], "ルールが空でない"
    for rule in cfg["rules"]:
        assert "when" in rule and "key" in rule["when"]
        assert "per_hour" in rule or "per_event" in rule
        for effects_key in ("per_hour", "per_event"):
            for name in rule.get(effects_key, {}):
                assert name in engine.config["desires"], f"未知の欲求: {name}"
