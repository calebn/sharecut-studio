from __future__ import annotations

import argparse
import functools
import importlib
import math
import random
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from types import ModuleType

from podcast_mcp.config.defaults import load_defaults
from podcast_mcp.edits.cut_application import TimelineCut, apply_timeline_cut
from podcast_mcp.edits.ripple import RippleRemoval, TrackExtent
from podcast_mcp.edits.timeline_ops import insert_gap
from podcast_mcp.models import CutIntent, EditMode, EpisodeProject, Program, save_project
from podcast_mcp.models.timeline import Clip
from podcast_mcp.project.store import HISTORY_ENTRY_LIMIT, WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace

ROOT = Path(__file__).resolve().parents[1]
CLIPS_PER_HOUR = 600
CUT_SEC = 0.4
GAP_SEC = 0.3
INSERT_SEC = 0.5
EDIT_KINDS = ("cut", "gap", "insert", "pin")
PER_STEP_BUDGET_BYTES = 50_000
TOTAL_BUDGET_BYTES = 100_000_000
REFERENCE_HOURS = 1.0


def load_fixtures() -> ModuleType:
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    return importlib.import_module("tests.video_fixtures")


fx = load_fixtures()


@dataclass(frozen=True)
class Run:
    label: str
    seconds: float
    snapshot_bytes: int
    history_bytes: int
    entries: int


