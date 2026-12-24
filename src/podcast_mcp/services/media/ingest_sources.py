"""The source rows ``ingest consolidate`` writes for the files it extracted."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path

from podcast_mcp.ingest.consolidate import ConsolidateResult, output_stem
from podcast_mcp.models.storage_carry import with_remote_copy
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.util.workspace_paths import resolve_within


def _unused_id(preferred: str, taken: set[str]) -> str:
    """A kept bucket record is merged by id, so a new recording never takes its id."""
    candidate, n = preferred, 2
    while candidate in taken:
        candidate, n = f"{preferred}_{n}", n + 1
    return candidate


def earlier_outputs(sources: Sequence[SourceRecording], track_id: Callable[[str], str]) -> set[str]:
    """The files an earlier consolidate extracted, which this run may rewrite.

    One with a bucket copy is not among them, nor one that any other source also names.
    """
    made: set[str] = set()
    others: set[str] = set()
    for source in sources:
        path = Path(source.path)
        extracted = (
            source.speaker is not None
            and source.id.startswith(f"{track_id(source.speaker)}_src")
            and source.label == path.name
            and path.parent == Path("raw")
            and not with_remote_copy([source])
        )
        (made if extracted else others).add(source.path)
    return made - others


def consolidated_sources(
    result: ConsolidateResult,
    ws_path: Path,
    durations: Mapping[Path, float],
    track_id: Callable[[str], str],
    kept: Sequence[SourceRecording],
) -> list[SourceRecording]:
    """One row per extracted file, under an id that no ``kept`` row holds.

    The id carries the number of a numbered file name, so a run after an undo does not give a
    new file the id an earlier step holds for another one.
    """
    taken = {source.id for source in kept}
    made: list[SourceRecording] = []
    for alignment in result.alignments:
        for i, aligned in enumerate(alignment.sources):
            src_path = aligned.source
            try:
                rel = str(resolve_within(ws_path, str(src_path)).relative_to(ws_path))
                rel = rel.replace("\\", "/")
            except ValueError:
                rel = src_path.name
            number = Path(rel).stem.removeprefix(output_stem(alignment.name, i))
            made.append(
                SourceRecording(
                    id=_unused_id(f"{track_id(alignment.name)}_src{i}{number}", taken),
                    path=rel,
                    speaker=alignment.name,
                    label=src_path.name,
                    offset_sec=result.cross_speaker_offsets.get(alignment.name, 0.0),
                    duration_sec=durations[src_path],
                )
            )
    return made
