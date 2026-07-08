"""日記追記の純ロジック(MCP非依存。テストしやすいよう分離)。"""
from __future__ import annotations

from datetime import datetime
from pathlib import Path


def append_diary_entry(data_dir: Path, text: str, now: datetime,
                       subdir: str = "diary") -> str:
    """data_dir/subdir/YYYY-MM-DD.md に「- HH:MM 本文」を1行追記する。

    text は改行をスペースに潰して1行にする。空なら何もせず空文字列を返す。
    書いた行(改行込み)を返す。
    """
    text = text.strip().replace("\n", " ")
    if not text:
        return ""
    diary_dir = data_dir / subdir
    diary_dir.mkdir(parents=True, exist_ok=True)
    path = diary_dir / f"{now:%Y-%m-%d}.md"
    line = f"- {now:%H:%M} {text}\n"
    with path.open("a", encoding="utf-8") as f:
        f.write(line)
    return line
