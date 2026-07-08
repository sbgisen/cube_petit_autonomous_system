#!/usr/bin/env python3
"""オレンジプチのにっき — 日記閲覧Webページ(標準ライブラリのみ)。

自律tickの write_diary が書く ~/petit_claude/orange_petit/diary/YYYY-MM-DD.md を、
「オレンジプチの日記帳」らしい見た目でLANに公開する。

起動: python3 diary_web/server.py            (0.0.0.0:8807)
      python3 diary_web/server.py --port 8888

- 依存なし(http.server / html / json / pathlib)。venvも不要
- 日付の新しい順・1日の中でも新しい順に表示
- desires.json があれば、いまの気持ち(欲求)をメーターで表示
- 45秒ごとにJSで再取得して自動更新(選択中の言語を保つ)
- ?lang=en で英語版(diary_en/)。英語版がない日は日本語日記で代替表示
"""
from __future__ import annotations

import argparse
import html
import json
import os
import re
import urllib.parse
from datetime import date, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WEEKDAYS_JA = ["月", "火", "水", "木", "金", "土", "日"]
WEEKDAYS_EN = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
MONTHS_EN = ["January", "February", "March", "April", "May", "June", "July",
             "August", "September", "October", "November", "December"]
LINE_RE = re.compile(r"^- (\d{1,2}:\d{2}) (.*)$")
DATE_RE = re.compile(r"^(\d{4})-(\d{2})-(\d{2})$")


def default_data_dir() -> Path:
    base = Path(os.environ.get("PETIT_DATA_DIR", Path.home() / "petit_claude"))
    return base / "orange_petit"


# --- 読み込み(純関数) ---

def parse_diary_text(text: str) -> list[tuple[str | None, str]]:
    """日記ファイル1つぶんのテキストを (時刻 or None, 本文) のリストにする。

    write_diary の書式「- HH:MM 本文」に合う行は時刻つき、
    合わない行(手書き・壊れた行)は時刻なしの本文としてそのまま扱う。
    """
    entries: list[tuple[str | None, str]] = []
    for line in text.splitlines():
        if not line.strip():
            continue
        m = LINE_RE.match(line)
        if m:
            entries.append((m.group(1), m.group(2).strip()))
        else:
            entries.append((None, line.strip()))
    return entries


def load_diary(diary_dir: Path) -> list[tuple[str, list[tuple[str | None, str]]]]:
    """diary/ 内の YYYY-MM-DD.md を読み、(日付文字列, entries) を新しい日付順で返す。

    ディレクトリがない・.md以外・日付でないファイル名は静かにスキップする。
    """
    days: list[tuple[str, list[tuple[str | None, str]]]] = []
    if not diary_dir.is_dir():
        return days
    for path in diary_dir.iterdir():
        if path.suffix != ".md" or not path.is_file():
            continue
        if not DATE_RE.match(path.stem):
            continue
        try:
            entries = parse_diary_text(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError):
            continue
        if entries:
            days.append((path.stem, entries))
    days.sort(key=lambda d: d[0], reverse=True)
    return days


def merge_days_en(en_days: list[tuple[str, list[tuple[str | None, str]]]],
                  ja_days: list[tuple[str, list[tuple[str | None, str]]]],
                  ) -> tuple[list[tuple[str, list[tuple[str | None, str]]]], set[str]]:
    """英語版ビュー用に日記をマージする。

    英語版がある日付は英語版を使い、ない日付は日本語版で補完する。
    (マージ済みの日リスト(新しい順), 日本語で代替した日付の集合) を返す。
    """
    en_dates = {d for d, _ in en_days}
    fallback_dates = {d for d, _ in ja_days if d not in en_dates}
    merged = list(en_days) + [(d, e) for d, e in ja_days if d in fallback_dates]
    merged.sort(key=lambda day: day[0], reverse=True)
    return merged, fallback_dates


def load_desires(data_dir: Path) -> dict[str, float] | None:
    """desires.json の現在値を読む。なければ・壊れていれば None。"""
    try:
        state = json.loads((data_dir / "desires.json").read_text(encoding="utf-8"))
        return {str(k): float(v) for k, v in state["values"].items()}
    except (OSError, ValueError, KeyError, TypeError):
        return None


# --- 描画(純関数) ---

