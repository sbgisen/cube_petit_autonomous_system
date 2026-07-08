"""diary_web/server.py の純ロジックテスト(サーバー起動なし、stdlib+pytestのみ)。"""
from pathlib import Path

from server import (load_desires, load_diary, merge_days_en, parse_diary_text,
                    render_page)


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


# --- 英語版(?lang=en) ---

SAMPLE_EN = "- 09:12 Good morning. Lovely weather today.\n"


def test_render_page_en_dates_title_and_toggle():
    days = [("2026-07-09", parse_diary_text(SAMPLE_EN))]
    page = render_page(days, {"好奇心": 50.4}, lang="en")
    assert "Orange Petit's Diary" in page
    assert "July 9, 2026 (Thu)" in page
    assert "Lovely weather today." in page
    assert "How I feel now" in page
    assert '<html lang="en">' in page
    # 両言語へのトグルリンクがあり、ENがアクティブ
    assert 'href="/?lang=en" class="active">Diary' in page
    assert 'href="/">にっき' in page


def test_render_page_ja_has_toggle_too():
    page = render_page([], None)
    assert 'href="/?lang=en"' in page
    assert 'href="/" class="active">にっき' in page
    assert '<html lang="ja">' in page


def test_render_page_en_empty_state():
    page = render_page([], None, lang="en")
    assert "No diary entries yet" in page


def test_merge_days_en_prefers_en_and_falls_back_to_ja():
    en_days = [("2026-07-09", [("09:12", "Good morning.")])]
    ja_days = [("2026-07-09", [("09:12", "おはよう。")]),
               ("2026-07-08", [("10:00", "きのうのこと。")])]
    merged, fallback = merge_days_en(en_days, ja_days)
    assert [d for d, _ in merged] == ["2026-07-09", "2026-07-08"]
    assert merged[0][1] == [("09:12", "Good morning.")]  # ENがある日はEN
    assert merged[1][1] == [("10:00", "きのうのこと。")]  # ない日はJAで代替
    assert fallback == {"2026-07-08"}


def test_render_page_en_fallback_note_only_on_fallback_days():
    en_days = [("2026-07-09", [("09:12", "Good morning.")])]
    ja_days = [("2026-07-08", [("10:00", "きのうのこと。")])]
    merged, fallback = merge_days_en(en_days, ja_days)
    page = render_page(merged, None, lang="en", fallback_dates=fallback)
    assert "きのうのこと。" in page
    assert page.count("Japanese only for this day") == 1
    # 注記はfallback日(7/8)のセクションに出て、EN日(7/9)には出ない
    assert page.index("July 9, 2026") < page.index("Japanese only for this day")
    assert page.index("July 8, 2026") < page.index("Japanese only for this day")