def positive_float(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a number") from None
    if not math.isfinite(value) or value <= 0:
        raise argparse.ArgumentTypeError(f"{text} must be greater than 0")
    return value


def at_least_one(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"{text!r} is not a whole number") from None
    if value < 1:
        raise argparse.ArgumentTypeError(f"{text} must be at least 1")
    return value


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Measure what video adds to project history")
    parser.add_argument("--hours", type=positive_float, default=2.0)
    parser.add_argument("--cameras", type=at_least_one, default=3)
    parser.add_argument("--edits", type=at_least_one, default=1000)
    parser.add_argument("--seed", type=int, default=0)
    return parser.parse_args(argv)


def lay_clips(project: EpisodeProject, hours: float) -> None:
    total = hours * 3600.0
    for track in project.timeline.tracks:
        assert track.media is not None
        track.media.duration_sec = total
    count = int(hours * CLIPS_PER_HOUR)
    step = total / count
    for index in range(count):
        for track in project.timeline.tracks:
            project.timeline.clips.append(
                Clip(
                    id=f"{track.id}-c{index:05d}",
                    track_id=track.id,
                    source_id=track.id.replace("track", "lead"),
                    source_start=index * step,
                    source_end=(index + 1) * step - 0.05,
                    timeline_start=index * step,
                )
            )
    project.timeline.duration_sec = total


def build(workspace: str, hours: float, cameras: int, video: bool) -> Path:
    project = (
        fx.video_project(workspace, hours=hours, cams=cameras)
        if video
        else fx.audio_project(workspace, leads=cameras, duration_sec=hours * 3600.0)
    )
    lay_clips(project, hours)
    project.ensure_dirs()
    return save_project(project)


def edit_once(project: EpisodeProject, kind: str, rng: random.Random) -> None:
    duration = project.timeline.duration_sec or 0.0
    at = round(rng.uniform(0.0, duration - 10.0), 3)
    if kind == "insert":
        insert_gap(project, at, INSERT_SEC, defaults=load_defaults(), shift_anchors=True)
    elif kind == "pin":
        shots = project.timeline.program.shots
        if shots:
            index = rng.randrange(len(shots))
            source = "auto" if shots[index].source == "pinned" else "pinned"
            shots[index] = shots[index].model_copy(update={"source": source})
    else:
        length = CUT_SEC if kind == "cut" else GAP_SEC
        clips = [
            c for c in project.timeline.clips if c.timeline_end - c.timeline_start > 2 * length
        ]
        clip = clips[rng.randrange(len(clips))]
        at = round(clip.timeline_start + length, 3)
        track = project.track_by_id(clip.track_id)
        assert track is not None
        mode = EditMode.RIPPLE if kind == "cut" else EditMode.GAP
        apply_timeline_cut(
            project,
            TimelineCut(RippleRemoval.of([TrackExtent(track.id, at, at + length)]), mode),
            application_intent=CutIntent.HUMAN_BOUNDARIES,
            params={},
            defaults=load_defaults(),
        )


def drive(path: Path, edits: int, seed: int) -> Run:
    rng = random.Random(seed)
    ws = ProjectWorkspace.open(path)
    started = time.monotonic()
    for index in range(edits):
        kind = EDIT_KINDS[rng.randrange(len(EDIT_KINDS))]
        edit_seed = rng.randrange(1 << 30)
        ws.mutate(
            f"before edit {index}",
            f"after edit {index}",
            functools.partial(edit_once, kind=kind, rng=random.Random(edit_seed)),
        )
    seconds = time.monotonic() - started
    project = ws.project
    history_dir = project.history_dir()
    history_bytes = sum(f.stat().st_size for f in history_dir.rglob("*") if f.is_file())
    return Run(
        "",
        seconds,
        len(fx.snapshot_bytes(project)),
        history_bytes,
        len(project.history.entries),
    )


def attribution(project: EpisodeProject) -> dict[str, int]:
    full = len(fx.snapshot_bytes(project))
    plain = fx.strip_video(project)
    no_sources = project.model_copy(deep=True)
    no_sources.sources = plain.sources
    no_cameras = project.model_copy(deep=True)
    no_cameras.timeline.cameras = []
    no_program = project.model_copy(deep=True)
    no_program.timeline.program = Program()
    return {
        "cameras": full - len(fx.snapshot_bytes(no_cameras)),
        "program": full - len(fx.snapshot_bytes(no_program)),
        "sources.video+storage": full - len(fx.snapshot_bytes(no_sources)),
    }


def measure(args: argparse.Namespace) -> tuple[Run, Run, dict[str, int], int]:
    with tempfile.TemporaryDirectory(prefix="video-history-") as root:
        results = []
        for video in (False, True):
            workspace = Path(root) / ("video" if video else "audio")
            workspace.mkdir()
            path = build(str(workspace), args.hours, args.cameras, video)
            run = drive(path, args.edits, args.seed)
            results.append((run, ProjectWorkspace.open(path).project))
        audio_run, _ = results[0]
        video_run, video_project_after = results[1]
        reference = fx.video_project(str(Path(root) / "ref"), hours=REFERENCE_HOURS, cams=3)
        reference_bytes = len(fx.snapshot_bytes(reference)) - len(
            fx.snapshot_bytes(fx.strip_video(reference))
        )
        return audio_run, video_run, attribution(video_project_after), reference_bytes


def verdict(ok: bool) -> str:
    return "pass" if ok else "FAIL"


def table(
    args: argparse.Namespace, audio: Run, video: Run, split: dict[str, int], ref: int
) -> tuple[str, bool]:
    added = video.snapshot_bytes - audio.snapshot_bytes
    retained = min(args.edits, HISTORY_ENTRY_LIMIT)
    growth = video.history_bytes - audio.history_bytes
    per_step_ok = ref < PER_STEP_BUDGET_BYTES
    growth_ok = growth < TOTAL_BUDGET_BYTES
    rows = [
        ("hours / cameras / edits", f"{args.hours:g} / {args.cameras} / {args.edits}"),
        ("history entries kept (audio-only / video)", f"{audio.entries} / {video.entries}"),
        ("snapshot bytes, audio-only", f"{audio.snapshot_bytes:,}"),
        ("snapshot bytes, video", f"{video.snapshot_bytes:,}"),
        ("video bytes per snapshot", f"{added:,}"),
        *((f"  of which {name}", f"{size:,}") for name, size in split.items()),
        (
            f"estimate: video bytes per snapshot x {retained} retained entries",
            f"{added * retained:,}",
        ),
        ("history directory bytes, audio-only", f"{audio.history_bytes:,}"),
        ("history directory bytes, video", f"{video.history_bytes:,}"),
        ("measured directory growth from video", f"{growth:,}"),
        (
            "history bytes per entry, audio-only",
            f"{audio.history_bytes // max(audio.entries, 1):,}",
        ),
        ("history bytes per entry, video", f"{video.history_bytes // max(video.entries, 1):,}"),
        ("wall seconds, audio-only / video", f"{audio.seconds:.1f} / {video.seconds:.1f}"),
        ("video bytes per step for 1 h x 3 cameras", f"{ref:,}"),
        (
            f"video bytes per step for 1 h x 3 cameras < {PER_STEP_BUDGET_BYTES:,}",
            verdict(per_step_ok),
        ),
        (
            f"measured directory growth < {TOTAL_BUDGET_BYTES // 1_000_000} MB",
            verdict(growth_ok),
        ),
    ]
    lines = ["| measure | value |", "| --- | --- |"]
    lines.extend(f"| {name} | {value} |" for name, value in rows)
    if not growth_ok:
        lines.append(
            f"\nNote: measured directory growth is {growth:,} bytes, over the "
            f"{TOTAL_BUDGET_BYTES:,} byte bar. The whole history stores full snapshot copies; "
            "delta snapshots are tracked on epic #6026."
        )
    return "\n".join(lines), per_step_ok and growth_ok


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv)
    with write_grant(WriteGrantKind.DISPATCHER):
        audio, video, split, ref = measure(args)
    text, ok = table(args, audio, video, split, ref)
    print(text)
    return 0 if ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
