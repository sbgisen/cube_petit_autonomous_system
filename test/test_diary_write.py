"""ros_mcp/diary.py(write_diaryの追記ロジック)のテスト。"""
from datetime import datetime

from diary import append_diary_entry

NOW = datetime(2026, 7, 9, 2, 48)


def test_append_diary_entry_ja(tmp_path):
    line = append_diary_entry(tmp_path, "ロボット動いてなかった。", NOW)
    assert line == "- 02:48 ロボット動いてなかった。\n"
    path = tmp_path / "diary" / "2026-07-09.md"
    assert path.read_text(encoding="utf-8") == line


def test_append_diary_entry_en_goes_to_diary_en(tmp_path):
    append_diary_entry(tmp_path, "The robot wasn't running.", NOW, subdir="diary_en")
    path = tmp_path / "diary_en" / "2026-07-09.md"
    assert path.read_text(encoding="utf-8") == "- 02:48 The robot wasn't running.\n"
    assert not (tmp_path / "diary" / "2026-07-09.md").exists()


def test_append_diary_entry_appends_and_flattens_newlines(tmp_path):
    append_diary_entry(tmp_path, "いちぎょうめ", NOW)
    append_diary_entry(tmp_path, "にぎょう\nめ", datetime(2026, 7, 9, 3, 0))
    text = (tmp_path / "diary" / "2026-07-09.md").read_text(encoding="utf-8")
    assert text == "- 02:48 いちぎょうめ\n- 03:00 にぎょう め\n"


def test_append_diary_entry_empty_text_writes_nothing(tmp_path):
    assert append_diary_entry(tmp_path, "   \n ", NOW, subdir="diary_en") == ""
    assert not (tmp_path / "diary_en").exists()