def format_date(date_str: str, lang: str = "ja") -> str:
    m = DATE_RE.match(date_str)
    if not m:
        return html.escape(date_str)
    try:
        d = date(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    except ValueError:
        return html.escape(date_str)
    if lang == "en":
        return f"{MONTHS_EN[d.month - 1]} {d.day}, {d.year} ({WEEKDAYS_EN[d.weekday()]})"
    return f"{d.year}年{d.month}月{d.day}日({WEEKDAYS_JA[d.weekday()]})"


def render_desires(desires: dict[str, float] | None, lang: str = "ja") -> str:
    if not desires:
        return ""
    bars = []
    for name, value in desires.items():
        pct = max(0, min(100, round(value)))
        bars.append(
            '<div class="desire">'
            f'<span class="desire-name">{html.escape(name)}</span>'
            '<span class="desire-track">'
            f'<span class="desire-fill" style="width:{pct}%"></span>'
            '</span>'
            f'<span class="desire-value">{pct}</span>'
            '</div>')
    heading = "How I feel now" if lang == "en" else "いまの気持ち"
    return (f'<section class="desires" aria-label="{heading}">'
            f'<h2>{heading}</h2>' + "".join(bars) + '</section>')


def render_entries(days: list[tuple[str, list[tuple[str | None, str]]]],
                   lang: str = "ja",
                   fallback_dates: set[str] | frozenset[str] = frozenset()) -> str:
    if not days:
        if lang == "en":
            return ('<p class="empty">No diary entries yet.<br>'
                    'Orange Petit will start writing when it wakes up</p>')
        return ('<p class="empty">まだ日記がありません。<br>'
                'オレンジプチが起きたら書きはじめます</p>')
    parts = []
    for date_str, entries in days:
        cards = []
        for time_str, text in reversed(entries):  # 新しい書き込みを上に
            time_html = (f'<span class="entry-time">{html.escape(time_str)}</span>'
                         if time_str else "")
            cards.append(f'<article class="entry">{time_html}'
                         f'<p class="entry-text">{html.escape(text)}</p></article>')
        note = ('<p class="fallback-note">Japanese only for this day '
                '(no English version yet)</p>'
                if lang == "en" and date_str in fallback_dates else "")
        parts.append(f'<section class="day"><h2 class="day-date">'
                     f'{format_date(date_str, lang)}</h2>{note}{"".join(cards)}</section>')
    return "".join(parts)


PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="{lang}">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{title}</title>
<link rel="preconnect" href="https://fonts.googleapis.com">
<link href="https://fonts.googleapis.com/css2?family=Zen+Maru+Gothic:wght@400;700&display=swap" rel="stylesheet">
<style>
:root {{
  --orange: #f28c28;
  --orange-deep: #d9731a;
  --cream: #fff6e9;
  --paper: #fffdf7;
  --ink: #5b4636;
  --line: #f3ddc0;
}}
* {{ margin: 0; padding: 0; box-sizing: border-box; }}
body {{
  font-family: "Zen Maru Gothic", "Hiragino Maru Gothic ProN", "BIZ UDGothic",
               "Noto Sans CJK JP", "Yu Gothic", sans-serif;
  background: var(--cream);
  color: var(--ink);
  line-height: 1.9;
  padding: 1rem 1rem 4rem;
}}
.wrap {{ max-width: 40rem; margin: 0 auto; }}
header.top {{
  display: flex; align-items: center; gap: 0.7rem;
  padding: 0.8rem 0 1rem;
}}
.cube {{
  width: 1.6rem; height: 1.6rem; flex: none;
  background: var(--orange);
  border-radius: 0.35rem;
  box-shadow: 0.22rem 0.22rem 0 var(--orange-deep);
  transform: rotate(-6deg);
}}
h1 {{ font-size: 1.5rem; font-weight: 700; color: var(--orange-deep); }}
.desires {{
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 1rem;
  padding: 0.9rem 1.1rem;
  margin-bottom: 1.4rem;
}}
.desires h2 {{ font-size: 0.95rem; color: var(--orange-deep); margin-bottom: 0.4rem; }}
.desire {{ display: flex; align-items: center; gap: 0.6rem; font-size: 0.9rem; }}
.desire-name {{ flex: none; width: 7.5em; }}
.desire-track {{
  flex: 1; height: 0.55rem; border-radius: 999px;
  background: var(--line); overflow: hidden;
}}
.desire-fill {{
  display: block; height: 100%; border-radius: 999px;
  background: linear-gradient(90deg, #ffb75d, var(--orange));
}}
.desire-value {{ flex: none; width: 2.2em; text-align: right; font-size: 0.85rem;
                 color: var(--orange-deep); }}
.day {{ margin-bottom: 1.8rem; }}
.day-date {{
  font-size: 1.05rem; color: var(--orange-deep);
  padding: 0 0.2rem 0.35rem; margin-bottom: 0.7rem;
  border-bottom: 2px dashed var(--line);
}}
.entry {{
  background: var(--paper);
  border: 1px solid var(--line);
  border-radius: 1rem;
  padding: 0.8rem 1.1rem;
  margin-bottom: 0.7rem;
  box-shadow: 0 2px 6px rgba(217, 115, 26, 0.07);
}}
.entry-time {{
  display: inline-block;
  font-size: 0.8rem; font-weight: 700; color: #fff;
  background: var(--orange);
  border-radius: 999px;
  padding: 0 0.7em;
  margin-bottom: 0.25rem;
}}
.entry-text {{ font-size: 1.05rem; overflow-wrap: anywhere; }}
.lang-toggle {{
  margin-left: auto; display: flex; flex: none;
  border: 1px solid var(--line); border-radius: 999px;
  background: var(--paper); overflow: hidden;
  font-size: 0.85rem;
}}
.lang-toggle a {{
  padding: 0.15rem 0.9em; text-decoration: none; color: var(--orange-deep);
}}
.lang-toggle a.active {{ background: var(--orange); color: #fff; font-weight: 700; }}
.fallback-note {{
  font-size: 0.75rem; color: #c2a685; margin: -0.3rem 0.2rem 0.5rem;
}}
.empty {{
  text-align: center;
  background: var(--paper);
  border: 1px dashed var(--line);
  border-radius: 1rem;
  padding: 2.5rem 1rem;
  color: #a08464;
}}
footer {{ text-align: center; font-size: 0.75rem; color: #c2a685; margin-top: 2rem; }}
</style>
</head>
<body>
<div class="wrap">
  <header class="top"><span class="cube" aria-hidden="true"></span>
    <h1>{title}</h1>
    <nav class="lang-toggle" aria-label="Language">
      <a href="/"{ja_active}>にっき</a><a href="/?lang=en"{en_active}>Diary</a>
    </nav></header>
  <main id="content">
{desires}
{entries}
  </main>
  <footer>updated {updated}</footer>
</div>
<script>
setInterval(function () {{
  fetch(location.pathname + location.search).then(function (r) {{ return r.text(); }}).then(function (t) {{
    var doc = new DOMParser().parseFromString(t, "text/html");
    var next = doc.getElementById("content");
    var cur = document.getElementById("content");
    if (next && cur && next.innerHTML !== cur.innerHTML) cur.innerHTML = next.innerHTML;
    var nf = doc.querySelector("footer"), cf = document.querySelector("footer");
    if (nf && cf) cf.textContent = nf.textContent;
  }}).catch(function () {{}});
}}, 45000);
</script>
</body>
</html>
"""


def render_page(days: list[tuple[str, list[tuple[str | None, str]]]],
                desires: dict[str, float] | None,
                now: datetime | None = None,
                lang: str = "ja",
                fallback_dates: set[str] | frozenset[str] = frozenset()) -> str:
    now = now or datetime.now()
    en = lang == "en"
    return PAGE_TEMPLATE.format(
        lang="en" if en else "ja",
        title="Orange Petit's Diary" if en else "オレンジプチのにっき",
        ja_active="" if en else ' class="active"',
        en_active=' class="active"' if en else "",
        desires=render_desires(desires, lang),
        entries=render_entries(days, lang, fallback_dates),
        updated=now.strftime("%H:%M"))


# --- HTTPサーバー ---

def make_handler(data_dir: Path):
    class DiaryHandler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802 (http.serverの規約)
            parsed = urllib.parse.urlsplit(self.path)
            if parsed.path not in ("/", "/index.html"):
                self.send_response(404)
                self.end_headers()
                return
            query = urllib.parse.parse_qs(parsed.query)
            lang = "en" if query.get("lang", [""])[0] == "en" else "ja"
            ja_days = load_diary(data_dir / "diary")
            if lang == "en":
                days, fallback = merge_days_en(load_diary(data_dir / "diary_en"),
                                               ja_days)
            else:
                days, fallback = ja_days, frozenset()
            body = render_page(days, load_desires(data_dir), lang=lang,
                               fallback_dates=fallback).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, fmt, *args):  # アクセスログは静かに
            pass

    return DiaryHandler


def main() -> int:
    parser = argparse.ArgumentParser(description="オレンジプチの日記閲覧サーバー")
    parser.add_argument("--port", type=int, default=8807)
    parser.add_argument("--host", default="0.0.0.0")
    parser.add_argument("--data-dir", type=Path, default=None,
                        help="データディレクトリ(デフォルト: ~/petit_claude/orange_petit)")
    args = parser.parse_args()
    data_dir = args.data_dir or default_data_dir()
    server = ThreadingHTTPServer((args.host, args.port), make_handler(data_dir))
    print(f"オレンジプチのにっき: http://{args.host}:{args.port}/ (data: {data_dir})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
