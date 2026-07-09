"""watchdog/watch_core.py の状態機械テスト(ROS不要・偽の観測+偽時計)。"""
import sys
from datetime import datetime, timedelta
from pathlib import Path

# conftest.py には手を入れず、このファイルでパスを通す
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "watchdog"))

from watch_core import (  # noqa: E402
    WatchEngine,
    WatchGroup,
    check_group,
    load_groups,
    matches,
)

T0 = datetime(2026, 7, 9, 10, 0, 0)


def at(seconds: float) -> datetime:
    return T0 + timedelta(seconds=seconds)


def camera_group(**kw) -> WatchGroup:
    defaults = dict(
        name="カメラ(RealSense)",
        nodes=["/cube_petit_orange/camera/camera"],
        topics=["/cube_petit_orange/camera/camera/color/image_raw"],
        grace_sec=60,
    )
    defaults.update(kw)
    return WatchGroup(**defaults)


HEALTHY_NODES = ["/cube_petit_orange/camera/camera", "/rosout"]
HEALTHY_TOPICS = ["/cube_petit_orange/camera/camera/color/image_raw"]


def kinds(events):
    return [e.kind for e in events]


# --- 照合・設定読み込み ---

def test_matches_exact_and_substring():
    listed = ["/cube_petit_orange/camera/camera", "/cube_petit_orange/emcl"]
    assert matches("/cube_petit_orange/emcl", listed)          # 完全一致
    assert not matches("/emcl", listed)                        # "/"始まりは部分一致しない
    assert matches("emcl", listed)                             # マーカー(部分一致)
    assert not matches("realsense", listed)


def test_check_group_reports_missing():
    g = camera_group()
    missing_nodes, missing_topics = check_group(g, ["/rosout"], [])
    assert missing_nodes == ["/cube_petit_orange/camera/camera"]
    assert missing_topics == ["/cube_petit_orange/camera/camera/color/image_raw"]
    assert check_group(g, HEALTHY_NODES, HEALTHY_TOPICS) == ([], [])


def test_load_groups_templating_and_defaults():
    config = {"groups": [
        {"name": "カメラ", "nodes": ["/{ns}/camera/camera"],
         "topics": ["/{ns}/camera/camera/color/image_raw"]},
        {"name": "ナビ", "nodes": ["emcl"], "grace_sec": 120, "enabled": False,
         "restart_command": "echo restart"},
    ]}
    groups = load_groups(config, "cube_petit_orange")
    assert groups[0].nodes == ["/cube_petit_orange/camera/camera"]
    assert groups[0].topics == ["/cube_petit_orange/camera/camera/color/image_raw"]
    assert groups[0].grace_sec == 60 and groups[0].enabled
    assert groups[0].restart_command is None
    assert groups[1].grace_sec == 120 and not groups[1].enabled
    assert groups[1].restart_command == "echo restart"


def test_load_groups_requires_name():
    import pytest
    with pytest.raises(ValueError):
        load_groups({"groups": [{"nodes": ["/x"]}]}, "ns")


# --- 状態機械: grace・失敗・復帰 ---

def test_ok_stays_ok_no_events():
    engine = WatchEngine([camera_group()])
    assert engine.evaluate(HEALTHY_NODES, HEALTHY_TOPICS, False, at(0)) == []
    assert engine.evaluate(HEALTHY_NODES, HEALTHY_TOPICS, False, at(60)) == []
    assert engine.healthy()


def test_missing_within_grace_no_alert():
    engine = WatchEngine([camera_group(grace_sec=60)])
    assert engine.evaluate(["/rosout"], [], False, at(0)) == []  # pending開始
    assert engine.evaluate(["/rosout"], [], False, at(30)) == []  # まだgrace内
    assert not engine.healthy()  # pendingは不健全扱い


def test_failure_fires_once_after_grace():
    engine = WatchEngine([camera_group(grace_sec=60)])
    engine.evaluate(["/rosout"], [], False, at(0))
    events = engine.evaluate(["/rosout"], [], False, at(60))
    assert kinds(events) == ["failure"]
    assert "カメラ(RealSense)" in events[0].message
    assert "ノード 0/1" in events[0].message
    assert "/cube_petit_orange/camera/camera/color/image_raw" in events[0].message
    assert events[0].diary  # 日記の一言つき
    # 繰り返しの観測では再警報しない
    assert engine.evaluate(["/rosout"], [], False, at(120)) == []
    assert not engine.healthy()


def test_zero_grace_fails_immediately():
    engine = WatchEngine([camera_group(grace_sec=0)])
    assert kinds(engine.evaluate(["/rosout"], [], False, at(0))) == ["failure"]


def test_recovery_event_after_failure():
    engine = WatchEngine([camera_group(grace_sec=0)])
    engine.evaluate(["/rosout"], [], False, at(0))
    events = engine.evaluate(HEALTHY_NODES, HEALTHY_TOPICS, False, at(60))
    assert kinds(events) == ["recovery"]
    assert "復帰" in events[0].message
    assert engine.healthy()


def test_pending_recovery_is_silent():
    """grace内に復帰したら何も言わない(failureしていないのでrecoveryもなし)。"""
    engine = WatchEngine([camera_group(grace_sec=60)])
    engine.evaluate(["/rosout"], [], False, at(0))
    assert engine.evaluate(HEALTHY_NODES, HEALTHY_TOPICS, False, at(30)) == []
    assert engine.healthy()


