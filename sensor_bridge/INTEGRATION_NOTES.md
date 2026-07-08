# センサーブリッジ統合メモ(親作業向け)

このブランチは並行作業(ros_mcp/バックエンド抽象化)との衝突を避けるため、
`ros_mcp/*` と `autonomous_tick.sh` に**一切手を入れていない**。
両方がmainに入ったあと、以下を配線してほしい。

> **状態(2026-07-09)**: 1章(--eventパススルー)と2章(データディレクトリのconfigへの
> sensor_effectsマージ)は配線済み。残りは4章(ros_mcpのget_state差し替え)のみで、これは任意。

## 1. autonomous_tick.sh に `--event` パススルーが必要

現状のtickは未知の引数で `exit 1` する(`*) echo "Unknown option: $1" >&2; exit 1`)。
そのためブリッジは今は**引数なし**でtickを起動している
(`sensor_bridge_node.py` の `_fire_tick()` にTODOコメントあり)。

バックエンド抽象化後はプロンプト組み立てが `runner/build_prompt.py` に移ったので、
配線は tick → build_prompt の2段になる:

tick側(引数パース):

```bash
EVENT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=true; shift ;;
    --event) EVENT="${2:-}"; shift 2 ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done
```

そして `PROMPT=$(python3 "$REPO_DIR/runner/build_prompt.py" ...)` に
`${EVENT:+--event "$EVENT"}` を渡す。build_prompt.py側は `--event <desc>` を受けたら
欲求セクションの直後に注入する:

```
## きっかけ
きっかけ: <desc>(いま起きたこと。これに反応してよい)
```

tick側が対応したら、ブリッジ側は `_fire_tick()` の
`subprocess.Popen([str(TICK_SCRIPT)])` を
`subprocess.Popen([str(TICK_SCRIPT), "--event", desc])` に変えるだけ。

## 2. 既存デプロイのdesire_config.jsonにsensor_effectsが無い

エンジンはデータディレクトリのconfig(`~/petit_claude/orange_petit/desire_config.json`)を
読む(無いときだけリポジトリ既定をコピー)。既にPhase 0で運用中の個体は古いconfigの
ままなので、センサー連動を有効にするには以下のどちらかが必要:

- データディレクトリのconfigに、リポジトリの `config/desire_config.json` の
  `sensor_effects` ブロックを手でマージする(SOULと同じく個体の調整値を残せる)
- または調整していなければ削除して再コピーさせる

sensor_effectsが無ければ従来と完全に同じ動作(後方互換)。

## 3. 欲求連動そのものは配線不要(確認済み)

`runner/build_prompt.py` は欲求を `DesireEngine(data_dir).show()` で取るため、
sensor_effects入りconfigなら**両バックエンドともセンサー影響が自動で効く**
(show()が読み込み時にsensors.jsonをlazyに消費する)。追加配線は不要。

## 4. ros_mcp との将来の整理(任意)

`ros_mcp/tools_impl.py` の `get_state()` はバッテリーを `ros2 topic echo`(timeout付き)で
取っている。ブリッジ稼働後は `sensors.json` を読むほうが速くて安定するので、
落ち着いたら差し替えを検討(このブランチでは触っていない)。

## 5. イベント→tickの動作仕様(実装済み・参考)

- イベント: 30分以上の不在からの人の出現 / ホットワード / バッテリー20%割れ(下回った瞬間のみ)
- `~/petit_claude/orange_petit/events.log` に1行追記(タブ区切り: 時刻/種別/説明/tick=結果)
- tick起動は `autonomous_on` フラグがあるときだけ。クールダウン10分
  (メモリ+`.event_tick_last` ファイル。再起動しても維持)
- スナップショット(sensors.json、30秒毎+イベント時)はフラグと無関係に常時書く
- アクティブ時間帯・flockはtickスクリプト自身が見るので、ブリッジ側では見ない
