from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from podcast_mcp.engines.waveform_mask import Bins, kept_bins, masked_key, write_masked_pyramid
from podcast_mcp.engines.waveform_media import REASON_NO_MEDIA
from podcast_mcp.engines.waveform_pyramid import pyramid_path, read_meta, ref_slug
from podcast_mcp.services.media.results import (
    ReadyWaveformEntry,
    UnavailableWaveformEntry,
    WaveformEntry,
    WaveformStatusResult,
)
from podcast_mcp.services.media.waveform import (
    WaveformDecodeError,
    live_key,
    media_index,
    parse_ref,
    tile_bytes,
)
from podcast_mcp.util.coded_error import CodedKeyError
from podcast_mcp.util.workspace_admission import operation

SHARED_PEAKS_DIR = "shared"
Spans = Mapping[str, tuple[tuple[float, float], ...]]


def _missing() -> CodedKeyError:
    return CodedKeyError("waveform not found", code="waveform_not_found")


def _entry(entry: WaveformEntry, spans: Spans | None, ref: str) -> WaveformEntry:
    if not isinstance(entry, ReadyWaveformEntry):
        return entry
    if spans is None:
        return UnavailableWaveformEntry(reason=REASON_NO_MEDIA)
    bins = kept_bins(
        spans.get(ref, ()),
        sample_rate=entry.sample_rate,
        total_frames=entry.total_frames,
        spp=entry.base_spp,
    )
    key = masked_key(entry.key, bins, total_frames=entry.total_frames, spp=entry.base_spp)
    return entry.model_copy(update={"key": key})


def shared_waveform_status(
    status: WaveformStatusResult, spans: Spans | None
) -> WaveformStatusResult:
    media = {ref: _entry(entry, spans, ref) for ref, entry in status.media.items()}
    return status.model_copy(update={"media": media})


def shared_tile_bytes(
    project_path: Path,
    ref: str,
    key: str,
    spans: Spans | None,
    *,
    level: int,
    start: int,
    count: int,
) -> bytes:
    with operation(project_path.parent):
        index = media_index(project_path)
        entry = index.refs.get(ref)
        if entry is None or spans is None:
            raise _missing()
        base_key = live_key(entry)
        peaks = index.artifacts_dir / "peaks"
        slug = ref_slug(*parse_ref(ref))
        source = pyramid_path(peaks, slug, base_key)
        try:
            meta = read_meta(source)
        except FileNotFoundError as exc:
            raise _missing() from exc
        except (OSError, ValueError) as exc:
            raise WaveformDecodeError("waveform pyramid could not be read") from exc
        bins: Bins = kept_bins(
            spans.get(ref, ()),
            sample_rate=meta.sample_rate,
            total_frames=meta.total_frames,
            spp=meta.base_spp,
        )
        wanted = masked_key(base_key, bins, total_frames=meta.total_frames, spp=meta.base_spp)
        if key != wanted:
            raise _missing()
        if wanted == base_key:
            return tile_bytes(project_path, ref, key, level, start, count)
        out = pyramid_path(peaks / SHARED_PEAKS_DIR, slug, wanted)
        if not out.is_file():
            write_masked_pyramid(source, meta, bins, out)
        return tile_bytes(project_path, ref, key, level, start, count, folder=SHARED_PEAKS_DIR)
