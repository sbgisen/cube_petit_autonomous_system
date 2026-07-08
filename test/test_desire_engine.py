"""desire_engine の純ロジックテスト(ROS不要、stdlib+pytestのみ)。"""
import json
from datetime import datetime

import pytest

from desire_engine import DesireEngine, clamp, night_hours_between

# テスト用の固定時刻(昼間、夜間帯 21-7 の外)
NOON = datetime(2026, 7, 9, 12, 0, 0)


def make_engine(tmp_path, config=None):
    if config is not None:
        cfg = tmp_path / "desire_config.json"
        cfg.write_text(json.dumps(config, ensure_ascii=False), encoding="utf-8")
        return DesireEngine(tmp_path, config_path=cfg)
    return DesireEngine(tmp_path)


SIMPLE_CONFIG = {
    "night_hours": {"start": 21, "end": 7},
    "desires": {
        "好奇心": {"initial": 50, "drift_per_hour": 4},
        "眠い": {"initial": 10, "drift_per_hour": -3, "night_drift_per_hour": 15},
    },
    "action_effects": {"say": {"好奇心": 20}},
}


# --- clamp / 境界値 ---

def test_clamp_boundaries():
    assert clamp(-5) == 0.0
    assert clamp(0) == 0.0
    assert clamp(100) == 100.0
    assert clamp(150) == 100.0
    assert clamp(42.5) == 42.5


# --- 初期状態 ---

def test_initial_values_from_config(tmp_path):
    engine = make_engine(tmp_path, SIMPLE_CONFIG)
    values = engine.load(NOON)
    assert values == {"好奇心": 50.0, "眠い": 10.0}


def test_default_config_copied_to_data_dir(tmp_path):
    engine = make_engine(tmp_path)  # リポジトリ既定configがコピーされる
    assert (tmp_path / "desire_config.json").exists()
    values = engine.load(NOON)
    assert set(values) == set(engine.config["desires"])
    assert all(0 <= v <= 100 for v in values.values())


# --- lazy decay の計算 ---

def test_lazy_decay_two_hours(tmp_path):
    engine = make_engine(tmp_path, SIMPLE_CONFIG)
    engine.save({"好奇心": 50.0, "眠い": 10.0}, now=datetime(2026, 7, 9, 10, 0, 0))
    values = engine.load(NOON)  # 2時間後(昼間)
    assert values["好奇心"] == pytest.approx(58.0)  # 50 + 4*2
    assert values["眠い"] == pytest.approx(4.0)      # 10 - 3*2

def test_lazy_decay_fractional_hour(tmp_path):
    engine = make_engine(tmp_path, SIMPLE_CONFIG)
    engine.save({"好奇心": 50.0, "眠い": 10.0}, now=datetime(2026, 7, 9, 11, 30, 0))
    values = engine.load(NOON)  # 30分後
    assert values["好奇心"] == pytest.approx(52.0)  # 50 + 4*0.5


def test_decay_clamps_to_100(tmp_path):
    engine = make_engine(tmp_path, SIMPLE_CONFIG)
    engine.save({"好奇心": 90.0, "眠い": 50.0}, now=datetime(2026, 7, 9, 6, 0, 0))
    values = engine.load(NOON)  # 6時間後: 90 + 24 = 114 → 100
    assert values["好奇心"] == 100.0


def test_clock_went_backwards(tmp_path):
    engine = make_engine(tmp_path, SIMPLE_CONFIG)
    engine.save({"好奇心": 50.0, "眠い": 10.0}, now=NOON)
    values = engine.load(datetime(2026, 7, 9, 11, 0, 0))  # 過去時刻
    assert values["好奇心"] == 50.0  # driftしない


# --- 夜間帯の計算 ---

def test_night_hours_between_wrapping_midnight():
    # 21時〜翌7時。20:00→22:00 のうち夜間は 21:00→22:00 の1時間
    t0 = datetime(2026, 7, 9, 20, 0, 0)
    t1 = datetime(2026, 7, 9, 22, 0, 0)
    assert night_hours_between(t0, t1, 21, 7) == pytest.approx(1.0)
    # 日をまたぐ: 23:00→翌8:00 のうち夜間は 23:00→7:00 の8時間
    t0 = datetime(2026, 7, 9, 23, 0, 0)
    t1 = datetime(2026, 7, 10, 8, 0, 0)
    assert night_hours_between(t0, t1, 21, 7) == pytest.approx(8.0)


