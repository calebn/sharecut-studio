from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping, Sequence
from contextlib import suppress
from functools import wraps
from pathlib import Path
from typing import Any, Concatenate, ParamSpec, Protocol, TypeVar

from podcast_mcp.config.defaults import EffectiveConfig
from podcast_mcp.engines.heard_audio import Span, heard_spans, premix_matches_timeline
from podcast_mcp.engines.mastering import MasterTarget
from podcast_mcp.engines.play_audit import mastered_is_fresh, mastered_path, premix_path
from podcast_mcp.models import EpisodeProject
from podcast_mcp.util.atomic_json import load_json_object, write_json_atomic
from podcast_mcp.util.export_marker import with_export_marker
from podcast_mcp.util.fingerprint import file_stamp

RECORD_NAME = "export_held_audio.json"
RECORD_VERSION = 1

Heard = Mapping[str, Iterable[Sequence[float]]]
_P = ParamSpec("_P")
_R = TypeVar("_R", bound="_Written")


def held_audio_path(project: EpisodeProject) -> Path:
    return project.artifacts_dir() / RECORD_NAME


def heard_from_mix(
    project: EpisodeProject, defaults: EffectiveConfig, mix: Path, window: Span | None = None
) -> Heard | None:
    resolved = mix.resolve()
    if resolved == mastered_path(project).resolve():
        if not mastered_is_fresh(project, MasterTarget.from_defaults(defaults)):
            return None
    elif resolved != premix_path(project).resolve():
        return None
    if not premix_matches_timeline(project, defaults):
        return None
    return heard_spans(project, window)


class _Written(Protocol):
    @property
    def file_ids(self) -> tuple[str, ...]: ...


def records_premix_audio(
    export: Callable[Concatenate[EpisodeProject, EffectiveConfig, _P], _R],
) -> Callable[Concatenate[EpisodeProject, EffectiveConfig, _P], _R]:
    @wraps(export)
    def recorded(
        project: EpisodeProject, defaults: EffectiveConfig, *args: _P.args, **kwargs: _P.kwargs
    ) -> _R:
        heard = heard_from_mix(project, defaults, premix_path(project))
        result = export(project, defaults, *args, **kwargs)
        written = [project.export_dir() / file_id for file_id in result.file_ids]
        record_held_audio(project, written, heard)
        return result

    return with_export_marker(recorded)


def _files(project: EpisodeProject) -> dict[str, Any]:
    try:
        record = load_json_object(held_audio_path(project))
    except (ValueError, RecursionError):
        return {}
    if record is None or record.get("version") != RECORD_VERSION:
        return {}
    files = record.get("files")
    return files if isinstance(files, dict) else {}


def record_held_audio(
    project: EpisodeProject, paths: Iterable[Path], heard: Heard | None, plays: str | None = None
) -> None:
    """Record which recorded seconds each file holds, and with ``plays`` what a clip's file plays."""
    files = _files(project)
    for path in paths:
        file_id = path.relative_to(project.export_dir()).as_posix()
        entry: dict[str, Any] = {} if heard is None else {"heard": dict(heard)}
        if plays is not None:
            entry["plays"] = plays
        if not entry:
            files.pop(file_id, None)
        elif path.is_file():
            files[file_id] = {"stamp": list(file_stamp(path).content), **entry}
    target = held_audio_path(project)
    with suppress(OSError):
        target.parent.mkdir(parents=True, exist_ok=True)
        write_json_atomic(target, {"version": RECORD_VERSION, "files": files})


def _spans(value: object) -> bool:
    return isinstance(value, list) and all(
        isinstance(span, list)
        and len(span) == 2
        and all(isinstance(edge, int | float) for edge in span)
        for span in value
    )


def held_audio(project: EpisodeProject, file_id: str, stamp: tuple[int, int]) -> Heard | None:
    entry = _files(project).get(file_id)
    if not isinstance(entry, dict) or entry.get("stamp") != list(stamp):
        return None
    heard = entry.get("heard")
    if not isinstance(heard, dict) or not all(_spans(spans) for spans in heard.values()):
        return None
    return heard


def recorded_plays(project: EpisodeProject) -> dict[str, str]:
    """What each clip's file plays, by file id. A file an older version wrote has none."""
    return {
        file_id: entry["plays"]
        for file_id, entry in _files(project).items()
        if isinstance(entry, dict) and isinstance(entry.get("plays"), str)
    }