def test_topic_missing_alone_triggers_failure():
    """ノードはいるがトピックが無い(起動途中で固まった等)も失敗。"""
    engine = WatchEngine([camera_group(grace_sec=0)])
    events = engine.evaluate(HEALTHY_NODES, [], False, at(0))
    assert kinds(events) == ["failure"]
    assert "ノード 1/1" in events[0].message
    assert "トピック" in events[0].message


def test_disabled_group_never_alerts():
    engine = WatchEngine([camera_group(grace_sec=0, enabled=False)])
    assert engine.evaluate(["/rosout"], [], False, at(0)) == []
    assert engine.healthy()


# --- 再起動コマンド(1エピソード1回・クールダウン) ---

def test_restart_emitted_with_failure():
    engine = WatchEngine([camera_group(grace_sec=0, restart_command="echo r")])
    events = engine.evaluate(["/rosout"], [], False, at(0))
    assert kinds(events) == ["failure", "restart"]
    assert events[1].restart_command == "echo r"
    # 失敗が続いても再実行しない(エピソード内1回)
    assert engine.evaluate(["/rosout"], [], False, at(60)) == []


def test_restart_cooldown_across_episodes():
    engine = WatchEngine([camera_group(grace_sec=0, restart_command="echo r")],
                         restart_cooldown_s=600)
    assert kinds(engine.evaluate(["/rosout"], [], False, at(0))) == ["failure", "restart"]
    engine.evaluate(HEALTHY_NODES, HEALTHY_TOPICS, False, at(60))     # 復帰
    # 10分以内の再失敗: failureは出るがrestartはクールダウンで抑止
    assert kinds(engine.evaluate(["/rosout"], [], False, at(120))) == ["failure"]
    engine.evaluate(HEALTHY_NODES, HEALTHY_TOPICS, False, at(180))    # 復帰
    # クールダウン明けの失敗では再びrestart
    assert kinds(engine.evaluate(["/rosout"], [], False, at(700))) == ["failure", "restart"]


# --- 全体ゲート(expect_running) ---

def test_system_off_without_flag_no_alerts():
    engine = WatchEngine([camera_group(grace_sec=0)])
    events = engine.evaluate([], [], False, at(0))
    assert kinds(events) == ["system_off"]
    assert engine.healthy()  # 意図的オフは健全扱い
    # 何度観測しても警報にはならない
    assert kinds(engine.evaluate([], [], False, at(600))) == ["system_off"]


def test_system_down_with_flag_single_alert_no_group_spam():
    engine = WatchEngine([camera_group(grace_sec=0),
                          WatchGroup(name="LiDAR", nodes=["/x/lidar"], grace_sec=0)],
                         system_grace_s=120)
    assert engine.evaluate([], [], True, at(0)) == []       # grace内
    events = engine.evaluate([], [], True, at(120))
    assert kinds(events) == ["system_down"]                  # グループ個別のスパムなし
    assert not engine.healthy()
    assert engine.evaluate([], [], True, at(240)) == []      # 再警報しない


def test_system_recovery_and_groups_resume():
    engine = WatchEngine([camera_group(grace_sec=0)], system_grace_s=0)
    engine.evaluate([], [], True, at(0))                     # system_down
    events = engine.evaluate(HEALTHY_NODES, HEALTHY_TOPICS, True, at(60))
    assert kinds(events) == ["system_recovered"]
    assert engine.healthy()


def test_frozen_group_state_recovers_after_intentional_off():
    """グループ失敗→システム全体オフ(フラグなし)→健全に復帰、でrecoveryが出る。"""
    engine = WatchEngine([camera_group(grace_sec=0)])
    engine.evaluate(["/rosout"], [], False, at(0))           # failure
    engine.evaluate([], [], False, at(60))                   # 意図的オフ(状態凍結)
    events = engine.evaluate(HEALTHY_NODES, HEALTHY_TOPICS, False, at(120))
    assert kinds(events) == ["recovery"]


# --- 状態の保存・復元(--once の繰り返し実行対応) ---

def test_state_roundtrip_preserves_grace_and_dedup():
    engine = WatchEngine([camera_group(grace_sec=60)])
    engine.evaluate(["/rosout"], [], False, at(0))           # pending開始
    saved = engine.export_state()

    engine2 = WatchEngine([camera_group(grace_sec=60)], state=saved)
    events = engine2.evaluate(["/rosout"], [], False, at(60))
    assert kinds(events) == ["failure"]                      # pending_sinceが引き継がれた
    saved2 = engine2.export_state()

    engine3 = WatchEngine([camera_group(grace_sec=60)], state=saved2)
    assert engine3.evaluate(["/rosout"], [], False, at(120)) == []  # 重複警報なし
    assert kinds(engine3.evaluate(HEALTHY_NODES, HEALTHY_TOPICS, False,
                                  at(180))) == ["recovery"]


def test_state_restore_ignores_garbage():
    garbage = {"groups": {"カメラ(RealSense)": {"status": "banana",
                                                "pending_since": "not-a-date"},
                          "知らないグループ": {"status": "missing"}},
               "system": "not-a-dict"}
    engine = WatchEngine([camera_group(grace_sec=0)], state=garbage)
    assert kinds(engine.evaluate(["/rosout"], [], False, at(0))) == ["failure"]
