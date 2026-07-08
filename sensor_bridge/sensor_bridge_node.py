#!/usr/bin/env python3
"""オレンジプチ センサーブリッジ(Phase 1)。

ロボットのセンサー(人検知・ホットワード・VAD・オドメトリ・バッテリー)を購読し、
30秒ごとに ~/petit_claude/orange_petit/sensors.json へスナップショットを書く。
欲求エンジン(desire_engine.py)は読み込み時にこれを消費する(sensor_effects)。

顕著なイベント(30分以上の不在からの人の出現・ホットワード・バッテリー20%割れ)では
events.log に1行追記し、autonomous_tick.sh を即時起動する(クールダウン10分、
autonomous_on フラグがあるときだけ。スナップショット書き込みはフラグと無関係に常時)。

このリポジトリはcolconパッケージではない。api_server.pyと同様に直接実行する:
  source ~/ros/install/setup.bash && python3 sensor_bridge/sensor_bridge_node.py

環境変数:
  PETIT_ROBOT_NS   ロボットの名前空間(既定: cube_petit_orange)
  PETIT_DATA_DIR   データディレクトリの親(既定: ~/petit_claude)
"""
from __future__ import annotations

import math
import os
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import rclpy
from rclpy.node import Node

sys.path.insert(0, str(Path(__file__).resolve().parent))
from bridge_core import (  # noqa: E402
    BridgeState,
    EventGate,
    format_event_line,
    load_snapshot,
    write_snapshot,
)

# メッセージ型は個別にbest-effortで読み込む(無い型のトピックは購読しないだけ)
try:
    from std_msgs.msg import Bool, Empty
except ImportError:
    Bool = Empty = None
try:
    from nav_msgs.msg import Odometry
except ImportError:
    Odometry = None
try:
    from sensor_msgs.msg import BatteryState
except ImportError:
    BatteryState = None
try:
    from people_msgs.msg import PositionMeasurementArray
except ImportError:
    PositionMeasurementArray = None

NS = os.environ.get("PETIT_ROBOT_NS", "cube_petit_orange")
SNAPSHOT_INTERVAL_S = 30.0
LIVENESS_REPORT_S = 10.0
REPO_DIR = Path(__file__).resolve().parents[1]
TICK_SCRIPT = REPO_DIR / "autonomous_tick.sh"


def default_data_dir() -> Path:
    base = Path(os.environ.get("PETIT_DATA_DIR", Path.home() / "petit_claude"))
    return base / "orange_petit"