def test_night_hours_between_non_wrapping():
    # 昼の範囲指定(13時〜15時)も動く
    t0 = datetime(2026, 7, 9, 12, 30, 0)
    t1 = datetime(2026, 7, 9, 14, 0, 0)
    assert night_hours_between(t0, t1, 13, 15) == pytest.approx(1.0)


def test_night_drift_applied(tmp_path):
    engine = make_engine(tmp_path, SIMPLE_CONFIG)
    # 22:00→23:00(全部夜間): 眠い = 10 + (-3 + 15)*1 = 22
    engine.save({"好奇心": 50.0, "眠い": 10.0}, now=datetime(2026, 7, 9, 22, 0, 0))
    values = engine.load(datetime(2026, 7, 9, 23, 0, 0))
    assert values["眠い"] == pytest.approx(22.0)


# --- satisfy / on-action ---

def test_satisfy_reduces_value(tmp_path):
    engine = make_engine(tmp_path, SIMPLE_CONFIG)
    engine.save({"好奇心": 50.0, "眠い": 10.0}, now=NOON)
    values = engine.satisfy("好奇心", 30, now=NOON)
    assert values["好奇心"] == pytest.approx(20.0)


def test_satisfy_clamps_to_zero(tmp_path):
    engine = make_engine(tmp_path, SIMPLE_CONFIG)
    engine.save({"好奇心": 10.0, "眠い": 10.0}, now=NOON)
    values = engine.satisfy("好奇心", 999, now=NOON)
    assert values["好奇心"] == 0.0


def test_satisfy_negative_amount_increases(tmp_path):
    engine = make_engine(tmp_path, SIMPLE_CONFIG)
    engine.save({"好奇心": 50.0, "眠い": 10.0}, now=NOON)
    values = engine.satisfy("眠い", -20, now=NOON)
    assert values["眠い"] == pytest.approx(30.0)


def test_satisfy_unknown_desire_raises(tmp_path):
    engine = make_engine(tmp_path, SIMPLE_CONFIG)
    with pytest.raises(KeyError):
        engine.satisfy("存在しない欲求", 10, now=NOON)


def test_on_action_applies_effects(tmp_path):
    engine = make_engine(tmp_path, SIMPLE_CONFIG)
    engine.save({"好奇心": 50.0, "眠い": 10.0}, now=NOON)
    values = engine.on_action("say", now=NOON)
    assert values["好奇心"] == pytest.approx(30.0)  # 50 - 20
    assert values["眠い"] == pytest.approx(10.0)     # 効果なし


def test_on_action_unknown_action_is_noop(tmp_path):
    engine = make_engine(tmp_path, SIMPLE_CONFIG)
    engine.save({"好奇心": 50.0, "眠い": 10.0}, now=NOON)
    values = engine.on_action("dance", now=NOON)
    assert values == {"好奇心": 50.0, "眠い": 10.0}


# --- 壊れた状態ファイル ---

def test_corrupt_state_file_falls_back_to_initial(tmp_path):
    engine = make_engine(tmp_path, SIMPLE_CONFIG)
    (tmp_path / "desires.json").write_text("{{{ not json", encoding="utf-8")
    values = engine.load(NOON)
    assert values == {"好奇心": 50.0, "眠い": 10.0}


def test_state_missing_keys_falls_back(tmp_path):
    engine = make_engine(tmp_path, SIMPLE_CONFIG)
    (tmp_path / "desires.json").write_text('{"foo": 1}', encoding="utf-8")
    values = engine.load(NOON)
    assert values == {"好奇心": 50.0, "眠い": 10.0}


def test_state_with_unknown_desire_ignored(tmp_path):
    engine = make_engine(tmp_path, SIMPLE_CONFIG)
    engine.save({"好奇心": 50.0, "眠い": 10.0, "消された欲求": 70.0}, now=NOON)
    values = engine.load(NOON)
    assert set(values) == {"好奇心", "眠い"}  # configにある欲求だけ
