#!/usr/bin/env python3
"""オレンジプチ 起動・生存監視(watchdog)。

「ROSのログを見て、起動しなかったら通知する」— 期待するノード/トピックが
上がってこないとき(例: RealSenseとAIカメラのUSB帯域の取り合いで起動失敗)、
Slack等に通知して日記にも一言残す。

rclpy不要: `ros2 node list` / `ros2 topic list` をタイムアウトつきsubprocessで叩く。
ロジックは watch_core.py(純ロジック・テスト済み)、ここは配線だけ。

全体ゲート:
  `ros2 node list` が空 = スタック全体が停止 = 「意図的なオフ」とみなして警報しない。
  ロボットが起動しているべきときは所有者(または将来のbringupフック)が
  ~/petit_claude/orange_petit/expect_running を touch しておく。フラグがあるのに
  ノードが1つも無ければ「スタック丸ごと起動失敗」として1件だけ通知する。

通知: データディレクトリの settings.json の `notify_command`(文字列)を使う。
  例: {"notify_command": "/path/to/slack-notify"} → `<command> "<メッセージ>"` を実行。
  未設定ならログに出すだけ(このリポジトリには特定マシンのパスを埋め込まない)。

実行:
  python3 watchdog/watchdog.py --once   # 1回チェックして状態を表示(終了コード=健全性)
  python3 watchdog/watchdog.py          # 60秒ごとのループ(常駐)

環境変数:
  PETIT_ROBOT_NS   ロボットの名前空間(既定: cube_petit_orange)
  PETIT_DATA_DIR   データディレクトリの親(既定: ~/petit_claude)
"""
from __future__ import annotations

import argparse
import json
import os
import shlex
import shutil
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

REPO_DIR = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(Path(__file__).resolve().parent))
sys.path.append(str(REPO_DIR / "ros_mcp"))

from watch_core import (  # noqa: E402
    DEFAULT_INTERVAL_S,
    DEFAULT_RESTART_COOLDOWN_S,
    DEFAULT_SYSTEM_GRACE_S,
    WatchEngine,
    load_groups,
    load_watch_config,
)

from diary import append_diary_entry  # noqa: E402  (ros_mcp/diary.py)

NS = os.environ.get("PETIT_ROBOT_NS", "cube_petit_orange")
DEFAULT_CONFIG = Path(__file__).resolve().parent / "watch_config.json"
ROS2_TIMEOUT_S = 20
NOTIFY_TIMEOUT_S = 30
RESTART_TIMEOUT_S = 120
EMPTY_RETRY_DELAY_S = 3  # ros2 daemonのコールドスタート直後は空が返ることがある


def default_data_dir() -> Path:
    base = Path(os.environ.get("PETIT_DATA_DIR", Path.home() / "petit_claude"))
    return base / "orange_petit"


def log(msg: str) -> None:
    print(f"[{datetime.now():%Y-%m-%d %H:%M:%S}] {msg}", flush=True)


def ros2_list(kind: str) -> list[str] | None:
    """`ros2 {kind} list` の結果(1行1エントリ)。失敗・タイムアウトは None。"""
    try:
        proc = subprocess.run(["ros2", kind, "list"], capture_output=True,
                              text=True, timeout=ROS2_TIMEOUT_S)
    except (OSError, subprocess.TimeoutExpired) as e:
        log(f"ros2 {kind} list 失敗: {e}")
        return None
    if proc.returncode != 0:
        log(f"ros2 {kind} list 失敗(exit {proc.returncode}): {proc.stderr.strip()[:200]}")
        return None
    return [line.strip() for line in proc.stdout.splitlines() if line.strip()]


def list_nodes() -> list[str] | None:
    """ノード一覧。空だったら少し待って1回だけ再確認する。

    ros2 daemonの起動直後は実際にはノードがいても空が返ることがある
    (実機で観測済み)。誤って「システムオフ」扱いしないための保険。
    """
    nodes = ros2_list("node")
    if nodes:
        return nodes
    time.sleep(EMPTY_RETRY_DELAY_S)
    retry = ros2_list("node")
    return nodes if retry is None else retry


