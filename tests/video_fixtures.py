from __future__ import annotations

import math
import random
import re
from bisect import bisect_right
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from itertools import accumulate, cycle, islice, pairwise, takewhile

from podcast_mcp.engines.camera_frame import HOLD_LAST_FRAME_MAX_SEC
from podcast_mcp.engines.clips_ops import update_timeline_duration
from podcast_mcp.models import (
    Camera,
    CameraMedia,
    CameraSync,
    Clip,
    EpisodeProject,
    MediaStorage,
    Program,
    Shot,
    SourceRecording,
    Track,
    Transcript,
    TranscriptWord,
    VideoStreamInfo,
)
from podcast_mcp.models.clip_timing import ClipTiming
from podcast_mcp.models.timeline import ClipMuteRegion, MediaAsset
from podcast_mcp.models.video import Overlay, SyncMethod, SyncStep
from podcast_mcp.project.snapshot_objects import snapshot_json_chunks
from podcast_mcp.project.store import snapshot_from_project

CHAPTER_SEC = 300.0
_NEW_SHOT_ID = re.compile(r"shot-[0-9a-f]{8}")
SHOTS_PER_HOUR = 400


def alike(shots: Sequence[Shot]) -> list[Shot]:
    """The shots with one id for all that an edit made, to compare two runs: such ids are random."""
    return [
        s.model_copy(update={"id": "made"}) if _NEW_SHOT_ID.fullmatch(s.id) else s for s in shots
    ]


@dataclass(frozen=True)
class VideoLayout:
    sources: list[SourceRecording]
    cameras: list[Camera]
    program: Program


def stream_info(duration_sec: float) -> VideoStreamInfo:
    return VideoStreamInfo(
        codec="h264",
        width=1920,
        height=1080,
        fps_num=30000,
        fps_den=1001,
        duration_sec=duration_sec,
        frame_count=int(duration_sec * 30000 / 1001),
        pix_fmt="yuv420p",
        color={"space": "bt709", "range": "tv"},
    )


def camera_source(source_id: str, duration_sec: float) -> SourceRecording:
    return SourceRecording(
        id=source_id,
        path=f"raw/{source_id}.mp4",
        label=source_id,
        duration_sec=duration_sec,
        video=stream_info(duration_sec),
        storage=MediaStorage(mode="reference", quick_fp="q" * 16, size_bytes=1_500_000_000),
    )


def lead_source(index: int, duration_sec: float) -> SourceRecording:
    return SourceRecording(
        id=f"lead-{index}",
        path=f"raw/lead-{index}.wav",
        speaker=f"Speaker {index}",
        duration_sec=duration_sec,
        sample_rate=48000,
        channels=1,
    )


def dialogue_track(index: int) -> Track:
    return Track(
        id=f"track-{index}",
        label=f"Speaker {index}",
        media=MediaAsset(path=f"raw/lead-{index}.wav", duration_sec=1.0),
    )


def sync_row(
    media_id: str, lead_source_id: str, offset_sec: float, confidence: float
) -> CameraSync:
    return CameraSync(
        id=f"{media_id}:{lead_source_id}",
        lead_source_id=lead_source_id,
        offset_sec=offset_sec,
        drift_ppm=12.5,
        method="audio",
        confidence=confidence,
    )


def synthetic_cameras(
    hours: float, cams: int, leads: int, confidence: float = 6.0
) -> tuple[list[SourceRecording], list[Camera]]:
    total = hours * 3600.0
    chapters = max(1, round(total / CHAPTER_SEC))
    sources: list[SourceRecording] = []
    cameras: list[Camera] = []
    for c in range(cams):
        media: list[CameraMedia] = []
        for k in range(chapters):
            media_id = f"cam{c}-ch{k:02d}"
            sources.append(camera_source(media_id, CHAPTER_SEC))
            media.append(
                CameraMedia(
                    id=media_id,
                    source_id=media_id,
                    kind="chapter",
                    sync=[sync_row(media_id, f"lead-{c % leads}", 0.25 + c, confidence)],
                )
            )
        cameras.append(
            Camera(
                id=f"cam{c}",
                label=f"Camera {c + 1}",
                follows_track_id=f"track-{c % leads}",
                media=media,
                wide=c == 0,
            )
        )
    return sources, cameras


def shot_boundary(index: int, count: int, total: float) -> float:
    if index >= count:
        return total
    return round(index * total / count + (index % 7) * 0.137, 3)