class SensorBridgeNode(Node):
    def __init__(self) -> None:
        super().__init__("sensor_bridge")
        self.data_dir = default_data_dir()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self.sensors_path = self.data_dir / "sensors.json"
        self.events_path = self.data_dir / "events.log"
        self.enable_flag = self.data_dir / "autonomous_on"

        now = datetime.now()
        self.state = BridgeState(now, persisted=load_snapshot(self.sensors_path))
        self.gate = EventGate(self.data_dir / ".event_tick_last")
        self.counts: dict[str, int] = {}

        # 購読はすべてbest-effort(トピックが無くても落ちない。ROSの購読自体は
        # publisher不在でも成立するので、実際の生死は起動10秒後の受信数で報告する)
        self._sub("person_legs", PositionMeasurementArray,
                  "/object_detection/laser/pair_of_legs_position", self._on_legs)
        self._sub("hotword", Empty, f"/{NS}/detect", self._on_hotword)
        self._sub("vad", Bool, f"/{NS}/vad", self._on_vad)
        self._sub("odom", Odometry, f"/{NS}/diff_drive_controller/odom", self._on_odom)
        self._sub("battery", BatteryState, f"/{NS}/battery_state", self._on_battery)

        self.create_timer(SNAPSHOT_INTERVAL_S, self._write_snapshot)
        self._liveness_timer = self.create_timer(LIVENESS_REPORT_S, self._report_liveness)
        self.get_logger().info(
            f"センサーブリッジ起動 ns={NS} data_dir={self.data_dir} "
            f"snapshot={SNAPSHOT_INTERVAL_S:.0f}s毎")

    def _sub(self, name: str, msg_type, topic: str, callback) -> None:
        if msg_type is None:
            self.get_logger().warning(f"{name}: メッセージ型が読み込めないため購読しない({topic})")
            return
        try:
            self.create_subscription(msg_type, topic, callback, 10)
            self.counts[name] = 0
        except Exception as e:  # noqa: BLE001 — 購読失敗でノード全体を落とさない
            self.get_logger().warning(f"{name}: 購読失敗({topic}): {e}")

    # --- コールバック(薄く。ロジックはbridge_core) ---

    def _on_legs(self, msg) -> None:
        self.counts["person_legs"] += 1
        if not msg.people:
            return
        self._handle_event("person_appeared", self.state.on_person(datetime.now()))

    def _on_hotword(self, _msg) -> None:
        self.counts["hotword"] += 1
        self._handle_event("hotword", self.state.on_hotword(datetime.now()))

    def _on_vad(self, msg) -> None:
        self.counts["vad"] += 1
        self.state.on_vad(bool(msg.data), datetime.now())

    def _on_odom(self, msg) -> None:
        self.counts["odom"] += 1
        p = msg.pose.pose.position
        self.state.on_odom(p.x, p.y, datetime.now())

    def _on_battery(self, msg) -> None:
        self.counts["battery"] += 1
        if math.isnan(msg.percentage):
            return
        self._handle_event("battery_low", self.state.on_battery(msg.percentage, datetime.now()))

    # --- イベント・スナップショット ---

    def _handle_event(self, kind: str, desc: str | None) -> None:
        if desc is None:
            return
        now = datetime.now()
        if not self.enable_flag.exists():
            action = "disabled"  # 自律行動が無効ならtickは起動しない(記録だけ残す)
        elif self.gate.allow(now):
            action = "fired"
            self._fire_tick(desc)
        else:
            action = "cooldown"
        line = format_event_line(now, kind, desc, action)
        try:
            with self.events_path.open("a", encoding="utf-8") as f:
                f.write(line + "\n")
        except OSError as e:
            self.get_logger().warning(f"events.log 追記失敗: {e}")
        self.get_logger().info(f"イベント: {line}")
        self._write_snapshot()  # イベント時は即時スナップショットも更新

    def _fire_tick(self, desc: str) -> None:
        """autonomous_tick.sh を即時起動する(fire and forget)。

        NOTE: 本来は --event "<desc>" を渡してプロンプトに「きっかけ」を注入したいが、
        現状のtickは未知の引数で exit 1 するため引数なしで呼ぶ。
        パススルー対応後にここへ ["--event", desc] を足す(INTEGRATION_NOTES.md参照)。
        """
        if not TICK_SCRIPT.exists():
            self.get_logger().warning(f"tickスクリプトが無い: {TICK_SCRIPT}")
            return
        try:
            subprocess.Popen(
                [str(TICK_SCRIPT)],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                start_new_session=True,
            )
            self.get_logger().info(f"tick起動: きっかけ={desc}")
        except OSError as e:
            self.get_logger().warning(f"tick起動失敗: {e}")

    def _write_snapshot(self) -> None:
        try:
            write_snapshot(self.sensors_path, self.state.snapshot(datetime.now()))
        except OSError as e:
            self.get_logger().warning(f"sensors.json 書き込み失敗: {e}")

    def _report_liveness(self) -> None:
        """起動10秒後に1回だけ、どのトピックが生きているかを報告する。"""
        self._liveness_timer.cancel()
        live = [f"{n}({c})" for n, c in self.counts.items() if c > 0]
        dead = [n for n, c in self.counts.items() if c == 0]
        self.get_logger().info(
            f"起動{LIVENESS_REPORT_S:.0f}秒: 受信あり={live or ['なし']} 未受信={dead or ['なし']}"
            "(未受信トピックも購読は継続する)")


def main() -> None:
    rclpy.init()
    node = SensorBridgeNode()
    try:
        rclpy.spin(node)
    except KeyboardInterrupt:
        pass
    finally:
        node._write_snapshot()  # 終了時に最終状態を残す(再起動時に引き継ぐ)
        node.destroy_node()
        if rclpy.ok():
            rclpy.shutdown()


if __name__ == "__main__":
    main()