class Watchdog:
    def __init__(self, data_dir: Path, config_path: Path | None = None):
        self.data_dir = Path(data_dir)
        self.data_dir.mkdir(parents=True, exist_ok=True)
        # 設定はデータディレクトリのコピーを使う(desire_config と同じ流儀)
        self.config_path = config_path or self.data_dir / "watch_config.json"
        if not self.config_path.exists():
            shutil.copy(DEFAULT_CONFIG, self.config_path)
        config = load_watch_config(self.config_path.read_text(encoding="utf-8"))
        self.interval_s = float(config.get("interval_sec", DEFAULT_INTERVAL_S))
        self.state_path = self.data_dir / "watchdog_state.json"
        self.expect_flag = self.data_dir / "expect_running"
        self.engine = WatchEngine(
            load_groups(config, NS),
            restart_cooldown_s=float(config.get("restart_cooldown_sec",
                                                DEFAULT_RESTART_COOLDOWN_S)),
            system_grace_s=float(config.get("system_grace_sec", DEFAULT_SYSTEM_GRACE_S)),
            state=self._load_state(),
        )
        self.notify_command = self._load_notify_command()
        enabled = [g.name for g in self.engine.groups if g.enabled]
        log(f"watchdog起動 ns={NS} config={self.config_path} "
            f"監視={enabled} notify={'あり' if self.notify_command else 'なし(ログのみ)'}")

    # --- 設定・状態 ---

    def _load_notify_command(self) -> str | None:
        try:
            settings = json.loads((self.data_dir / "settings.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        cmd = settings.get("notify_command") if isinstance(settings, dict) else None
        return cmd if isinstance(cmd, str) and cmd.strip() else None

    def _load_state(self) -> dict | None:
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
            return state if isinstance(state, dict) else None
        except (OSError, ValueError):
            return None

    def _save_state(self) -> None:
        tmp = self.state_path.with_name(self.state_path.name + ".tmp")
        try:
            tmp.write_text(json.dumps(self.engine.export_state(), ensure_ascii=False,
                                      indent=2), encoding="utf-8")
            tmp.replace(self.state_path)
        except OSError as e:
            log(f"状態保存失敗: {e}")

    # --- 出力(通知・日記) ---

    def notify(self, message: str) -> None:
        log(f"通知: {message}")
        if not self.notify_command:
            return
        try:
            proc = subprocess.run(shlex.split(self.notify_command) + [message],
                                  capture_output=True, text=True,
                                  timeout=NOTIFY_TIMEOUT_S)
            if proc.returncode != 0:
                log(f"notify_command 失敗(exit {proc.returncode}): "
                    f"{proc.stderr.strip()[:200]}")
        except (OSError, ValueError, subprocess.TimeoutExpired) as e:
            log(f"notify_command 実行失敗: {e}")

    def write_diary(self, text: str) -> None:
        try:
            append_diary_entry(self.data_dir, text, datetime.now())
            log(f"日記: {text}")
        except OSError as e:
            log(f"日記書き込み失敗: {e}")

    def run_restart(self, group: str, command: str) -> None:
        log(f"再起動コマンド実行({group}): {command}")
        try:
            proc = subprocess.run(command, shell=True, capture_output=True,
                                  text=True, timeout=RESTART_TIMEOUT_S)
            self.notify(f"🔁 {group} の再起動コマンドを実行しました(exit {proc.returncode})")
        except (OSError, subprocess.TimeoutExpired) as e:
            self.notify(f"🔁 {group} の再起動コマンドが失敗しました: {e}")

    # --- 1サイクル ---

    def check_once(self) -> bool:
        """1回チェックしてイベントを処理する。健全なら True。"""
        nodes = list_nodes()
        if nodes is None:
            log("ros2 node list が失敗したためこの回はスキップ(警報しない)")
            return self.engine.healthy()
        topics = ros2_list("topic") if nodes else []
        if topics is None:
            log("ros2 topic list が失敗したためこの回はスキップ(警報しない)")
            return self.engine.healthy()
        events = self.engine.evaluate(nodes, topics, self.expect_flag.exists(),
                                      datetime.now())
        for ev in events:
            if ev.kind == "system_off":
                log(ev.message)
            elif ev.kind == "restart":
                self.run_restart(ev.group, ev.restart_command or "")
            else:  # failure / recovery / system_down / system_recovered
                self.notify(ev.message)
                if ev.diary:
                    self.write_diary(ev.diary)
        self._save_state()
        return self.engine.healthy()

    def loop(self) -> None:
        while True:
            try:
                self.check_once()
            except Exception as e:  # noqa: BLE001 — 監視自体は落とさない
                log(f"チェック中にエラー: {e}")
            time.sleep(self.interval_s)


def main() -> int:
    parser = argparse.ArgumentParser(description="オレンジプチ 起動・生存監視")
    parser.add_argument("--once", action="store_true",
                        help="1回だけチェックして状態を表示(終了コード 0=健全, 1=不健全)")
    parser.add_argument("--config", type=Path, default=None,
                        help="watch_config.json のパス(既定: データディレクトリのコピー)")
    parser.add_argument("--data-dir", type=Path, default=None,
                        help="データディレクトリ(既定: ~/petit_claude/orange_petit)")
    args = parser.parse_args()

    wd = Watchdog(args.data_dir or default_data_dir(), config_path=args.config)
    if args.once:
        healthy = wd.check_once()
        print(wd.engine.report())
        return 0 if healthy else 1
    wd.loop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
