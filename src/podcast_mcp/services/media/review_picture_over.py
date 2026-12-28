"""What a review link shows over the cameras: b-roll, stills, name titles and captions (#6044).

It keeps a small project with only what draws them, so a published version is drawn by the same
code as the live edit, from what it was published with.
"""

from __future__ import annotations

import json
import threading
from collections import OrderedDict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import astuple, dataclass
from pathlib import Path
from typing import Any

from pydantic import TypeAdapter
from typing_extensions import TypedDict

from podcast_mcp.engines.heard_audio import Span, merge_spans, without_spans
from podcast_mcp.engines.timeline_render import timeline_duration_sec
from podcast_mcp.models.episode import EpisodeProject
from podcast_mcp.models.timeline import SourceRecording
from podcast_mcp.models.video import FrameBox, Overlay, Program
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media._lower_third_name import lower_third_name
from podcast_mcp.services.media._video_export_paths import (
    _resolve_contained_path,
    resolve_frame_box,
)
from podcast_mcp.services.media._video_file_check import file_quick_fp
from podcast_mcp.services.media.video_caption_pictures import (
    ProgramCaptionCue,
    program_caption_timing,
)
from podcast_mcp.services.media.video_clip_previews import ClipFile, project_clip_files
from podcast_mcp.services.media.video_review_picture import ReviewPictureAspectRatio
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.project_state import FileRevision
from podcast_mcp.util.redact import looks_like_abs_fs_path

_SOURCES = TypeAdapter(list[SourceRecording])
#: How ffmpeg's names of the pixels that can be see-through start.
_SEE_THROUGH = ("yuva", "ayuv", "vuya", "rgba", "argb", "bgra", "abgr", "gbrap", "ya8", "ya16")


class StoredPictureOver(TypedDict):
    program: dict[str, Any]
    sources: list[dict[str, Any]]
    clips: dict[str, tuple[Any, ...]]
    stills: dict[str, str]
    cues: list[tuple[Any, ...]]


@dataclass(frozen=True, slots=True)
class PictureLayer:
    """One overlay, by a key that says nothing about it."""

    key: str
    overlay: Overlay
    #: Another one when its picture is.
    look: str
    #: What b-roll plays, or None when that is not on this computer.
    clip: ClipFile | None = None
    box: FrameBox | None = None
    #: B-roll that the show under it can be seen through.
    see_through: bool = False


@dataclass(frozen=True, slots=True)
class PictureOver:
    #: Holds the overlays, their files, the captions' look, the colors and the font, nothing else.
    scene: EpisodeProject
    clips: Mapping[str, ClipFile]
    #: By source, the still it was: another file under its name is never shown for it.
    stills: Mapping[str, str]
    #: None until they are read from the live show, which takes a moment for a long one.
    cues: tuple[ProgramCaptionCue, ...] | None = None

    def fills(self) -> list[Overlay]:
        """The b-roll that fills the frame, so that the show under it can't be seen.

        It does without its file too: what it hides is not in the show, so nobody gets to see it.
        """
        clear = self._see_through()
        overlays = self.scene.timeline.program.overlays
        return [o for o in overlays if o.kind == "broll" and o.ref not in clear]

    def _see_through(self) -> set[str]:
        """The files that can be seen through."""
        return {
            source.id
            for source in self.scene.sources
            if source.video is not None and (source.video.pix_fmt or "").startswith(_SEE_THROUGH)
        }

    def layers(self, shape: ReviewPictureAspectRatio) -> tuple[PictureLayer, ...]:
        """What lies over the show and can be seen. What hides nothing is left out without its
        file."""
        program = self.scene.timeline.program
        titles = [o.model_dump(mode="json") for o in program.overlays if o.kind == "lower_third"]
        # Titles make room for each other, so each one's picture depends on them all.
        together = json.dumps([titles, program.colors.model_dump(), program.font, shape])
        fills, clear = self.fills(), self._see_through()
        layers = []
        for overlay in program.overlays:
            key = layer_key(overlay.id)
            box = resolve_frame_box(overlay.framing, shape)
            if overlay.kind == "lower_third":
                layers.append(PictureLayer(key, overlay, short_digest(together)))
                continue
            if not any(without_spans((overlay.start, overlay.end), hidden_spans(fills, overlay))):
                continue
            clip = self.clips.get(overlay.ref) if overlay.kind == "broll" else None
            file = clip.quick_fp if clip is not None else self.stills.get(overlay.ref)
            see_through = overlay.kind == "broll" and overlay.ref in clear
            if file is None and (see_through or overlay.kind == "still"):
                continue
            framed = None if box is None else box.model_dump()
            look = short_digest(json.dumps([file, overlay.source_start, framed, shape]))
            layers.append(PictureLayer(key, overlay, look, clip, box, see_through))
        return tuple(layers)

    def caption_look(self) -> str:
        program = self.scene.timeline.program
        style = [program.captions.model_dump(), program.colors.model_dump(), program.font]
        return short_digest(json.dumps(style))

    def to_json(self) -> StoredPictureOver:
        return {
            "program": self.scene.timeline.program.model_dump(mode="json"),
            "sources": _SOURCES.dump_python(self.scene.sources, mode="json"),
            "clips": {ref: astuple(clip) for ref, clip in self.clips.items()},
            "stills": dict(self.stills),
            "cues": [astuple(cue) for cue in self.cues or ()],
        }

    @classmethod
    def from_json(cls, raw: Mapping[str, Any]) -> PictureOver:
        scene = _scene(
            Program.model_validate(raw["program"]), _SOURCES.validate_python(raw["sources"])
        )
        clips = {
            str(ref): ClipFile(str(fp), int(width), int(height), float(length))
            for ref, (fp, width, height, length) in raw["clips"].items()
        }
        stills = {str(ref): str(fp) for ref, fp in raw["stills"].items()}
        cues = tuple(
            ProgramCaptionCue(
                float(start), float(end), tuple(str(line) for line in lines), int(margin)
            )
            for start, end, lines, margin in raw["cues"]
        )
        return cls(scene, clips, stills, cues)


