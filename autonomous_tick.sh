#!/bin/bash
# オレンジプチ自律行動tick(cronから20分毎に起動される想定)
#
# 使い方:
#   ./autonomous_tick.sh                  通常実行(cron用)
#   ./autonomous_tick.sh --dry-run        claudeを呼ばずプロンプトを表示(フラグ・時間帯チェックもスキップ)
#   ./autonomous_tick.sh --event "<desc>" きっかけ(センサーイベント等)をプロンプトに注入して実行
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
EVENT=""
while [ $# -gt 0 ]; do
  case "$1" in
    --dry-run) DRY_RUN=true; shift ;;
    --event) EVENT="${2:-}"; shift 2 ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

# --- データディレクトリ初期化 ---
mkdir -p "$DATA_DIR/diary" "$DATA_DIR/logs"
LOG_FILE="$DATA_DIR/logs/$(date +%Y-%m-%d).log"
log() { echo "[$(date '+%H:%M:%S')] $*" >> "$LOG_FILE"; }

# settings.json(アクティブ時間帯・頭脳バックエンド)がなければデフォルトを作る
SETTINGS="$DATA_DIR/settings.json"
[ -f "$SETTINGS" ] || echo '{"active_hours": {"start": "09:00", "end": "21:00"}, "backend": "claude"}' > "$SETTINGS"

# --- 頭脳バックエンド選択(claude: デフォルト / openai_compat: ローカルLLM) ---
BACKEND=$(jq -r '.backend // "claude"' "$SETTINGS" 2>/dev/null || echo "claude")
if [ "$BACKEND" != "claude" ] && [ "$BACKEND" != "openai_compat" ]; then
  log "警告: 不明なbackend「$BACKEND」。claudeにフォールバック"
  BACKEND="claude"
fi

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

# --- プロンプト組み立て(バックエンド共通: runner/build_prompt.py) ---
# SOUL.md + 欲求 + (きっかけ) + 日記ダイジェスト + ハードルール。どの頭脳でも同じ人格。
PROMPT=$(python3 "$REPO_DIR/runner/build_prompt.py" ${EVENT:+--event "$EVENT"} 2>>"$LOG_FILE")
if [ -z "$PROMPT" ]; then
  log "プロンプト組み立てに失敗(build_prompt.py)"
  exit 1
fi

# --- dry-run: バックエンドとプロンプトを表示して終了 ---
if [ "$DRY_RUN" = true ]; then
  echo "=== DRY RUN(モデルは呼ばない) ==="
  echo "backend: $BACKEND"
  echo "$PROMPT"
  exit 0
fi

cd "$REPO_DIR" || exit 1
log "=== tick開始(backend: $BACKEND) ==="
log "desires: $(python3 "$REPO_DIR/desire/desire_engine.py" show 2>/dev/null || echo '(取得失敗)')"

if [ "$BACKEND" = "openai_compat" ]; then
  # --- OpenAI互換エンドポイント(Ollama等のローカルLLM)実行 ---
  # ツール実装はMCPサーバーと同じ ros_mcp/tools_impl.py。標準ライブラリのみ
  RESULT=$(printf '%s' "$PROMPT" | python3 "$REPO_DIR/runner/openai_runner.py" 2>>"$LOG_FILE")
  if echo "$RESULT" | jq -e . >/dev/null 2>&1; then
    if echo "$RESULT" | jq -e '.error' >/dev/null 2>&1; then
      log "openai_compat実行エラー: $(echo "$RESULT" | jq -r '.error')"
    else
      log "result: $(echo "$RESULT" | jq -r '.result // "(no result)"')"
      log "cost: tool_calls=$(echo "$RESULT" | jq -r '.num_tool_calls // "?"') tools=$(echo "$RESULT" | jq -r '(.tools_used // []) | join(",")')"
    fi
  else
    log "openai_compat実行エラー: $RESULT"
  fi
else
  # --- claude -p 実行(デフォルト・推奨) ---
  # メモ(claude 2.1.204で確認):
  #  - --max-turns は存在しないため使わない(暴走防止はハードルール+閉じたツールで担保)
  #  - --permission-mode dontAsk: 許可外ツールは確認なしで拒否(PermissionRequestフックが
  #    -pモードでSlack承認待ちにならないようにする)
  #  - --setting-sources project: ユーザー設定(フック等)を読み込まない
  #  - --strict-mcp-config: このリポジトリの .mcp.json 以外のMCPを読まない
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
fi
log "=== tick終了 ==="
