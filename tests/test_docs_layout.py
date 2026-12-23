"""Per-issue evidence stays on the pull request, not in the docs tree."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_ISSUE_EVIDENCE = re.compile(r"^docs/issue-\d+/")


def _tracked_issue_evidence(root: Path) -> list[str]:
    tracked = subprocess.run(
        ["git", "-C", str(root), "ls-files", "-z", "docs"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.split("\0")
    return [path for path in tracked if _ISSUE_EVIDENCE.match(path)]


def test_docs_track_no_per_issue_evidence_folders() -> None:
    assert _tracked_issue_evidence(ROOT) == [], (
        "Post issue screenshots and receipts in the PR description or a PR comment; "
        "do not commit docs/issue-<n>/ folders (docs/contributing.md § Review evidence)."
    )


def test_tracked_issue_folder_is_reported(tmp_path: Path) -> None:
    subprocess.run(["git", "init", "-q", str(tmp_path)], check=True)
    (tmp_path / "docs" / "issue-42").mkdir(parents=True)
    (tmp_path / "docs" / "issue-42" / "README.md").write_text("evidence\n")
    (tmp_path / "docs" / "issue-tracking.md").write_text("guide\n")
    subprocess.run(["git", "-C", str(tmp_path), "add", "docs"], check=True)

    assert _tracked_issue_evidence(tmp_path) == ["docs/issue-42/README.md"]


def test_beta_plan_names_every_journey_and_agents_links_it() -> None:
    plan = (ROOT / "docs" / "beta-plan.md").read_text()
    missing = [f"J{n}" for n in range(1, 10) if f"| J{n} |" not in plan]
    assert missing == []
    assert "docs/beta-plan.md" in (ROOT / "AGENTS.md").read_text()


def test_third_party_notices_covers_audited_components() -> None:
    notices_path = ROOT / "THIRD_PARTY_NOTICES"
    assert notices_path.is_file()
    text = notices_path.read_text(encoding="utf-8")
    required_fragments = (
        "Whisper",
        "MIT",
        "Silero VAD",
        "wav2vec2-base-960h",
        "onnx-community/wav2vec2-base-960h-ONNX",
        "Apache-2.0",
        "SpeechBrain ECAPA",
        "ONNX export",
        "RNNoise",
        "BSD-3-Clause",
        "FFmpeg 9.0.2",
        "LAME 4.0",
        "Opus 1.6.1",
        "LGPL",
        "IBM Plex",
        "Inter Bold",
        "OFL-1.1",
        "PyAV",
        "GPL",
        "prosody",
        "GPLv3",
    )
    missing = [fragment for fragment in required_fragments if fragment not in text]
    assert missing == [], f"THIRD_PARTY_NOTICES missing: {missing}"
