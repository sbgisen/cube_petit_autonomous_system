# cube_petit_autonomous_system

オレンジプチ(cube_petit)の自律行動システム。「20分に1回起きて、欲求を見て、
一言つぶやいたり移動したりして、日記を書いて眠る」を実現する。

[embodied-claude](https://github.com/AiriYokochi/embodied-claude)(M5Stackのぷちたち)の
アーキテクチャを設計図に、オレンジプチ(ROS 2ロボット)向けに書き下ろしたもの。
コードのコピーではなく同じ概念の独自実装。

## アーキテクチャ(3層)

```
[熟考層] claude -p またはローカルLLM(cronで20分毎)    ← このリポジトリ。ここだけトークン消費
   ↑ SOUL.md + 欲求(desires.json) + 日記ダイジェスト
   ↓ 閉じた行動メニュー(MCPツール)から選択するだけ
[習慣層] 行動実行(ROS: ナビ・発話)                    ← 既存のcube_petitスタック。0トークン
[反射層] 即応(障害物回避など)                         ← 既存のNav2安全層など。0トークン
```

このリポジトリは**熟考層**のみ。実行は既存のROSスタック(speech_action_server /
Nav2 / web_interface API)に委譲する。

## 構成

| ファイル | 役割 |
|---|---|
| `autonomous_tick.sh` | cronから呼ばれる本体。プロンプトを組み立ててバックエンド(`claude -p` またはローカルLLM)を実行 |
| `desire/desire_engine.py` | 欲求エンジン(標準ライブラリのみ)。時間経過drift+lazy decay |
| `sensor_bridge/sensor_bridge_node.py` | センサーブリッジ(Phase 1)。ROSトピック→sensors.json+イベント起動 |
| `watchdog/watchdog.py` | 起動・生存監視。期待するノード/トピックが上がらなければ通知+日記(rclpy不要) |
| `ros_mcp/tools_impl.py` | 行動メニューの実装本体(MCP非依存の素のPython関数+OpenAI互換ツールスキーマ) |
| `ros_mcp/server.py` | ロボット制御MCPサーバー(Claude用の薄いラッパー。実装はtools_impl) |
| `runner/build_prompt.py` | プロンプト組み立て(SOUL+欲求+日記+ハードルール)。**バックエンド共通** |
| `runner/openai_runner.py` | OpenAI互換エンドポイント(Ollama等)用のツール呼び出しループ(標準ライブラリのみ) |
| `config/desire_config.json` | 欲求定義のデフォルト(初回起動時にデータディレクトリへコピー) |
| `diary_web/server.py` | 日記閲覧Webページ「オレンジプチのにっき」(標準ライブラリのみ) |
| `SOUL.md.example` | 性格の初期ドラフト(初回起動時にコピー。**ありさんが育てる**) |
| `.mcp.json` | claudeにros_mcpサーバーを登録する設定 |

### データディレクトリ `~/petit_claude/orange_petit/`

初回実行時に自動作成される(リポジトリと分離。gitには入れない)。

```
autonomous_on        ← 有効化フラグ(存在すれば動く。デフォルトは無し=無効)
settings.json        ← アクティブ時間帯(デフォルト 09:00-21:00)+頭脳バックエンド設定
SOUL.md              ← 性格(exampleからコピーされる。自由に編集してよい)
desire_config.json   ← 欲求定義(リポジトリのデフォルトからコピーされる)
desires.json         ← 欲求の現在値(エンジンが管理)
sensors.json         ← センサースナップショット(センサーブリッジが30秒毎に書く)
events.log           ← 顕著なイベントの記録(人が来た・呼ばれた・バッテリー低下)
expect_running       ← 起動監視の期待フラグ(あればスタック全停止も警報対象)
watch_config.json    ← 起動監視の定義(リポジトリのwatchdog/watch_config.jsonからコピー)
watchdog_state.json  ← 起動監視の状態(watchdogが管理)
diary/YYYY-MM-DD.md  ← 日記(オレンジプチの記憶)
logs/YYYY-MM-DD.log  ← tickの実行ログ
```

## セットアップ

```bash
cd /home/cube-petit/work/worktrees/cube_petit_autonomous_system
uv venv .venv
uv pip install --python .venv/bin/python mcp
chmod +x autonomous_tick.sh
./autonomous_tick.sh --dry-run   # プロンプトが表示されればOK
```

### crontab(ありさんが手で入れる。このリポジトリは勝手に入れない)

```cron
*/20 * * * * /home/cube-petit/work/worktrees/cube_petit_autonomous_system/autonomous_tick.sh
```

### 有効化 / 無効化

```bash
touch ~/petit_claude/orange_petit/autonomous_on   # 有効化
rm    ~/petit_claude/orange_petit/autonomous_on   # 無効化(即時。次のtickから何もしない)
```

**デフォルトは無効**。フラグがなければtickは静かに終了する(exit 0)。

## 頭脳のバックエンド(Claude / ローカルLLM)

熟考層のLLMは差し替え可能(Phase 0.5)。`~/petit_claude/orange_petit/settings.json` の
`backend` で切り替える。

| backend | 実行方式 | 用途 |
|---|---|---|
| `claude`(デフォルト・**推奨**) | `claude -p --model haiku` + MCPサーバー | 性格表現が安定。サブスク枠で動く |
| `openai_compat` | `runner/openai_runner.py` がOpenAI互換APIをツールループで叩く | Ollama等のローカルLLM。省トークン・オフライン |

設定例(Ollamaの場合):

```json
{
  "active_hours": {"start": "09:00", "end": "21:00"},
  "backend": "openai_compat",
  "openai_compat": {
    "base_url": "http://localhost:11434/v1",
    "model": "qwen3:8b",
    "api_key": "ollama"
  }
}
```

- `backend` が未指定・不明な値のときは **claude にフォールバック**(ログに警告)
- 依存追加なし: openai_runnerは標準ライブラリ(urllib)のみ。openaiパッケージは入れていない
- 切り替えの確認: `./autonomous_tick.sh --dry-run` が `backend: ...` と組み立て済み
  プロンプトを表示する

**人格の同一性(personality parity)**: SOUL.md・欲求・日記ダイジェスト・ハードルールの
プロンプトは `runner/build_prompt.py` で組み立てて両バックエンドで共有し、行動メニューの
実装も `ros_mcp/tools_impl.py` を共有する(MCPサーバーもOpenAI互換ループも同じ関数を呼ぶ)。
つまり頭脳が変わっても「同じ性格・同じ記憶・同じ体」。

安全設計も同等: openai_compatでもツールはtools_implの閉じたメニューのみで、
ツール呼び出しは**最大15回**でハードキャップ(暴走防止)。

**注意**: openai_compatパスはテスト(偽のモデル応答+ローカルスタブサーバー)で検証済みだが、
**実物のローカルLLM(Ollama等)ではまだ動かしていない**。初回はモデルのtool calling対応
(例: qwen3, llama3.1 など)を確認しつつ `--dry-run` → 手動tickで様子を見ること。

## 欲求エンジン

- 各欲求は 0-100 の値。`drift_per_hour` で時間とともに変化し、
  夜間帯(21時〜7時)は `night_drift_per_hour` が加算される(眠気は夜に上がる)
- 状態は読み込み時に経過時間ぶんまとめて計算する(**lazy decay**)。常駐プロセス不要
- `action_effects` で「行動→どの欲求がどれだけ満たされるか」を定義
  (say→おしゃべりしたい・かまってほしいが下がる、move_to→好奇心が下がる)

```bash
python3 desire/desire_engine.py show               # 現在値
python3 desire/desire_engine.py satisfy 好奇心 30   # 手で満たす
python3 desire/desire_engine.py on-action say      # 行動効果を適用
python3 desire/desire_engine.py apply-sensors      # センサー影響を明示的に適用
```

## Phase 1: センサーブリッジ(sensor_bridge)

ロボットのセンサーを欲求エンジンにつなぐ小さなrclpyノード。購読するのは:

| 信号 | トピック | 型 |
|---|---|---|
| 人検知(脚) | `/object_detection/laser/pair_of_legs_position` | people_msgs/PositionMeasurementArray |
| ホットワード | `/{ns}/detect` | std_msgs/Empty |
| 声(VAD) | `/{ns}/vad` | std_msgs/Bool |
| オドメトリ | `/{ns}/diff_drive_controller/odom` | nav_msgs/Odometry |
| バッテリー | `/{ns}/battery_state` | sensor_msgs/BatteryState |

(`{ns}` は環境変数 `PETIT_ROBOT_NS`、既定 `cube_petit_orange`)

購読はすべてbest-effort — トピックが無くても落ちず、起動10秒後に
どの信号が生きているかをログに報告する。

**やること**は2つ:

1. **スナップショット**: 30秒ごとに `~/petit_claude/orange_petit/sensors.json` に
   ローリング状態を書く(person_present / person_last_seen / voice_activity_recent /
   hotword_count_today / moved_distance_today / battery_percent)。
   欲求エンジンは読み込み時にこれを消費し、configの `sensor_effects` ルールで
   欲求へ反映する(lazy。ブリッジが止まって古くなったスナップショットは無視)。
   例: 人がいない時間が長いほど「かまってほしい」↑、名前を呼ばれると
   「おしゃべりしたい」↑、バッテリー20%未満で「眠い」↑。しきい値・量は
   `desire_config.json` の `sensor_effects` で調整できる
   (**注**: sensor_effectsの値は欲求に加算=正で高まる。action_effectsとは逆向き)
2. **イベント起動**: 顕著な変化(30分以上の不在からの人の出現・ホットワード・
   バッテリー20%割れ)で `events.log` に1行残し、`autonomous_tick.sh` を即時起動する
   (「人が来たら気づいて起きる」)。クールダウン10分。`autonomous_on` フラグが
   無いときはtickを起動しない(記録だけ残す)

起動方法(colconパッケージではないので直接実行):

```bash
source ~/ros/install/setup.bash
python3 sensor_bridge/sensor_bridge_node.py
```

常駐させる例(どちらもありさんが手で入れる):

```bash
# 手軽に
source ~/ros/install/setup.bash && nohup python3 sensor_bridge/sensor_bridge_node.py >/dev/null 2>&1 &
```

```ini
# ~/.config/systemd/user/petit-sensor-bridge.service
[Unit]
Description=Orange Petit sensor bridge

[Service]
ExecStart=/bin/bash -lc 'source %h/ros/install/setup.bash && exec python3 %h/work/worktrees/cube_petit_autonomous_system/sensor_bridge/sensor_bridge_node.py'
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
```

(`systemctl --user enable --now petit-sensor-bridge` で有効化)

既存デプロイでの有効化と、tickへの `--event` パススルーは
`sensor_bridge/INTEGRATION_NOTES.md` を参照。

テスト:

```bash
uv run --no-project --with pytest -- python -m pytest test -v
# ROS環境をsource済みのシェルではPYTHONPATH経由でROSのpytestプラグインが
# 読み込まれて失敗するので: env -u PYTHONPATH uv run --no-project --with pytest -- python -m pytest test -v
```

## 起動・生存監視(watchdog)

「ROSのログを見て、起動しなかったら通知する」(ありさん依頼)。期待するノード/
トピックが上がってこないとき(例: RealSenseとAIカメラのUSB帯域の取り合いで
カメラの起動が失敗する)、Slack等に通知してオレンジプチの日記にも一言残す。

rclpy不要: `ros2 node list` / `ros2 topic list` をタイムアウトつきsubprocessで
定期実行するだけ(既定60秒毎)。ロジックは `watchdog/watch_core.py`(純ロジック・
テスト済み)、`watchdog/watchdog.py` は配線のみ。

### 監視グループと状態機械

`watchdog/watch_config.json`(初回起動時にデータディレクトリへコピー。以後は
そちらを編集)にグループを定義する。デフォルトは実機のlaunch構成から:
カメラ(RealSense)・LiDAR・台車(制御)・おしゃべり(TTS)・聞き取り(マイク)、
それとナビゲーション(常時起動ではないので `enabled: false`)。

- 名前の `{ns}` は `PETIT_ROBOT_NS`(既定 `cube_petit_orange`)に置換。
  `/`始まりは完全一致、それ以外は部分一致(LAUNCH_NODE_MARKERS方式)
- **grace_sec**: 不在を観測してもこの秒数は様子を見る(起動直後の順番待ちを
  誤検知しない)。超えたら**新規の失敗として1回だけ**通知+日記。復帰したら
  「✅ …が復帰しました」を通知(状態遷移でのみ発火。毎分スパムしない)
- **restart_command**(任意): 失敗時にシェルで1回だけ実行し結果を通知
  (クールダウン10分)。デフォルトはすべて `null`(勝手に再起動しない)
- 状態は `watchdog_state.json` に永続化されるので、常駐でなくcronから
  `--once` を繰り返す運用でもgrace・重複抑止が機能する

### 「システムオフ」との区別(expect_running)

`ros2 node list` が空(スタック丸ごと停止)は「意図的に落としている」とみなし、
**警報しない**。ロボットが起動しているべき時間は所有者(または将来のbringup
フック)がフラグを立てる:

```bash
touch ~/petit_claude/orange_petit/expect_running   # 起動しているはず(全停止も警報)
rm    ~/petit_claude/orange_petit/expect_running   # 落としている(全停止は警報しない)
```

フラグがあるのにノードが1つも無ければ「スタック丸ごと起動失敗」として
**1件だけ**通知する(グループごとの警報スパムはしない)。一部のノードだけ
生きている場合はフラグに関係なくグループ監視が働く(ロボットは起動している
はずなので)。

### 通知先の設定(notify_command)

データディレクトリの `settings.json` に通知コマンドを書く(未設定ならログのみ。
特定マシンのパスはリポジトリに埋め込まない):

```json
{
  "active_hours": {"start": "09:00", "end": "21:00"},
  "notify_command": "/path/to/slack-notify"
}
```

失敗時に `<notify_command> "⚠️ カメラ(RealSense) が起動していません(ノード 0/1、…)"`
のように1引数で呼ばれる。

### 実行

```bash
source ~/ros/install/setup.bash   # ROS_DOMAIN_ID・RMWをロボットと揃える(重要)
python3 watchdog/watchdog.py --once   # 1回チェックして状態表示(終了コード 0=健全)
python3 watchdog/watchdog.py          # 60秒毎のループ(常駐)
```

常駐させる例(どちらもありさんが手で入れる):

```bash
# 手軽に
source ~/ros/install/setup.bash && nohup python3 watchdog/watchdog.py >> ~/petit_claude/orange_petit/logs/watchdog.log 2>&1 &
```

```ini
# ~/.config/systemd/user/petit-watchdog.service
[Unit]
Description=Orange Petit node watchdog

[Service]
ExecStart=/bin/bash -lc 'source %h/ros/install/setup.bash && exec python3 %h/work/worktrees/cube_petit_autonomous_system/watchdog/watchdog.py'
Restart=on-failure
RestartSec=10

[Install]
WantedBy=default.target
```

(`systemctl --user enable --now petit-watchdog` で有効化)

将来bringupの自動起動に足すときはこの1行(フラグ立て+常駐起動):

```bash
touch ~/petit_claude/orange_petit/expect_running && nohup python3 ~/work/worktrees/cube_petit_autonomous_system/watchdog/watchdog.py >> ~/petit_claude/orange_petit/logs/watchdog.log 2>&1 &
```

v1は**存在チェックのみ**(ノード・トピックがあるか)。Hz監視(出ているけど
止まっている)はv2。

## MCPツール(閉じた行動メニュー)

| ツール | 内容 |
|---|---|
| `get_state()` | 欲求+時刻+起動中ROSノード+バッテリー |
| `say(text, emotion)` | 発話(`/{ns}/speech_action_server` へSpeechアクション送信。60文字制限) |
| `list_places()` | 移動可能な場所一覧(web API `GET /places`) |
| `move_to(place)` | 場所へ移動(`/{ns}/navigation/goal_pose` にPoseStampedをpublish。web UIと同じ経路) |
| `write_diary(text)` | 日記に1行追記 |
| `satisfy_desire(name, amount)` | 欲求を手で満たす |

すべてタイムアウト保護つき。ロボット(TTS・ナビ・web API)が動いていなければ
フレンドリーなエラー文字列を返すだけで、tick自体は失敗しない。

## 日記Webページ(diary_web)

オレンジプチの日記(`~/petit_claude/orange_petit/diary/YYYY-MM-DD.md`)を
日記帳らしい見た目でLANに公開する。標準ライブラリのみ(venv不要)。

```bash
python3 diary_web/server.py            # 0.0.0.0:8807 で起動
python3 diary_web/server.py --port 8888
```

スマホから **http://\<ロボットのIP\>:8807/** で閲覧できる。新しい日付・新しい
書き込みが上。desires.json があれば「いまの気持ち」メーターも表示する
(なければ日記だけ)。45秒ごとに自動更新。

常駐させたいときの例(どちらもありさんが手で入れる):

```bash
# 手軽に
nohup python3 diary_web/server.py >/dev/null 2>&1 &
```

```ini
# ~/.config/systemd/user/petit-diary-web.service
[Unit]
Description=Orange Petit diary web

[Service]
ExecStart=/usr/bin/python3 /home/cube-petit/work/worktrees/cube_petit_autonomous_system/diary_web/server.py
Restart=on-failure

[Install]
WantedBy=default.target
```

(`systemctl --user enable --now petit-diary-web` で有効化)

## 安全設計

1. **デフォルト無効**: `autonomous_on` フラグがなければ何もしない
2. **閉じた行動メニュー**: `--allowedTools "mcp__ros"` + `--permission-mode dontAsk` で
   MCPツール以外は全部拒否(Bash・ファイル編集は不可)。`--strict-mcp-config` で
   他のMCPサーバーも読み込まない
3. **アクティブ時間帯**: settings.jsonの時間帯外はスキップ(デフォルト 09:00-21:00)
4. **多重起動防止**: flockで前回tickの実行中はスキップ
5. **発話は60文字以内・音量30**、ナビは既存のNav2安全層(コストマップ)に委譲
6. **ハードルール**をプロンプトに埋め込み: 行動は最大2つ、最後に必ず日記、
   ロボット停止中は日記のみ、ループ禁止

## claude CLI まわりのメモ(2.1.204で確認)

- 実際の呼び出し(autonomous_tick.sh内):

  ```bash
  claude -p "$PROMPT" --model haiku \
    --mcp-config .mcp.json --strict-mcp-config \
    --allowedTools "mcp__ros" --permission-mode dontAsk \
    --setting-sources project --no-session-persistence --output-format json
  ```

- `--max-turns` はこのバージョンに**存在しない**ため使っていない。
  ターン暴走の防止はハードルール+閉じたツールメニューで担保
- `--permission-mode dontAsk` により、許可外ツールは確認プロンプトなしで拒否される
  (体内PCのPermissionRequestフック=Slack承認待ちが `-p` モードで刺さらないように、
  `--setting-sources project` でユーザー設定のフック自体も読み込まない)
- 定常tickは `--model haiku`(サブスク枠の消費を最小に)

## SOUL.md について

`SOUL.md.example` は控えめな初期ドラフト。実体はデータディレクトリの
`~/petit_claude/orange_petit/SOUL.md`(初回tickで自動コピー)。
**ありさんが自由に書き換えて性格を育ててください**(リポジトリ側の変更は不要)。

## Phase 1 以降(予定)

- ~~desire-systemへのセンサー入力(人検知・バッテリー→sensor_effects)~~ → sensor_bridge で実装済み
- ~~イベント起動(人検知で起きる)~~ → sensor_bridge で実装済み(tickの`--event`パススルーは未配線)
- 長期記憶(memory-mcp相当)
- animaとの役割整理(反射層専任化)
- 詳細: orange_petit_claude/plans/autonomous_petit_plan.md
