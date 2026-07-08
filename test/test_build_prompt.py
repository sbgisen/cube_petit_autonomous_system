"""runner/build_prompt.py(バックエンド共通プロンプト)のテスト。"""
from datetime import datetime
from pathlib import Path

import build_prompt
from build_prompt import HARD_RULES, build_prompt as build

REPO_DIR = Path(__file__).resolve().parents[1]
NOW = datetime(2026, 7, 9, 14, 0)


def _make_data_dir(tmp_path, soul="わたしはオレンジプチ。"):
    (tmp_path / "SOUL.md").write_text(soul, encoding="utf-8")
    return tmp_path


def test_prompt_contains_soul_desires_diary_rules(tmp_path):
    data_dir = _make_data_dir(tmp_path)
    diary = tmp_path / "diary"
    diary.mkdir()
    (diary / "2026-07-09.md").write_text("- 13:40 おさんぽした\n", encoding="utf-8")
    prompt = build(data_dir, NOW)
    assert prompt.startswith("自律行動の時間(オレンジプチとして行動する)")
    assert "わたしはオレンジプチ。" in prompt
    assert "## いまの欲求(0-100。高いほど強い気持ち)" in prompt
    assert "### 2026-07-09\n- 13:40 おさんぽした" in prompt
    assert prompt.endswith(HARD_RULES)


def test_prompt_without_diary_uses_placeholder(tmp_path):
    prompt = build(_make_data_dir(tmp_path), NOW)
    assert "(まだ日記がない。今日から書き始める)" in prompt


def test_diary_digest_tails_last_12_lines_of_yesterday_and_today(tmp_path):
    data_dir = _make_data_dir(tmp_path)
    diary = tmp_path / "diary"
    diary.mkdir()
    lines = "".join(f"- 10:{i:02d} entry{i}\n" for i in range(20))
    (diary / "2026-07-08.md").write_text(lines, encoding="utf-8")
    (diary / "2026-07-09.md").write_text("- 09:00 きょうのぶん\n", encoding="utf-8")
    prompt = build(data_dir, NOW)
    assert "### 2026-07-08" in prompt
    assert "entry7" not in prompt   # 末尾12行(entry8〜19)より前は入らない
    assert "entry8" in prompt and "entry19" in prompt
    assert "### 2026-07-09\n- 09:00 きょうのぶん" in prompt


def test_missing_soul_copies_example(tmp_path):
    prompt = build(tmp_path, NOW)
    assert (tmp_path / "SOUL.md").exists()
    example = (REPO_DIR / "SOUL.md.example").read_text(encoding="utf-8").strip()
    assert example.splitlines()[0] in prompt


def test_hard_rules_are_backend_neutral():
    """ハードルールにclaude固有の語(mcp__等)が入っていないこと(人格の同一性)。"""
    assert "mcp__" not in HARD_RULES
    assert "claude" not in HARD_RULES.lower()
    # 主要ルールが残っていること
    for kw in ("get_state", "write_diary", "合計2つまで", "60文字以内"):
        assert kw in HARD_RULES


def test_event_injects_kikkake_between_desires_and_diary(tmp_path):
    prompt = build(_make_data_dir(tmp_path), NOW, event="ありさんが来た")
    assert "## きっかけ\nきっかけ: ありさんが来た(いま起きたこと。これに反応してよい)" in prompt
    # 位置: 欲求セクションの直後・日記セクションの前
    assert (prompt.index("## いまの欲求")
            < prompt.index("## きっかけ")
            < prompt.index("## 最近の日記"))


def test_no_event_keeps_prompt_identical(tmp_path):
    data_dir = _make_data_dir(tmp_path)
    assert build(data_dir, NOW, event=None) == build(data_dir, NOW)
    assert "きっかけ" not in build(data_dir, NOW)


def test_cli_event_flag(tmp_path):
    """CLI経由(tickが使う形)でも --event が注入されること。"""
    import os
    import subprocess
    import sys as _sys
    data_dir = tmp_path / "orange_petit"
    data_dir.mkdir()
    (data_dir / "SOUL.md").write_text("テスト魂", encoding="utf-8")
    env = dict(os.environ, PETIT_DATA_DIR=str(tmp_path))
    out = subprocess.run(
        [_sys.executable, str(REPO_DIR / "runner" / "build_prompt.py"),
         "--event", "ホットワード検知"],
        capture_output=True, text=True, env=env)
    assert out.returncode == 0
    assert "きっかけ: ホットワード検知" in out.stdout


def test_desire_failure_is_soft(tmp_path, monkeypatch, capsys):
    def boom(_data_dir):
        raise RuntimeError("desire engine down")

    monkeypatch.setattr(build_prompt, "DesireEngine", boom)
    prompt = build(_make_data_dir(tmp_path), NOW)
    assert "(欲求の取得に失敗)" in prompt
    assert "desire engine down" in capsys.readouterr().err
