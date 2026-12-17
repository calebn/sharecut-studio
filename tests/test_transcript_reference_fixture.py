from __future__ import annotations

from itertools import pairwise
from pathlib import Path

import pytest

from podcast_mcp.util.wer import load_ground_truth_words

REFERENCE_DIR = Path(__file__).parent / "fixtures" / "transcript_reference"
WINDOW_TRACKS = {
    "lab_window_a.json": {"caleb"},
    "lab_window_b.json": {"audra", "caleb", "lana"},
}


@pytest.mark.parametrize(("name", "track_ids"), WINDOW_TRACKS.items())
def test_reference_window_has_its_tracks(name: str, track_ids: set[str]) -> None:
    assert set(load_ground_truth_words(REFERENCE_DIR / name)) == track_ids


@pytest.mark.parametrize("name", WINDOW_TRACKS)
def test_reference_words_are_timed_in_order(name: str) -> None:
    for track_id, words in load_ground_truth_words(REFERENCE_DIR / name).items():
        assert words, track_id
        assert all(w.end > w.start for w in words), track_id
        assert all(a.start <= b.start for a, b in pairwise(words)), track_id


def test_caleb_window_b_excludes_other_voices() -> None:
    words = load_ground_truth_words(REFERENCE_DIR / "lab_window_b.json")["caleb"]
    text = " ".join(w.text.lower() for w in words)
    assert "scott" not in text.split()
    assert "remind" not in text