def stacked(overlay: Overlay) -> tuple[int, float, str]:
    """The order in which an export lays b-roll and stills over the show, the uppermost last."""
    return overlay.z, overlay.start, overlay.id


def hidden_spans(fills: Iterable[Overlay], under: Overlay | None = None) -> tuple[Span, ...]:
    """Where *fills* hides the cameras, or *under*, which is b-roll or a still."""
    return merge_spans(
        (fill.start, fill.end) for fill in fills if under is None or stacked(fill) > stacked(under)
    )


def layer_key(overlay_id: str) -> str:
    return f"over-{short_digest(overlay_id)}"


def cue_key(cue: ProgramCaptionCue) -> str:
    return short_digest(json.dumps([cue.lines, cue.margin_v]))


def _scene(program: Program, sources: Sequence[SourceRecording]) -> EpisodeProject:
    scene = EpisodeProject.create("Review picture", ".")
    scene.sources = list(sources)
    scene.timeline.program = program
    return scene


def plan_picture_over(project: EpisodeProject) -> PictureOver | None:
    """What lies over the cameras of *project* as it is edited now, up to the end of the show."""
    program = project.timeline.program
    if not program.overlays and not program.captions.enabled:
        return None
    end = timeline_duration_sec(project)
    overlays = []
    for overlay in program.overlays:
        if overlay.start >= end:
            continue
        changes: dict[str, Any] = {"end": min(overlay.end, end), "sound": None}
        if overlay.kind == "lower_third":
            changes["name"] = lower_third_name(project, overlay)
        overlays.append(overlay.model_copy(update=changes))
    files = {overlay.ref for overlay in overlays if overlay.kind != "lower_third"}
    scene = _scene(
        Program(
            overlays=overlays, captions=program.captions, colors=program.colors, font=program.font
        ),
        [
            SourceRecording(
                id=source.id, path=source.path, duration_sec=source.duration_sec, video=source.video
            )
            for source in project.sources
            if source.id in files
        ],
    )
    root = project.workspace_path()
    refs = {overlay.ref for overlay in overlays if overlay.kind == "still"}
    stills = {}
    for source in scene.sources:
        if source.id in refs:
            fp = file_now(root, source)
            if fp is not None:
                stills[source.id] = fp
    return PictureOver(scene, project_clip_files(scene, root) if files else {}, stills)


def file_now(root: Path, source: SourceRecording) -> str | None:
    """The key of what the file of *source* holds now, or None where it can't be read."""
    try:
        return file_quick_fp(_resolve_contained_path(root, source.path, label="overlay"))
    except (CodedValueError, OSError):
        return None


def plan_captions(
    project: EpisodeProject, shape: ReviewPictureAspectRatio
) -> tuple[ProgramCaptionCue, ...]:
    """The captions of *project*: only words that the show plays, as guests may read them."""
    return tuple(
        cue
        for cue in program_caption_timing(project, shape)
        if not any(looks_like_abs_fs_path(word) for line in cue.lines for word in line.split())
    )


_KEPT_SHOWS = 8
_LIVE: OrderedDict[tuple[str, FileRevision, str], tuple[ProgramCaptionCue, ...]] = OrderedDict()
_LIVE_GUARD = threading.Lock()


def shown_captions(
    ws: ProjectWorkspace, over: PictureOver | None, shape: ReviewPictureAspectRatio
) -> tuple[ProgramCaptionCue, ...]:
    """The captions of *over*, read from the live show of *ws* where it doesn't have them.

    Each caption is a request of its own, so those of a live show are kept until its next edit.
    """
    if over is None:
        return ()
    if over.cues is not None:
        return over.cues
    revision = ws.loaded_file_revision
    if revision is None:
        return plan_captions(ws.project, shape)
    key = (str(ws.path), revision, shape)
    with _LIVE_GUARD:
        known = _LIVE.get(key)
        if known is not None:
            _LIVE.move_to_end(key)
            return known
    cues = plan_captions(ws.project, shape)
    with _LIVE_GUARD:
        _LIVE[key] = cues
        while len(_LIVE) > _KEPT_SHOWS:
            _LIVE.popitem(last=False)
    return cues
