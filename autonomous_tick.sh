#!/bin/bash
# オレンジプチ自律行動tick(cronから20分毎に起動される想定)
#
# 使い方:
#   ./autonomous_tick.sh              通常実行(cron用)
#   ./autonomous_tick.sh --dry-run    claudeを呼ばずプロンプトを表示(フラグ・時間帯チェックもスキップ)
#
# 有効化: touch ~/petit_claude/orange_petit/autonomous_on
# 無効化: rm    ~/petit_claude/orange_petit/autonomous_on
# (フラグがなければ何もせず終了する。デフォルトは無効)
#
# crontab行(READMEを参照。ありさんが手で入れる):
#   */20 * * * * /home/cube-petit/work/worktrees/cube_petit_autonomous_system/autonomous_tick.sh

set -u

# --- cron向け環境設定(cronのPATHは最小限のため) ---
export HOME="${HOME:-/home/cube-petit}"
export PATH="$HOME/.local/bin:/usr/local/bin:/usr/bin:/bin:$PATH"

REPO_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
DATA_DIR="${PETIT_DATA_DIR:-$HOME/petit_claude}/orange_petit"

# --- 引数 ---
DRY_RUN=false
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=true; shift ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

# --- データディレクトリ初期化 ---
mkdir -p "$DATA_DIR/diary" "$DATA_DIR/logs"
LOG_FILE="$DATA_DIR/logs/$(date +%Y-%m-%d).log"
log() { echo "[$(date '+%H:%M:%S')] $*" >> "$LOG_FILE"; }

# settings.json(アクティブ時間帯)がなければデフォルトを作る
SETTINGS="$DATA_DIR/settings.json"
[ -f "$SETTINGS" ] || echo '{"active_hours": {"start": "09:00", "end": "21:00"}}' > "$SETTINGS"

# SOUL.md がなければ例をコピー(ありさんが自由に育てる)
[ -f "$DATA_DIR/SOUL.md" ] || cp "$REPO_DIR/SOUL.md.example" "$DATA_DIR/SOUL.md"

if [ "$DRY_RUN" = false ]; then
  # --- 有効フラグ(なければ静かに終了。デフォルト無効) ---
  [ -f "$DATA_DIR/autonomous_on" ] || exit 0

  # --- アクティブ時間帯チェック ---
  START=$(jq -r '.active_hours.start // "09:00"' "$SETTINGS" 2>/dev/null || echo "09:00")
  END=$(jq -r '.active_hours.end // "21:00"' "$SETTINGS" 2>/dev/null || echo "21:00")
  NOW=$(date +%H:%M)
  IN_HOURS=false
  if [[ "$START" < "$END" || "$START" == "$END" ]]; then
    [[ "$NOW" > "$START" || "$NOW" == "$START" ]] && [[ "$NOW" < "$END" ]] && IN_HOURS=true
  else
    # 日またぎ(例: 21:00〜07:00)
    { [[ "$NOW" > "$START" || "$NOW" == "$START" ]] || [[ "$NOW" < "$END" ]]; } && IN_HOURS=true
  fi
  if [ "$IN_HOURS" = false ]; then
    log "アクティブ時間帯外($START-$END, now=$NOW)なのでスキップ"
    exit 0
  fi

  # --- 多重起動防止ロック ---
  exec 9>"$DATA_DIR/.tick.lock"
  if ! flock -n 9; then
    log "前回のtickが実行中なのでスキップ"
    exit 0
  fi
fi

# --- プロンプト組み立て ---
SOUL=$(cat "$DATA_DIR/SOUL.md")
DESIRES=$(python3 "$REPO_DIR/desire/desire_engine.py" show 2>>"$LOG_FILE" || echo "(欲求の取得に失敗)")

TODAY=$(date +%Y-%m-%d)
YESTERDAY=$(date -d yesterday +%Y-%m-%d)
DIARY=""
for d in "$YESTERDAY" "$TODAY"; do
  if [ -f "$DATA_DIR/diary/$d.md" ]; then
    DIARY+="### $d"$'\n'"$(tail -n 12 "$DATA_DIR/diary/$d.md")"$'\n'
  fi
done
[ -n "$DIARY" ] || DIARY="(まだ日記がない。今日から書き始める)"

PROMPT="自律行動の時間(オレンジプチとして行動する)

$SOUL

## いまの欲求(0-100。高いほど強い気持ち)
$DESIRES

## 最近の日記(自分の記憶)
$DIARY

## ハードルール(必ず守る)
- 使えるのは提供されたツール(mcp__ros__*)だけ。それ以外の手段は使わない
- まず get_state で状況を確認してから行動を選ぶ
- 行動(say / move_to / satisfy_desire)は合計2つまで。少ないのは構わない
- 最後に必ず write_diary で一行だけ日記を書く(何をしたか・なぜか)。書いたら即終了
- 日記は日本語で書き、同じ内容の英語版を text_en に渡す(一人称の自然な英文。直訳しない)
- get_state でロボットが動いていない(robot_running: false)なら、行動せず日記だけ書く
- say は60文字以内の短い日本語
- move_to は list_places に出た場所だけ。移動の完了は待たなくてよい
- 同じツールを繰り返さない。ループしない。迷ったら日記を書いて終わる"

# --- dry-run: プロンプトを表示して終了 ---
if [ "$DRY_RUN" = true ]; then
  echo "=== DRY RUN(claudeは呼ばない) ==="
  echo "$PROMPT"
  exit 0
fi

# --- claude -p 実行 ---
# メモ(claude 2.1.204で確認):
#  - --max-turns は存在しないため使わない(暴走防止はハードルール+閉じたツールで担保)
#  - --permission-mode dontAsk: 許可外ツールは確認なしで拒否(PermissionRequestフックが
#    -pモードでSlack承認待ちにならないようにする)
#  - --setting-sources project: ユーザー設定(フック等)を読み込まない
#  - --strict-mcp-config: このリポジトリの .mcp.json 以外のMCPを読まない
cd "$REPO_DIR" || exit 1
log "=== tick開始 ==="
log "desires: $DESIRES"

RESULT=$(claude -p "$PROMPT" \
  --model haiku \
  --mcp-config "$REPO_DIR/.mcp.json" \
  --strict-mcp-config \
  --allowedTools "mcp__ros" \
  --permission-mode dontAsk \
  --setting-sources project \
  --no-session-persistence \
  --output-format json 2>&1)

if echo "$RESULT" | jq -e . >/dev/null 2>&1; then
  log "result: $(echo "$RESULT" | jq -r '.result // "(no result)"')"
  log "cost: turns=$(echo "$RESULT" | jq -r '.num_turns // "?"') duration_ms=$(echo "$RESULT" | jq -r '.duration_ms // "?"')"
else
  log "claude実行エラー: $RESULT"
fi
log "=== tick終了 ==="
