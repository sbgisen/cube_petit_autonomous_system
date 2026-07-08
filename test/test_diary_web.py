"""diary_web/server.py の純ロジックテスト(サーバー起動なし、stdlib+pytestのみ)。"""
from pathlib import Path

from server import (load_desires, load_diary, parse_diary_text, render_page)


SAMPLE = "- 09:12 おはよう。今日はいい天気だ。\n- 21:03 眠くなってきた。\n"


def test_parse_diary_text_timestamped_lines():
    entries = parse_diary_text(SAMPLE)
    assert entries == [("09:12", "おはよう。今日はいい天気だ。"),
                       ("21:03", "眠くなってきた。")]


def test_parse_diary_text_malformed_line_kept_as_plain_text():
    entries = parse_diary_text("ただのメモ\n\n- 12:00 ふつうの行\n")
    assert entries == [(None, "ただのメモ"), ("12:00", "ふつうの行")]


def test_load_diary_sorts_newest_first_and_skips_junk(tmp_path):
    (tmp_path / "2026-07-08.md").write_text("- 10:00 きのう\n", encoding="utf-8")
    (tmp_path / "2026-07-09.md").write_text("- 09:00 きょう\n", encoding="utf-8")
    (tmp_path / "notes.txt").write_text("無視される\n", encoding="utf-8")
    (tmp_path / "readme.md").write_text("日付じゃない\n", encoding="utf-8")
    days = load_diary(tmp_path)
    assert [d for d, _ in days] == ["2026-07-09", "2026-07-08"]


def test_load_diary_missing_dir(tmp_path):
    assert load_diary(tmp_path / "nai") == []


def test_load_desires_missing_and_broken(tmp_path):
    assert load_desires(tmp_path) is None
    (tmp_path / "desires.json").write_text("{{{", encoding="utf-8")
    assert load_desires(tmp_path) is None


def test_render_page_contains_entries_and_desires():
    days = [("2026-07-09", parse_diary_text(SAMPLE))]
    page = render_page(days, {"好奇心": 50.4, "眠い": 10.0})
    assert "オレンジプチのにっき" in page
    assert "おはよう。今日はいい天気だ。" in page
    assert "2026年7月9日(木)" in page
    # 1日の中では新しい書き込みが先に出る
    assert page.index("眠くなってきた。") < page.index("おはよう。")
    assert "好奇心" in page and "width:50%" in page


def test_render_page_escapes_script():
    days = [("2026-07-09", [("12:00", "<script>alert('x')</script>")])]
    page = render_page(days, None)
    assert "<script>alert" not in page
    assert "&lt;script&gt;" in page


def test_render_page_empty_state():
    page = render_page([], None)
    assert "まだ日記がありません" in page