def synthetic_program(hours: float, cams: int) -> Program:
    total = hours * 3600.0
    count = round(hours * SHOTS_PER_HOUR)
    shots = [
        Shot(
            id=f"shot-{i:04d}",
            start=shot_boundary(i, count, total),
            end=shot_boundary(i + 1, count, total),
            cam=f"cam{i % cams}",
            source="pinned" if i % 25 == 0 else "auto",
            reviewed=i % 50 == 0,
        )
        for i in range(count)
    ]
    overlays = [
        Overlay(
            id=f"ov-{i}", kind="still", start=i * 600.0, end=i * 600.0 + 5.0, ref="raw/card.png"
        )
        for i in range(int(total // 600))
    ]
    return Program(shots=shots, overlays=overlays)


def big_program(hours: float = 1.0, cams: int = 3) -> VideoLayout:
    sources, cameras = synthetic_cameras(hours, cams, leads=cams)
    return VideoLayout(sources, cameras, synthetic_program(hours, cams))


def audio_project(workspace: str, leads: int = 3, duration_sec: float = 3600.0) -> EpisodeProject:
    project = EpisodeProject.create("video-fixture", workspace)
    project.sources = [lead_source(i, duration_sec) for i in range(leads)]
    project.timeline.tracks = [dialogue_track(i) for i in range(leads)]
    return project


def apply_layout(project: EpisodeProject, layout: VideoLayout) -> EpisodeProject:
    project.sources = [*project.sources, *layout.sources]
    project.timeline.cameras = list(layout.cameras)
    project.timeline.program = layout.program.model_copy(deep=True)
    return project


def video_project(workspace: str, hours: float = 1.0, cams: int = 3) -> EpisodeProject:
    return apply_layout(
        audio_project(workspace, leads=cams, duration_sec=hours * 3600.0), big_program(hours, cams)
    )


def strip_video(project: EpisodeProject) -> EpisodeProject:
    plain = project.model_copy(deep=True)
    plain.sources = [s for s in plain.sources if s.video is None]
    plain.timeline.cameras = []
    plain.timeline.program = Program()
    return plain


def snapshot_bytes(project: EpisodeProject) -> bytes:
    return b"".join(snapshot_json_chunks(snapshot_from_project(project)))


LEAD_TRACK = "track-0"
LEAD_SOURCE = "lead-0"
CAMERA_ID = "cam0"


def lane_clip(
    clip_id: str,
    timeline_start: float,
    source_start: float,
    source_end: float,
    *,
    track_id: str = LEAD_TRACK,
    source_id: str | None = None,
    timing: ClipTiming | None = None,
    mute_regions: list[ClipMuteRegion] | None = None,
) -> Clip:
    return Clip(
        id=clip_id,
        track_id=track_id,
        source_start=source_start,
        source_end=source_end,
        timeline_start=timeline_start,
        source_id=source_id,
        timing=timing,
        mute_regions=mute_regions or [],
    )


def sync_to(
    media_id: str,
    lead_source_id: str = LEAD_SOURCE,
    offset_sec: float = 2.0,
    *,
    confidence: float = 6.0,
    method: SyncMethod = "audio",
    confirmed: bool = False,
    drift_ppm: float = 0.0,
    steps: tuple[tuple[float, float], ...] = (),
    lip_offset_ms: float = 0.0,
) -> CameraSync:
    return CameraSync(
        id=f"{media_id}:{lead_source_id}",
        lead_source_id=lead_source_id,
        offset_sec=offset_sec,
        drift_ppm=drift_ppm,
        steps=[SyncStep(at_sec=at, delta_sec=delta) for at, delta in steps],
        lip_offset_ms=lip_offset_ms,
        method=method,
        confidence=confidence,
        confirmed=confirmed,
    )


def follow_whole_lane(project: EpisodeProject, *, offsets: Mapping[str, float]) -> None:
    """Give every camera's lane one uncut clip and sync each media id to it at its offset."""
    lead = project.source_by_id(LEAD_SOURCE)
    if lead is None:
        lead = lead_source(0, 600.0)
        project.sources.append(lead)
    end = 0.0
    for media in (m for cam in project.timeline.cameras for m in cam.media):
        media.sync = [sync_to(media.id, lead.id, offsets[media.id])]
        source = project.source_by_id(media.source_id)
        assert source is not None and source.duration_sec is not None
        end = max(end, source.duration_sec - offsets[media.id])
    lanes = dict.fromkeys(cam.follows_track_id for cam in project.timeline.cameras)
    project.timeline.clips = [
        lane_clip(f"whole-{lane}", 0.0, 0.0, end, track_id=lane, source_id=lead.id)
        for lane in lanes
    ]


def media_file(
    media_id: str,
    *rows: CameraSync,
    start_pts: float = 0.0,
    duration: float = 700.0,
) -> tuple[CameraMedia, SourceRecording]:
    source = camera_source(media_id, duration)
    assert source.video is not None
    source.video = source.video.model_copy(update={"start_pts_sec": start_pts})
    return CameraMedia(id=media_id, source_id=media_id, sync=list(rows)), source


def make_camera(
    camera_id: str,
    media: list[tuple[CameraMedia, SourceRecording]],
    *,
    track_id: str = LEAD_TRACK,
    wide: bool = False,
) -> tuple[Camera, list[SourceRecording]]:
    camera = Camera(
        id=camera_id,
        label=camera_id,
        follows_track_id=track_id,
        media=[m for m, _ in media],
        wide=wide,
    )
    return camera, [s for _, s in media]


def lane_project(
    clips: list[Clip],
    *,
    cameras: list[tuple[Camera, list[SourceRecording]]] | None = None,
    leads: int = 1,
    shots: list[Shot] | None = None,
    extra_sources: list[SourceRecording] | None = None,
) -> EpisodeProject:
    project = EpisodeProject.create("video-rig", "/tmp/video-rig")
    project.sources = [lead_source(i, 600.0) for i in range(leads)]
    project.timeline.tracks = [dialogue_track(i) for i in range(leads)]
    for track in project.timeline.tracks:
        assert track.media is not None
        track.media.duration_sec = 600.0
    project.timeline.clips = clips
    chosen = cameras
    if chosen is None:
        chosen = [make_camera(CAMERA_ID, [media_file("cam0-m0", sync_to("cam0-m0"))])]
    for camera, sources in chosen:
        project.timeline.cameras.append(camera)
        project.sources.extend(sources)
    project.sources.extend(extra_sources or [])
    project.timeline.program = Program(shots=shots or [])
    return project


def room_tone_source(track_id: str = LEAD_TRACK) -> SourceRecording:
    return SourceRecording(
        id=f"room-tone-{track_id}",
        path=f"raw/room-tone/{track_id}.wav",
        duration_sec=30.0,
        sample_rate=48000,
        channels=1,
    )


BEEP_FIRST_SEC = 0.25
BEEP_PERIOD_SEC = 0.5
BEEP_LEN_SEC = 0.08
SYNC_ERROR_SEC = 0.005
LIP_MIN_MS = 15.0
LIP_MAX_MS = 40.0
SCALED_CLIP_SHARE = 0.3
SCALE_PPM_RANGE = (600.0, 1000.0)
DRIFT_CHOICES_PPM = (0.0, 60.0, -60.0)
CFR_RATES = ((24000, 1001), (25, 1), (30, 1), (60, 1))
VFR_PATTERN_LEN = 48
VFR_MIN_FRAME_SEC = 1 / 60
VFR_MAX_FRAME_SEC = 1 / 20
CAMERA_VARIANTS = ("single", "chaptered", "gapped", "stepped")
UNSYNCED_CAMERA = "cam-b"
UNSYNCED_CONFIDENCE = 2.0
EDGE_MARGIN_SEC = 0.05


@dataclass
class FrameTable:
    fps_num: int
    fps_den: int
    vfr: tuple[float, ...] = ()

    def index_at(self, local_pts: float) -> int:
        if self.vfr:
            return max(bisect_right(self.vfr, local_pts) - 1, 0)
        return max(math.floor(local_pts * self.fps_num / self.fps_den + 1e-9), 0)


def vfr_table(rng: random.Random, duration: float) -> FrameTable:
    pattern = [rng.uniform(VFR_MIN_FRAME_SEC, VFR_MAX_FRAME_SEC) for _ in range(VFR_PATTERN_LEN)]
    stamps = accumulate(islice(cycle(pattern), int(duration * 60) + 2), initial=0.0)
    return FrameTable(30, 1, tuple(takewhile(lambda p: p < duration, stamps)))


@dataclass(frozen=True)
class LeadAudio:
    source_id: str
    track_id: str
    base: float
    duration: float

    def onset(self, k: int) -> float:
        return BEEP_FIRST_SEC + k * BEEP_PERIOD_SEC

    def onsets_within(self, start: float, end: float) -> range:
        first = math.ceil((start - BEEP_FIRST_SEC) / BEEP_PERIOD_SEC - 1e-9)
        last = math.floor((end - BEEP_LEN_SEC - BEEP_FIRST_SEC) / BEEP_PERIOD_SEC + 1e-9)
        return range(max(first, 0), last + 1)


@dataclass(frozen=True)
class MediaTruth:
    media_id: str
    start: float
    end: float
    frames: FrameTable


@dataclass(frozen=True)
class Flash:
    media_id: str | None
    index: int
    local_pts: float
    margin: float


@dataclass
class CameraTruth:
    camera_id: str
    track_id: str
    variant: str
    drift: float
    offset: float
    steps: list[tuple[float, float]]
    media: list[MediaTruth] = field(default_factory=list)
    synced: bool = True
    lip: float = 0.0

    def clock(self, session_sec: float) -> float:
        jumps = math.fsum(delta for at, delta in self.steps if at <= session_sec)
        return (session_sec + jumps) * (1.0 + self.drift) + self.offset + self.lip

    def flash(self, session_sec: float) -> Flash:
        clock = self.clock(session_sec)
        edges = [e for m in self.media for e in (m.start, m.end)]
        # A camera whose clock jumps back was paused for that long, and has no picture of it.
        pauses = [(at + delta, at) for at, delta in self.steps if delta < -HOLD_LAST_FRAME_MAX_SEC]
        jumps = [at for at, _ in self.steps] + [start for start, _ in pauses]
        margin = min([abs(clock - e) for e in edges] + [abs(session_sec - at) for at in jumps])
        if any(start <= session_sec < end for start, end in pauses):
            return Flash(None, 0, clock, margin)
        for m in self.media:
            if m.start <= clock < m.end:
                local = clock - m.start
                return Flash(m.media_id, m.frames.index_at(local), local, margin)
        return Flash(None, 0, clock, margin)


class Rig:
    def __init__(self, seed: int) -> None:
        self.seed = seed
        rng = random.Random(seed)
        self.rng = rng
        self.track_count = rng.choice((2, 3))
        self.pause_resume = rng.random() < 0.35
        self.leads: dict[str, LeadAudio] = {}
        self.cameras: dict[str, CameraTruth] = {}
        sources: list[SourceRecording] = []
        for t in range(self.track_count):
            sources.extend(self._lead_sources(t))
        clips = [c for t in range(self.track_count) for c in self._track_clips(t)]
        self.total = max(c.timeline_end for c in clips)
        self.session_end = max(lead.base + lead.duration for lead in self.leads.values())
        camera_pairs: list[tuple[Camera, list[SourceRecording]]] = []
        for index in range(rng.choice((1, 2, 3))):
            camera_pairs.append(self._camera(f"cam{index}", index % self.track_count, True))
        if rng.random() < 0.4:
            camera_pairs.append(self._camera(UNSYNCED_CAMERA, 0, False))
        shots = self._shots([c.id for c, _ in camera_pairs])
        self.project = lane_project(
            clips,
            cameras=camera_pairs,
            leads=self.track_count,
            shots=shots,
            extra_sources=[room_tone_source(f"track-{t}") for t in range(self.track_count)],
        )
        self._fit_sources(sources)
        update_timeline_duration(self.project)
        self.project.timeline.program.overlays = self._overlays()

    def _lead_sources(self, t: int) -> list[SourceRecording]:
        rng = self.rng
        first = rng.uniform(360.0, 600.0)
        self.leads[f"lead-{t}"] = LeadAudio(f"lead-{t}", f"track-{t}", 0.0, first)
        out = [lead_source(t, first)]
        if self.pause_resume:
            second = rng.uniform(120.0, 240.0)
            base = first + rng.uniform(2.0, 20.0)
            self.leads[f"lead-{t}b"] = LeadAudio(f"lead-{t}b", f"track-{t}", base, second)
            extra = lead_source(t, second).model_copy(
                update={"id": f"lead-{t}b", "path": f"raw/lead-{t}b.wav"}
            )
            out.append(extra)
        return out

    def _fit_sources(self, sources: list[SourceRecording]) -> None:
        by_id = {s.id: s for s in sources}
        known = {s.id for s in self.project.sources}
        for source in self.project.sources:
            if source.id in by_id:
                source.duration_sec = by_id[source.id].duration_sec
        self.project.sources.extend(s for s in sources if s.id not in known)
        for track in self.project.timeline.tracks:
            assert track.media is not None
            track.media.duration_sec = self.leads[track.id.replace("track", "lead")].duration

    def _track_clips(self, t: int) -> list[Clip]:
        rng = self.rng
        clips: list[Clip] = []
        for lead in self.leads_of(f"track-{t}"):
            wanted = rng.randint(10, 30)
            cuts = sorted(rng.uniform(0.0, lead.duration) for _ in range(wanted - 1))
            edges = [0.0, *cuts, lead.duration]
            prior_end = max((c.timeline_end for c in clips), default=0.0)
            shift = prior_end + rng.uniform(0.0, 2.0)
            cursor = 0.0
            for a, b in pairwise(edges):
                if b - a < 0.3 or a < cursor:
                    continue
                clip = lane_clip(
                    f"t{t}-{lead.source_id}-{len(clips):03d}",
                    a + shift,
                    a,
                    b,
                    track_id=f"track-{t}",
                    source_id=lead.source_id,
                    timing=self._scaled_timing(),
                )
                clips.append(clip)
                shift += (b - a) * (clip.time_scale - 1.0)
                cursor = b
                roll = rng.random()
                if roll < 0.25:
                    shift += rng.uniform(0.05, 3.0)
                elif roll < 0.4:
                    skipped = rng.uniform(0.2, 4.0)
                    cursor = b + skipped
                    shift -= skipped
        return clips

    def _scaled_timing(self) -> ClipTiming | None:
        if self.rng.random() >= SCALED_CLIP_SHARE:
            return None
        ppm = self.rng.choice((-1.0, 1.0)) * self.rng.uniform(*SCALE_PPM_RANGE)
        return ClipTiming(steps=[], drift_ppm=ppm)

    def _overlays(self) -> list[Overlay]:
        rng = self.rng
        overlays = []
        for index in range(rng.randint(2, 6)):
            start = rng.uniform(0.0, self.total - 2.0)
            end = min(start + rng.uniform(1.0, 30.0), self.total)
            overlays.append(
                Overlay(id=f"ov-{index}", kind="still", start=start, end=end, ref="raw/card.png")
            )
        return overlays

    def _camera(
        self, camera_id: str, index: int, synced: bool
    ) -> tuple[Camera, list[SourceRecording]]:
        rng = self.rng
        track_id = f"track-{index}"
        variant = rng.choice(CAMERA_VARIANTS) if synced else "single"
        if variant == "stepped" and self.pause_resume:
            variant = "single"
        steps = self._steps(variant)
        truth = CameraTruth(
            camera_id,
            track_id,
            variant,
            rng.choice(DRIFT_CHOICES_PPM) / 1e6,
            rng.uniform(-4.0, 4.0),
            steps,
            synced=synced,
            lip=rng.choice((-1.0, 1.0)) * rng.uniform(LIP_MIN_MS, LIP_MAX_MS) / 1e3,
        )
        self.cameras[camera_id] = truth
        end = truth.clock(self.session_end + 5.0) + 5.0
        windows = self._windows(variant, end)
        frames_by_media: list[tuple[str, float, float, FrameTable]] = []
        for i, (a, b) in enumerate(windows):
            frames_by_media.append((f"{camera_id}-m{i}", a, b, self._frames(b - a)))
        truth.media = [MediaTruth(m, a, b, f) for m, a, b, f in frames_by_media]
        pairs = [self._media_pair(truth, m, a, b, f) for m, a, b, f in frames_by_media]
        return make_camera(camera_id, pairs, track_id=track_id, wide=camera_id == "cam0")

    def _steps(self, variant: str) -> list[tuple[float, float]]:
        if variant != "stepped":
            return []
        rng = self.rng
        times = sorted(rng.sample(range(20, 300), rng.randint(1, 3)))
        return [(t + 0.125, rng.choice((-1.0, 1.0)) * rng.uniform(0.3, 1.5)) for t in times]

    def _windows(self, variant: str, end: float) -> list[tuple[float, float]]:
        rng = self.rng
        if variant in ("single", "stepped"):
            return [(0.0, end)]
        count = rng.randint(4, 9)
        cuts = sorted(rng.uniform(5.0, end - 5.0) for _ in range(count - 1))
        edges = [0.0, *cuts, end]
        gap = (lambda: rng.uniform(2.0, 20.0)) if variant == "gapped" else (lambda: 0.0)
        windows: list[tuple[float, float]] = []
        for a, b in pairwise(edges):
            pause = gap()
            start = a + pause
            if b - start > 1.0:
                windows.append((start, b))
        return windows

    def _frames(self, duration: float) -> FrameTable:
        if self.rng.random() < 0.4:
            return vfr_table(self.rng, duration)
        return FrameTable(*self.rng.choice(CFR_RATES))

    def _media_pair(
        self, truth: CameraTruth, media_id: str, a: float, b: float, frames: FrameTable
    ) -> tuple[CameraMedia, SourceRecording]:
        rows = []
        for lead in self.leads_of(truth.track_id):
            offset = lead.base * (1.0 + truth.drift) + truth.offset - a
            rows.append(
                sync_to(
                    media_id,
                    lead.source_id,
                    offset + self.rng.uniform(-SYNC_ERROR_SEC, SYNC_ERROR_SEC),
                    confidence=6.0 if truth.synced else UNSYNCED_CONFIDENCE,
                    drift_ppm=truth.drift * 1e6,
                    steps=tuple((at - lead.base, delta) for at, delta in truth.steps),
                    lip_offset_ms=truth.lip * 1e3,
                )
            )
        pair = media_file(media_id, *rows, duration=b - a)
        info = pair[1].video
        assert info is not None
        pair[1].video = info.model_copy(
            update={"fps_num": frames.fps_num, "fps_den": frames.fps_den}
        )
        return pair

    def _shots(self, camera_ids: list[str]) -> list[Shot]:
        rng = self.rng
        shots: list[Shot] = []
        at = 0.0
        while at < self.total - 5.0:
            end = min(round(at + rng.uniform(4.0, 40.0), 3), math.floor(self.total * 1000) / 1000)
            shots.append(
                Shot(
                    id=f"shot-{len(shots):03d}",
                    start=at,
                    end=end,
                    cam=rng.choice(camera_ids),
                    source="pinned" if rng.random() < 0.2 else "auto",
                )
            )
            at = end + (rng.uniform(0.5, 3.0) if rng.random() < 0.1 else 0.0)
        return shots

    def leads_of(self, track_id: str) -> list[LeadAudio]:
        return [lead for lead in self.leads.values() if lead.track_id == track_id]

    def lead_for(self, clip: Clip) -> LeadAudio | None:
        return self.leads.get(clip.source_id or "")

    def flash(self, camera_id: str, lead: LeadAudio, source_sec: float) -> Flash:
        return self.cameras[camera_id].flash(lead.base + source_sec)

    @property
    def synced_camera_ids(self) -> list[str]:
        return [c for c, truth in self.cameras.items() if truth.synced]


TALK_SEC = 590.0
TALK_TURN_SEC = 20.0
WORD_STEP_SEC = 0.35


def talk_words(track_index: int, tracks: int = 2) -> list[TranscriptWord]:
    words: list[TranscriptWord] = []
    t = 0.0
    while t + 0.3 < TALK_SEC:
        if int(t // TALK_TURN_SEC) % tracks == track_index:
            words.append(TranscriptWord(text=f"w{len(words)}", start=t, end=t + 0.3))
        t = round(t + WORD_STEP_SEC, 6)
    return words


def cut_shots(start: float, end: float, every: float, cams: tuple[str, ...]) -> list[Shot]:
    edges = [start + every * i for i in range(int((end - start) // every))] + [end]
    return [
        Shot(id=f"shot-{i + 1:04d}", start=a, end=b, cam=cams[i % len(cams)])
        for i, (a, b) in enumerate(pairwise(edges))
    ]


def talk_project(shots: list[Shot] | None = None, *, enabled: bool = True) -> EpisodeProject:
    cams = [
        make_camera(
            cam, [media_file(f"{cam}-m0", sync_to(f"{cam}-m0", f"lead-{i}"))], track_id=f"track-{i}"
        )
        for i, cam in enumerate(("camA", "camB"))
    ]
    clips = [lane_clip(f"c{i}", 0.0, 0.0, TALK_SEC, track_id=f"track-{i}") for i in range(2)]
    project = lane_project(clips, cameras=cams, leads=2)
    project.transcripts = [Transcript(track_id=f"track-{i}", words=talk_words(i)) for i in range(2)]
    chosen = cut_shots(0.0, TALK_SEC, 6.0, ("camA", "camB")) if shots is None else shots
    project.timeline.program = Program(shots=chosen)
    project.timeline.program.director.enabled = enabled
    return project
