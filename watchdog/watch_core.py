"""起動・生存監視(watchdog)の純ロジック(ROS非依存・標準ライブラリのみ)。

watchdog.py はここの薄いラッパに徹する(ros2 CLI呼び出し・通知・日記・再起動の実行)。
テストは test/test_watchdog_core.py(ROS不要)。

状態機械(グループごと):
    ok ──(不在を観測)──▶ pending ──(grace_sec 経過しても不在)──▶ missing
    ▲                        │(復帰: イベントなしで ok へ)          │
    └──────(復帰: recovery イベント)◀───────────────────────────────┘

全体ゲート:
    ros2 node list が空 = 「システムオフ」。expect_running フラグが無ければ
    監視をスキップ(ロボットを意図的に落としているだけ。警報しない)。
    フラグがあれば「システム全体」を1つの擬似グループとして扱い、グループ個別の
    警報スパムはしない。
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime

DEFAULT_GRACE_S = 60.0
DEFAULT_SYSTEM_GRACE_S = 120.0
DEFAULT_RESTART_COOLDOWN_S = 10 * 60.0
DEFAULT_INTERVAL_S = 60.0

STATUS_OK = "ok"
STATUS_PENDING = "pending"   # 不在を観測したが grace_sec 以内
STATUS_MISSING = "missing"   # grace_sec を超えて不在(警報済み)


@dataclass
class WatchGroup:
    """監視グループ(watch_config.json の1エントリ)。"""
    name: str
    nodes: list[str] = field(default_factory=list)
    topics: list[str] = field(default_factory=list)
    grace_sec: float = DEFAULT_GRACE_S
    restart_command: str | None = None
    enabled: bool = True


@dataclass
class Event:
    """evaluate() が返す行動指示。wiring(watchdog.py)がこれを実行する。

    kind:
        failure          グループが起動していない(通知+日記)
        recovery         グループが復帰した(通知+日記)
        restart          restart_command を実行せよ(結果は wiring が通知)
        system_down      スタック全体が不在なのに expect_running フラグあり(通知+日記)
        system_recovered スタック全体が復帰(通知+日記)
        system_off       スタック全体が不在でフラグなし=意図的オフ(ログのみ。通知しない)
    """
    kind: str
    group: str = ""
    message: str = ""            # Slack等への通知文
    diary: str = ""              # 日記に書く一言(オレンジプチの声。空なら書かない)
    restart_command: str | None = None


def load_groups(config: dict, ns: str) -> list[WatchGroup]:
    """watch_config.json の dict から WatchGroup のリストを作る。

    ノード名・トピック名の "{ns}" は名前空間(既定 cube_petit_orange)に置換する。
    name の無いエントリは ValueError。
    """
    groups: list[WatchGroup] = []
    for raw in config.get("groups", []):
        name = raw.get("name")
        if not name:
            raise ValueError(f"watch_config: name の無いグループがあります: {raw}")
        groups.append(WatchGroup(
            name=str(name),
            nodes=[str(n).replace("{ns}", ns) for n in raw.get("nodes", [])],
            topics=[str(t).replace("{ns}", ns) for t in raw.get("topics", [])],
            grace_sec=float(raw.get("grace_sec", DEFAULT_GRACE_S)),
            restart_command=raw.get("restart_command") or None,
            enabled=bool(raw.get("enabled", True)),
        ))
    return groups


def matches(pattern: str, listed: list[str]) -> bool:
    """ノード/トピック名の照合。

    "/" 始まりは完全一致、それ以外は部分一致(web_interfaceのLAUNCH_NODE_MARKERSと
    同じマーカー方式が使える)。
    """
    if pattern.startswith("/"):
        return pattern in listed
    return any(pattern in item for item in listed)


def check_group(group: WatchGroup, nodes: list[str],
                topics: list[str]) -> tuple[list[str], list[str]]:
    """(不在ノード, 不在トピック) を返す。両方空ならグループは健在。"""
    missing_nodes = [n for n in group.nodes if not matches(n, nodes)]
    missing_topics = [t for t in group.topics if not matches(t, topics)]
    return missing_nodes, missing_topics


def _failure_message(group: WatchGroup, missing_nodes: list[str],
                     missing_topics: list[str]) -> str:
    parts = []
    if group.nodes:
        present = len(group.nodes) - len(missing_nodes)
        parts.append(f"ノード {present}/{len(group.nodes)}")
        if missing_nodes:
            parts.append(f"不在: {', '.join(missing_nodes)}")
    if missing_topics:
        parts.append(f"トピック {', '.join(missing_topics)} 不在")
    return f"⚠️ {group.name} が起動していません({'、'.join(parts)})"


class _State:
    """1グループ(またはシステム全体)の状態。"""

    def __init__(self) -> None:
        self.status = STATUS_OK
        self.pending_since: datetime | None = None
        self.last_restart: datetime | None = None

    def step(self, missing: bool, grace_sec: float, now: datetime) -> str | None:
        """観測を1回反映し、遷移("failed"/"recovered")か None を返す。"""
        if missing:
            if self.status == STATUS_OK:
                self.status = STATUS_PENDING
                self.pending_since = now
            if (self.status == STATUS_PENDING
                    and self.pending_since is not None
                    and (now - self.pending_since).total_seconds() >= grace_sec):
                self.status = STATUS_MISSING
                return "failed"
            return None
        was = self.status
        self.status = STATUS_OK
        self.pending_since = None
        return "recovered" if was == STATUS_MISSING else None

    def to_dict(self) -> dict:
        iso = lambda t: t.isoformat(timespec="seconds") if t else None  # noqa: E731
        return {"status": self.status, "pending_since": iso(self.pending_since),
                "last_restart": iso(self.last_restart)}

    @classmethod
    def from_dict(cls, d: dict) -> "_State":
        s = cls()
        if d.get("status") in (STATUS_OK, STATUS_PENDING, STATUS_MISSING):
            s.status = d["status"]
        for attr in ("pending_since", "last_restart"):
            v = d.get(attr)
            if isinstance(v, str):
                try:
                    setattr(s, attr, datetime.fromisoformat(v))
                except ValueError:
                    pass
        return s


class WatchEngine:
    """監視の状態機械。evaluate() に観測(ノード一覧・トピック一覧)を渡すと
    実行すべき Event のリストを返す。副作用なし(実行は watchdog.py)。

    state= に export_state() の戻り値を渡すと前回状態から再開できる
    (--once をcron等で繰り返し呼んでも grace・重複抑止が機能する)。
    """

    def __init__(self, groups: list[WatchGroup], *,
                 restart_cooldown_s: float = DEFAULT_RESTART_COOLDOWN_S,
                 system_grace_s: float = DEFAULT_SYSTEM_GRACE_S,
                 state: dict | None = None):
        self.groups = groups
        self.restart_cooldown_s = float(restart_cooldown_s)
        self.system_grace_s = float(system_grace_s)
        self._states: dict[str, _State] = {g.name: _State() for g in groups}
        self._system = _State()
        self._skipped = False  # 直近の evaluate がシステムオフでスキップだったか
        if state:
            self._restore(state)

    def _restore(self, state: dict) -> None:
        for name, d in (state.get("groups") or {}).items():
            if name in self._states and isinstance(d, dict):
                self._states[name] = _State.from_dict(d)
        if isinstance(state.get("system"), dict):
            self._system = _State.from_dict(state["system"])

    def export_state(self) -> dict:
        return {"groups": {n: s.to_dict() for n, s in self._states.items()},
                "system": self._system.to_dict()}

    # --- 評価 ---

    def evaluate(self, nodes: list[str], topics: list[str],
                 expect_running: bool, now: datetime) -> list[Event]:
        events: list[Event] = []
        if not nodes:
            if not expect_running:
                # 意図的オフ。状態は凍結(復帰時に正しく recovery を出すため)
                self._skipped = True
                return [Event(kind="system_off",
                              message="システムオフ(ノードなし・expect_runningフラグなし)。"
                                      "監視スキップ、警報なし")]
            self._skipped = False
            if self._system.step(True, self.system_grace_s, now) == "failed":
                events.append(Event(
                    kind="system_down",
                    message="⚠️ ROSスタックが丸ごと動いていません"
                            "(expect_runningフラグあり)。起動に失敗しているかも",
                    diary="からだがまだ起きてこないみたい。だれか見て"))
            return events  # 全体不在のときはグループ個別の警報スパムはしない

        self._skipped = False
        if self._system.step(False, self.system_grace_s, now) == "recovered":
            events.append(Event(kind="system_recovered",
                                message="✅ ROSスタックが復帰しました",
                                diary="おはよう、からだが動いた"))
        for group in self.groups:
            if not group.enabled:
                continue
            events.extend(self._evaluate_group(group, nodes, topics, now))
        return events

    def _evaluate_group(self, group: WatchGroup, nodes: list[str],
                        topics: list[str], now: datetime) -> list[Event]:
        missing_nodes, missing_topics = check_group(group, nodes, topics)
        state = self._states[group.name]
        transition = state.step(bool(missing_nodes or missing_topics),
                                group.grace_sec, now)
        if transition == "failed":
            events = [Event(
                kind="failure", group=group.name,
                message=_failure_message(group, missing_nodes, missing_topics),
                diary=f"{group.name}さんが起きてこない。だれか見て")]
            if group.restart_command and (
                    state.last_restart is None
                    or (now - state.last_restart).total_seconds() >= self.restart_cooldown_s):
                state.last_restart = now
                events.append(Event(kind="restart", group=group.name,
                                    restart_command=group.restart_command))
            return events
        if transition == "recovered":
            return [Event(kind="recovery", group=group.name,
                          message=f"✅ {group.name} が復帰しました",
                          diary=f"{group.name}さんが帰ってきた。よかった")]
        return []

    # --- レポート ---

    def healthy(self) -> bool:
        """直近の evaluate 時点で健全か(--once の終了コード用)。

        システムオフ(フラグなし)でスキップした場合は健全扱い。
        """
        if self._skipped:
            return True
        if self._system.status != STATUS_OK:
            return False
        return all(self._states[g.name].status == STATUS_OK
                   for g in self.groups if g.enabled)

    def report(self) -> str:
        """人が読む現在状態(--once の出力用)。"""
        if self._skipped:
            return "system: off (expect_running なし → 警報しない)"
        lines = [f"system: {self._system.status}"]
        for g in self.groups:
            status = self._states[g.name].status if g.enabled else "disabled"
            lines.append(f"{g.name}: {status}")
        return "\n".join(lines)


def load_watch_config(text: str) -> dict:
    """watch_config.json のテキストを読む(トップレベルがdictでなければエラー)。"""
    config = json.loads(text)
    if not isinstance(config, dict):
        raise ValueError("watch_config.json はJSONオブジェクトである必要があります")
    return config
