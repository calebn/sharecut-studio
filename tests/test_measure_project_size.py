from __future__ import annotations

from pathlib import Path

from script_loader import load_script


def test_measure_reports_sizes_for_a_small_project(tmp_path: Path) -> None:
    module = load_script("measure_project_size")

    result = module.measure(tmp_path / "project", words_per_track=60, edit_count=3)

    assert result["tracks"] == 3
    assert result["seeded"]["project_file_bytes"] > 0
    assert result["after_edits"]["snapshot_count"] >= 3
    assert result["history_growth_bytes"] > 0
    assert result["load_seconds_median"] >= 0
