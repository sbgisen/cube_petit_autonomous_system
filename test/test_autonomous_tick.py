"""autonomous_tick.sh の引数パースのテスト(--dry-run経由で実スクリプトを叩く)。

--dry-run はフラグ・時間帯・ロックをスキップしてプロンプトを表示するだけなので、
モデルもROSも無しで引数の配線(--event → build_prompt → プロンプト)を検証できる。
"""
import os
import subprocess
from pathlib import Path

import pytest

REPO_DIR = Path(__file__).resolve().parents[1]
TICK = REPO_DIR / "autonomous_tick.sh"


def _run_tick(tmp_path, *args):
    data_dir = tmp_path / "orange_petit"
    data_dir.mkdir(exist_ok=True)
    (data_dir / "SOUL.md").write_text("テスト魂", encoding="utf-8")
    env = dict(os.environ, PETIT_DATA_DIR=str(tmp_path))
    return subprocess.run([str(TICK), *args], capture_output=True, text=True, env=env)


@pytest.mark.skipif(not TICK.exists(), reason="tickスクリプトが無い")
def test_dry_run_with_event_shows_kikkake(tmp_path):
    out = _run_tick(tmp_path, "--dry-run", "--event", "テストのきっかけ")
    assert out.returncode == 0, out.stderr
    assert "=== DRY RUN(モデルは呼ばない) ===" in out.stdout
    assert "きっかけ: テストのきっかけ(いま起きたこと。これに反応してよい)" in out.stdout


@pytest.mark.skipif(not TICK.exists(), reason="tickスクリプトが無い")
def test_dry_run_without_event_has_no_kikkake(tmp_path):
    out = _run_tick(tmp_path, "--dry-run")
    assert out.returncode == 0, out.stderr
    assert "きっかけ" not in out.stdout


@pytest.mark.skipif(not TICK.exists(), reason="tickスクリプトが無い")
def test_unknown_option_exits_1(tmp_path):
    out = _run_tick(tmp_path, "--nonsense")
    assert out.returncode == 1
    assert "Unknown option" in out.stderr
