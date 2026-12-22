"""The speaker split reads a long recording a part at a time, from a temporary file (#6502)."""

from __future__ import annotations

import errno
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from tests.test_speaker_split import SpectralBackend, _mix, _room_workspace

from podcast_mcp.engines import debleed_samples
from podcast_mcp.engines.debleed_samples import Samples
from podcast_mcp.engines.speaker_split import RATE, attribute_speakers
from podcast_mcp.engines.ungated_audio import load_mono_full
from podcast_mcp.engines.vad_silero import SileroVAD
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.jobs.job import short_fail_message
from podcast_mcp.services.media import SpeakerService
from podcast_mcp.util.model_missing import failure_text
from podcast_mcp.util.write_failure import DiskSpaceShortError

LONGEST_READ_SEC = SileroVAD.BATCH_WINDOWS * SileroVAD.WINDOW_SAMPLES / RATE


class _MeteredSamples:
    """Samples that note the longest slice asked of them."""

    def __init__(self, samples: np.ndarray) -> None:
        self._samples = samples
        self.longest = 0

    @property
    def size(self) -> int:
        return self._samples.size

    def __getitem__(self, key: slice) -> np.ndarray:
        start, stop, _ = key.indices(self.size)
        self.longest = max(self.longest, stop - start)
        return self._samples[key]


def test_no_read_is_as_long_as_the_recording() -> None:
    audio, _ = _mix(2, LONGEST_READ_SEC * 1.5, seed=4)
    metered = _MeteredSamples(audio)
    split = attribute_speakers(metered, speaker_count=2, backend=SpectralBackend())
    assert len(split.turns) > 1
    assert 0 < metered.longest <= LONGEST_READ_SEC * RATE < audio.size


@pytest.fixture
def ws(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ProjectWorkspace:
    monkeypatch.setattr(
        "podcast_mcp.services.media.speaker.resolve_speaker_backend",
        lambda name=None: SpectralBackend(),
    )
    audio, _ = _mix(2, 40.0, seed=4)
    with write_grant(WriteGrantKind.DISPATCHER):
        return _room_workspace(tmp_path, audio, [])


def test_the_split_reads_from_disk_and_finds_the_turns_it_finds_in_memory(
    ws: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    sources: list[Samples] = []
    results = []

    def spy(samples: Samples, **kwargs: object):
        sources.append(samples)
        results.append(attribute_speakers(samples, **kwargs))
        return results[-1]

    monkeypatch.setattr("podcast_mcp.services.media.speaker.attribute_speakers", spy)
    SpeakerService(ws).split_speakers("room", speaker_count=2, dry_run=True)
    in_memory = load_mono_full(ws.project.workspace_path() / "raw" / "room.wav", sample_rate=RATE)
    assert not isinstance(sources[0], np.ndarray)
    assert results[0] == attribute_speakers(in_memory, speaker_count=2, backend=SpectralBackend())
    with pytest.raises(ValueError, match="closed"):
        sources[0][0:1]


@pytest.mark.parametrize(
    ("module", "name"), [(debleed_samples, "mono_chunks"), (tempfile, "TemporaryFile")]
)
def test_a_full_disk_stops_the_split_with_a_plain_message(
    ws: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch, module: object, name: str
) -> None:
    before = ws.project.model_dump()

    def full(*_args: object, **_kwargs: object) -> None:
        raise OSError(errno.ENOSPC, "No space left on device")

    monkeypatch.setattr(module, name, full)
    with pytest.raises(DiskSpaceShortError) as raised:
        SpeakerService(ws).split_speakers("room", speaker_count=2, dry_run=False)
    assert short_fail_message(failure_text(raised.value)) == (
        "The disk filled up while the speaker split was reading the recording. "
        "Free some space, then try again."
    )
    assert ws.project.model_dump() == before


def test_a_preview_works_on_a_project_in_a_read_only_folder(
    ws: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    artifacts = ws.project.artifacts_dir()
    real = tempfile.TemporaryFile

    def read_only(*args: Any, dir: Path | None = None, **kwargs: Any):
        if dir == artifacts:
            raise OSError(errno.EROFS, "Read-only file system")
        return real(*args, dir=dir, **kwargs)

    monkeypatch.setattr(tempfile, "TemporaryFile", read_only)
    preview = SpeakerService(ws).split_speakers("room", speaker_count=2, dry_run=True)
    assert len(preview["speakers"]) == 2
