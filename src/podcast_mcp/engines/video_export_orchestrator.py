"""Pure chunked video export orchestrator, cache invalidation, and readiness (VID-11)."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, fields, replace
from fractions import Fraction
from typing import Any, Literal, TypeVar

from podcast_mcp.engines import video_export_presets as _vp
from podcast_mcp.engines.video_encoder_tier import EncoderTier, VideoEncoderProbe
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.text import size_text

ExportPhase = (
    Literal["planning", "rendering_chunks", "muxing_master"]
    | Literal["completed", "cancelled", "failed", "queued_to_host"]
)
DeliverReadinessStatus = Literal["ready", "blocked", "warning"]
IOS_MIN_MEMORY_4K_BYTES = 1_536 * 1024 * 1024
IOS_MIN_MEMORY_1080P_BYTES = 768 * 1024 * 1024
IOS_MIN_MEMORY_720P_BYTES = 512 * 1024 * 1024
_DEFAULT_FPS, _PRESETS = _vp.FrameRate(30, 1), frozenset(_vp.VIDEO_EXPORT_PRESETS)
_CTRL_RE, _SHA_RE = re.compile(r"[\x00-\x1f\x7f-\x9f]"), re.compile(r"\A[0-9a-f]{64}\Z")
_CLIP_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_-]{0,79}\Z")
_REL_RE = re.compile(r"\A(?!.*[\x00-\x1f\x7f-\x9f])(?![/\\])(?![A-Za-z]:)[^/\\]+(?:/[^/\\]+)*\Z")
_GPL_SUBS, _TIERS = ("libx264", "libx265"), frozenset({"hw", "openh264"})
_PROBE_TIERS, _CODECS = _TIERS | frozenset({"none"}), frozenset({"h264", "hevc"})
_CAPTIONS = frozenset({"none", "burned_in", "srt", "vtt"})
_CANC = frozenset({"planning", "rendering_chunks", "muxing_master"})
_PHASES = _CANC | frozenset({"completed", "cancelled", "failed", "queued_to_host"})
_T = TypeVar("_T")


def _req(ok: bool, msg: str, code: str = "invalid_arguments") -> None:
    if not ok:
        raise CodedValueError(msg, code=code)


class _DictMixin:
    def to_dict(self: Any) -> dict[str, Any]:
        def p(v: Any) -> Any:
            if hasattr(v, "to_dict"):
                return v.to_dict()
            if isinstance(v, tuple):
                return [p(x) for x in v]
            return {k: p(x) for k, x in v.items()} if isinstance(v, dict) else v

        return {f.name: p(getattr(self, f.name)) for f in fields(self)}


class _V:
    def is_(self, v: Any, cls: type[_T], n: str) -> _T:
        if not isinstance(v, cls):
            raise CodedValueError(f"{n} must be a {cls.__name__}", code="invalid_arguments")
        return v

    def in_(self, v: Any, ok: frozenset[str], n: str) -> str:
        if not isinstance(v, str) or v not in ok:
            raise CodedValueError(f"unsupported {n} {v!r}", code="invalid_arguments")
        return v

    def int_(self, v: Any, n: str, lo: int = 0) -> int:
        if isinstance(v, bool) or not isinstance(v, int) or v < lo:
            raise CodedValueError(f"{n} must be an int >= {lo}", code="invalid_arguments")
        return v

    def ints(self, lo: int, *vals: Any) -> None:
        _ = [self.int_(v, "value", lo) for v in vals]

    def flt(self, v: Any, n: str, lo: float = 0.0, strict: bool = False) -> float:
        _req(not isinstance(v, bool) and isinstance(v, (int, float)), f"{n}: number")
        try:
            num = float(v)
        except OverflowError as exc:
            raise CodedValueError(f"{n} overflows float", code="invalid_arguments") from exc
        _req(math.isfinite(num) and (num > lo if strict else num >= lo), f"{n} out of range")
        return num

    def win(self, obj: Any, sf: str, ef: str) -> None:
        object.__setattr__(obj, sf, s := self.flt(getattr(obj, sf), sf))
        object.__setattr__(obj, ef, self.flt(getattr(obj, ef), ef, s, True))

    def s(self, v: Any, n: str, mode: str = "req") -> str:
        if not isinstance(v, str) or _CTRL_RE.search(v) or (mode != "any" and not v.strip()):
            raise CodedValueError(f"{n}: invalid string", code="invalid_arguments")
        _req(mode != "sha" or bool(_SHA_RE.fullmatch(v)), f"{n}: invalid sha256")
        if mode == "rel":
            bad = any(seg in {".", ".."} or ":" in seg for seg in v.split("/"))
            _req(bool(_REL_RE.fullmatch(v)) and v == v.strip() and not bad, f"{n}: bad path")
        if mode == "enc":
            t = v.strip()
            _req(not any(c.isspace() for c in t) and not any(x in t.lower() for x in _GPL_SUBS), n)
            return t
        return v

    def seq(self, v: Any, cls: type[_T], n: str, empty: bool = False) -> tuple[_T, ...]:
        if isinstance(v, (str, bytes, bytearray)) or not isinstance(v, Sequence):
            raise CodedValueError(f"{n}: seq", code="invalid_arguments")
        items = tuple(v)
        _req((empty or bool(items)) and all(isinstance(x, cls) for x in items), f"{n}: invalid")
        return items

    def cache(self, m: Mapping[str, str] | None, n: str) -> dict[str, str]:
        if m is None:
            return {}
        if not isinstance(m, Mapping):
            raise CodedValueError(f"{n} must be a mapping", code="invalid_arguments")
        return {self.s(k, n, "sha"): self.s(v, n, "rel") for k, v in m.items()}

    def fits(self, enc: EncoderCandidate, px: int) -> bool:
        lim = _vp.OPENH264_MAX_PIXELS if enc.tier == "openh264" else enc.max_pixels
        return lim is None or px <= (lim if enc.max_pixels is None else min(lim, enc.max_pixels))

    def probe(self, probe: Any, n: str) -> tuple[VideoEncoderProbe, str | None, set[str]]:
        p = self.is_(probe, VideoEncoderProbe, n)
        self.in_(p.tier, _PROBE_TIERS, f"{n}.tier")
        penc = self.s(p.encoder, f"{n}.encoder", "enc") if p.encoder is not None else None
        raw = self.seq(p.candidates_listed, str, f"{n}.candidates_listed", True)
        return p, penc, {self.s(x, n, "enc").lower() for x in raw}

    def job_state(self, j: VideoExportJobState) -> None:
        self.s(j.job_id, "job_id")
        n, lad = len(t := self.chunks(j.chunks)), self.seq(j.encoder_ladder, EncoderCandidate, "l")
        _req(self.in_(j.preset_id, _PRESETS, "preset_id") == t[0].preset_id, "preset mismatch")
        _req(self.int_(j.active_tier_index, "active_tier_index") < len(lad), "tier OOB")
        self.in_(j.phase, _PHASES, "phase")
        art: set[int] = set()
        for seq_v, sha in ((j.completed_artifacts, True), (j.chunk_artifacts, False)):
            ks: set[Any] = set()
            for pair in (its := self.seq(seq_v, tuple, "artifacts", True)):
                _req(len(pair) == 2 and bool(self.s(pair[1], "art", "rel")), "artifacts: pair")
                if sha:
                    ks.add(self.s(pair[0], "art", "sha"))
                else:
                    _req((idx := self.int_(pair[0], "art")) < n, "artifacts: OOB")
                    ks.add(idx)
            _req(len(ks) == len(its), "artifacts: dup")
            art = art if sha else ks
        ivs = (j.cached_chunk_indices, j.rendered_chunk_indices, j.pending_chunk_indices)
        c, r, p = ({self.int_(x, "i") for x in self.seq(iv, int, "idx", True)} for iv in ivs)
        _req(len(c | r | p) == sum(len(iv) for iv in ivs) and all(x < n for x in c | r | p), "idx")
        _req(j.phase == "planning" or ((c | r | p) == set(range(n)) and art == (c | r)), "part")
        _req(j.phase not in {"muxing_master", "completed"} or not p, "pending in mux/done")
        self.seq(j.tier_failures, TierFailureRecord, "tier_failures", True)
        self.is_(j.invalidated_for_codec_change, bool, "invalidated_for_codec_change")
        self.s(j.cache_dir_rel, "cache_dir_rel", "rel")
        _ = j.error_message is not None and self.s(j.error_message, "error_message")

    def chunks(self, chunks: Sequence[ExportChunkSpec]) -> tuple[ExportChunkSpec, ...]:
        typed = self.seq(chunks, ExportChunkSpec, "chunks")
        ref = (typed[0].preset_id, typed[0].width, typed[0].height, typed[0].fps)
        for i, c in enumerate(typed):
            cont = i == 0 or math.isclose(c.start_sec, typed[i - 1].end_sec, abs_tol=1e-6)
            _req(c.index == i and cont and (c.preset_id, c.width, c.height, c.fps) == ref, f"c{i}")
        return typed

    def pending(self, state: Any, idx_raw: int) -> tuple[VideoExportJobState, int]:
        job = self.is_(state, VideoExportJobState, "state")
        _req(job.phase == "rendering_chunks", f"invalid phase {job.phase!r}", "invalid_state")
        _req((idx := self.int_(idx_raw, "chunk_index")) < len(job.chunks), f"chunk {idx} OOB")
        _req(idx in job.pending_chunk_indices, f"chunk {idx} is not pending", "invalid_state")
        return job, idx

    def sync(
        self, j: VideoExportJobState, enc: EncoderCandidate, cache: dict[str, str], full: bool
    ) -> VideoExportJobState:
        _req(not full or self.fits(enc, j.chunks[0].width * j.chunks[0].height), "pixel limit")
        comp, am = dict(j.completed_artifacts), {} if full else dict(j.chunk_artifacts)
        cs, pend = set() if full else set(j.cached_chunk_indices), []
        for idx in range(len(j.chunks)) if full else j.pending_chunk_indices:
            if (hit := cache.get(h := compute_chunk_subplan_hash(j.chunks[idx], enc))) is not None:
                comp[h] = am[idx] = hit
                cs.add(idx)
            else:
                pend.append(idx)
        u: dict[str, Any] = {"phase": "muxing_master" if not pend else "rendering_chunks"}
        u.update(completed_artifacts=tuple(sorted(comp.items())), error_message=None)
        u.update(chunk_artifacts=tuple(sorted(am.items())), cached_chunk_indices=tuple(sorted(cs)))
        u.update(rendered_chunk_indices=() if full else j.rendered_chunk_indices)
        return replace(j, pending_chunk_indices=tuple(pend), **u)


_v = _V()


@dataclass(frozen=True)
class ChunkShotSpan(_DictMixin):
    source_id: str
    source_start_sec: float
    source_end_sec: float
    camera_id: str
    layout: str = "single"
    crop_key: str = ""

    def __post_init__(self) -> None:
        _ = [_v.s(v, "field") for v in (self.source_id, self.camera_id, self.layout)]
        _v.s(self.crop_key, "crop_key", "any")
        _v.win(self, "source_start_sec", "source_end_sec")


@dataclass(frozen=True)
class ChunkOverlaySpec(_DictMixin):
    overlay_id: str
    kind: str
    rel_start_sec: float
    rel_end_sec: float
    content_digest: str

    def __post_init__(self) -> None:
        _ = [_v.s(v, "field") for v in (self.overlay_id, self.kind, self.content_digest)]
        _v.win(self, "rel_start_sec", "rel_end_sec")


@dataclass(frozen=True)
class ExportChunkSpec(_DictMixin):
    index: int
    start_sec: float
    end_sec: float
    frame_count: int
    shot_spans: tuple[ChunkShotSpan, ...]
    overlays: tuple[ChunkOverlaySpec, ...] = ()
    captions_digest: str = ""
    preset_id: _vp.PresetId = "youtube_1080p"
    width: int = 1920
    height: int = 1080
    fps: _vp.FrameRate = _DEFAULT_FPS

    def __post_init__(self) -> None:
        _v.int_(self.index, "index")
        _v.ints(1, self.frame_count, self.width, self.height)
        _v.win(self, "start_sec", "end_sec")
        spans = _v.seq(self.shot_spans, ChunkShotSpan, "shot_spans")
        ovs = _v.seq(self.overlays, ChunkOverlaySpec, "overlays", True)
        _v.s(self.captions_digest, "captions_digest", "any")
        pid = _vp.get_export_preset(_v.in_(self.preset_id, _PRESETS, "preset_id")).id
        _req(not (isinstance(self.fps, tuple) and any(isinstance(x, bool) for x in self.fps)), "f")
        try:
            rate = _vp.parse_frame_rate(self.fps)
        except (CodedValueError, TypeError, ValueError) as exc:
            raise CodedValueError(str(exc), code="invalid_arguments") from exc
        _v.ints(1, rate.num, rate.den)
        for k, v in (("shot_spans", spans), ("overlays", ovs), ("preset_id", pid), ("fps", rate)):
            object.__setattr__(self, k, v)


@dataclass(frozen=True)
class EncoderCandidate(_DictMixin):
    tier: Literal["hw", "openh264"]
    codec: _vp.VideoCodec
    encoder_name: str
    max_pixels: int | None = None

    def __post_init__(self) -> None:
        _v.in_(self.tier, _TIERS, "tier")
        _v.in_(self.codec, _CODECS, "codec")
        _req(self.tier != "openh264" or self.codec == "h264", "openh264 supports only h264")
        if self.max_pixels is not None:
            _v.int_(self.max_pixels, "max_pixels", 1)
        object.__setattr__(self, "encoder_name", _v.s(self.encoder_name, "encoder_name", "enc"))


@dataclass(frozen=True)
class IncrementalChunkEntry(_DictMixin):
    index: int
    start_sec: float
    end_sec: float
    frame_count: int
    chunk_hash: str
    cache_hit: bool
    artifact_relpath: str

    def __post_init__(self) -> None:
        _v.int_(self.index, "index")
        _v.int_(self.frame_count, "frame_count", 1)
        _v.win(self, "start_sec", "end_sec")
        _v.s(self.chunk_hash, "chunk_hash", "sha")
        _v.is_(self.cache_hit, bool, "cache_hit")
        _v.s(self.artifact_relpath, "artifact_relpath", "rel")


@dataclass(frozen=True)
class IncrementalRenderPlan(_DictMixin):
    preset_id: _vp.PresetId
    encoder: EncoderCandidate
    entries: tuple[IncrementalChunkEntry, ...]
    cache_hits: tuple[IncrementalChunkEntry, ...]
    chunks_to_render: tuple[IncrementalChunkEntry, ...]


# Raise this when the same plan renders to different frames, so cached chunks are made again.
_CHUNK_RENDER_REV = "v2"


def compute_chunk_subplan_hash(chunk: ExportChunkSpec, encoder: EncoderCandidate) -> str:
    c, enc = _v.is_(chunk, ExportChunkSpec, "chunk"), _v.is_(encoder, EncoderCandidate, "encoder")
    keys = ("preset_id", "width", "height", "frame_count", "captions_digest")
    pl: dict[str, Any] = {k: getattr(c, k) for k in keys}
    pl["version"], pl["fps"] = _CHUNK_RENDER_REV, {"num": c.fps.num, "den": c.fps.den}
    pl["codec"], pl["encoder_tier"], pl["encoder_name"] = enc.codec, enc.tier, enc.encoder_name
    pl["shot_spans"] = [s.to_dict() for s in c.shot_spans]
    pl["overlays"] = [o.to_dict() for o in c.overlays]
    raw = json.dumps(pl, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(raw).hexdigest()


def plan_incremental_chunk_render(
    chunks: Sequence[ExportChunkSpec],
    encoder: EncoderCandidate,
    cached_artifacts: Mapping[str, str] | None = None,
    *,
    cache_dir_rel: str = "cache/video_chunks",
) -> IncrementalRenderPlan:
    typed, enc = _v.chunks(chunks), _v.is_(encoder, EncoderCandidate, "encoder")
    _req(_v.fits(enc, typed[0].width * typed[0].height), f"{enc.encoder_name!r} pixel limit")
    sdir, cache = _v.s(cache_dir_rel, "cache_dir_rel", "rel"), _v.cache(cached_artifacts, "cache")
    ic, es = IncrementalChunkEntry, []
    for c in typed:
        h = compute_chunk_subplan_hash(c, enc)
        rel = cache.get(h) or f"{sdir}/{h}.mp4"
        es.append(ic(c.index, c.start_sec, c.end_sec, c.frame_count, h, h in cache, rel))
    hits, todo = tuple(e for e in es if e.cache_hit), tuple(e for e in es if not e.cache_hit)
    return IncrementalRenderPlan(typed[0].preset_id, enc, tuple(es), hits, todo)


def apply_timeline_cut_to_chunks(
    chunks: Sequence[ExportChunkSpec], cut_start_sec: float, cut_end_sec: float
) -> tuple[ExportChunkSpec, ...]:
    typed = _v.chunks(chunks)
    cs = _v.flt(cut_start_sec, "cut_start_sec")
    ce = _v.flt(cut_end_sec, "cut_end_sec", cs, True)
    _req(cs >= typed[0].start_sec and ce <= typed[-1].end_sec, "cut outside timeline bounds")
    cursor, res = typed[0].start_sec, list[ExportChunkSpec]()
    for c in typed:
        if c.end_sec <= cs + 1e-9 or c.start_sec >= ce - 1e-9:
            ne = round(cursor + (c.end_sec - c.start_sec), 9)
            res.append(replace(c, index=len(res), start_sec=round(cursor, 9), end_sec=ne))
            cursor = ne
            continue
        lo, hi = max(cs, c.start_sec) - c.start_sec, min(ce, c.end_sec) - c.start_sec
        if (rem := (c.end_sec - c.start_sec) - (cin := hi - lo)) <= 1e-9:
            continue
        spans, cur = list[ChunkShotSpan](), 0.0
        for s in c.shot_spans:
            ss, t0, cur = s.source_start_sec, cur, cur + s.source_end_sec - s.source_start_sec
            if cur <= lo + 1e-9 or t0 >= hi - 1e-9:
                spans.append(s)
            else:
                if lo > t0 + 1e-9:
                    spans.append(replace(s, source_end_sec=round(ss + lo - t0, 9)))
                if cur > hi + 1e-9:
                    spans.append(replace(s, source_start_sec=round(ss + hi - t0, 9)))
        if not spans:
            continue
        ovs = list[ChunkOverlaySpec]()
        for ov in c.overlays:
            a, b = ov.rel_start_sec, ov.rel_end_sec
            if b <= lo + 1e-9:
                ovs.append(ov)
            elif a >= hi - 1e-9:
                s0, e0 = max(0.0, round(a - cin, 9)), round(b - cin, 9)
                ovs.append(replace(ov, rel_start_sec=s0, rel_end_sec=e0))
            else:
                o0 = min(a, lo)
                if (o1 := round(o0 + max(0.0, lo - a) + max(0.0, b - hi), 9)) > o0 + 1e-9:
                    ovs.append(replace(ov, rel_start_sec=round(o0, 9), rel_end_sec=o1))
        ns, ne = round(cursor, 9), round(cursor + rem, 9)
        cursor = ne
        nf = max(1, round(Fraction(str(round(rem, 9))) * c.fps.fraction))
        cap = hashlib.sha256(f"{c.captions_digest}\0cut:{lo:.6f}-{hi:.6f}".encode()).hexdigest()
        t = replace(c, index=len(res), start_sec=ns, end_sec=ne, frame_count=nf)
        res.append(replace(t, shot_spans=tuple(spans), overlays=tuple(ovs), captions_digest=cap))
    return tuple(res)


@dataclass(frozen=True)
class TierFailureRecord(_DictMixin):
    tier_index: int
    encoder_name: str
    codec: _vp.VideoCodec
    chunk_index: int
    reason: str

    def __post_init__(self) -> None:
        _v.ints(0, self.tier_index, self.chunk_index)
        _v.in_(self.codec, _CODECS, "codec")
        _v.s(self.reason, "reason")
        object.__setattr__(self, "encoder_name", _v.s(self.encoder_name, "encoder_name", "enc"))


@dataclass(frozen=True)
class ExportProgressSnapshot(_DictMixin):
    phase: ExportPhase
    total_chunks: int
    completed_chunks: int
    cached_chunks: int
    rendered_chunks: int
    pending_chunks: int
    fraction: float
    active_encoder: str
    active_tier: Literal["hw", "openh264"]


@dataclass(frozen=True)
class VideoExportJobState(_DictMixin):
    job_id: str
    preset_id: _vp.PresetId
    chunks: tuple[ExportChunkSpec, ...]
    encoder_ladder: tuple[EncoderCandidate, ...]
    active_tier_index: int
    phase: ExportPhase
    completed_artifacts: tuple[tuple[str, str], ...]
    chunk_artifacts: tuple[tuple[int, str], ...]
    cached_chunk_indices: tuple[int, ...]
    rendered_chunk_indices: tuple[int, ...]
    pending_chunk_indices: tuple[int, ...]
    tier_failures: tuple[TierFailureRecord, ...] = ()
    invalidated_for_codec_change: bool = False
    cache_dir_rel: str = "cache/video_chunks"
    error_message: str | None = None

    def __post_init__(self) -> None:
        _v.job_state(self)

    def to_dict(self) -> dict[str, Any]:
        d = super().to_dict()
        d["completed_artifacts"] = dict(self.completed_artifacts)
        d["chunk_artifacts"] = {str(k): v for k, v in self.chunk_artifacts}
        return d


def build_legal_encoder_ladder(
    probe: VideoEncoderProbe,
    *,
    preferred_codec: _vp.VideoCodec = "h264",
    allow_hevc_hardware: bool = False,
    hevc_legal_cleared: bool = False,
    hevc_encoder: str | None = None,
    width: int = 1920,
    height: int = 1080,
) -> tuple[EncoderCandidate, ...]:
    p, penc, listed = _v.probe(probe, "probe")
    _v.in_(preferred_codec, _CODECS, "preferred_codec")
    _v.is_(allow_hevc_hardware, bool, "hw"), _v.is_(hevc_legal_cleared, bool, "legal")
    _v.ints(1, width, height)
    harg = _v.s(hevc_encoder, "hevc_encoder", "enc") if hevc_encoder is not None else None
    lad: list[EncoderCandidate] = []
    if p.tier == "hw":
        if penc is None:
            raise CodedValueError("probe with tier='hw' requires encoder", code="invalid_arguments")
        if preferred_codec == "hevc" and allow_hevc_hardware and hevc_legal_cleared:
            hname = harg or (f"hevc_{penc[5:]}" if penc.startswith("h264_") else "")
            _req(bool(hname), "hevc_encoder required when probe.encoder is not h264_*")
            lad.append(EncoderCandidate("hw", "hevc", hname))
        lad.append(EncoderCandidate("hw", "h264", penc))
    ok_sw = p.tier == "openh264" or (p.tier == "hw" and "libopenh264" in listed)
    if width * height <= _vp.OPENH264_MAX_PIXELS and ok_sw:
        sw = penc if p.tier == "openh264" and penc is not None else "libopenh264"
        lad.append(EncoderCandidate("openh264", "h264", sw, _vp.OPENH264_MAX_PIXELS))
    return tuple(lad)


def create_export_job(
    job_id: str,
    chunks: Sequence[ExportChunkSpec],
    encoder_ladder: Sequence[EncoderCandidate],
    cached_artifacts: Mapping[str, str] | None = None,
    *,
    cache_dir_rel: str = "cache/video_chunks",
) -> VideoExportJobState:
    typed, lad = _v.chunks(chunks), _v.seq(encoder_ladder, EncoderCandidate, "encoder_ladder")
    sd, e, pid = cache_dir_rel, (), typed[0].preset_id
    j = VideoExportJobState(job_id, pid, typed, lad, 0, "planning", e, e, e, e, e, cache_dir_rel=sd)
    return _v.sync(j, lad[0], _v.cache(cached_artifacts, "cached_artifacts"), True)


def advance_chunk_complete(
    state: VideoExportJobState, chunk_index: int, artifact_relpath: str
) -> VideoExportJobState:
    job, idx = _v.pending(state, chunk_index)
    rel = _v.s(artifact_relpath, "artifact_relpath", "rel")
    h = compute_chunk_subplan_hash(job.chunks[idx], job.encoder_ladder[job.active_tier_index])
    pend = tuple(i for i in job.pending_chunk_indices if i != idx)
    u: dict[str, Any] = {
        "phase": "muxing_master" if not pend else "rendering_chunks",
        "completed_artifacts": tuple(sorted({**dict(job.completed_artifacts), h: rel}.items())),
        "chunk_artifacts": tuple(sorted({**dict(job.chunk_artifacts), idx: rel}.items())),
        "rendered_chunk_indices": tuple(sorted((*job.rendered_chunk_indices, idx))),
    }
    return replace(job, pending_chunk_indices=pend, **u)


def mark_mux_complete(state: VideoExportJobState) -> VideoExportJobState:
    job = _v.is_(state, VideoExportJobState, "state")
    _req(job.phase == "muxing_master" and not job.pending_chunk_indices, "bad mux", "invalid_state")
    return replace(job, phase="completed", error_message=None)


def record_chunk_failure_and_fallback(
    state: VideoExportJobState,
    chunk_index: int,
    reason: str,
    *,
    cached_artifacts: Mapping[str, str] | None = None,
    require_uniform_encoder_for_concat: bool = False,
) -> VideoExportJobState:
    job, idx = _v.pending(state, chunk_index)
    cleaned = _v.s(reason, "reason").strip()
    _v.is_(require_uniform_encoder_for_concat, bool, "require_uniform_encoder_for_concat")
    extra, lad, ti = _v.cache(cached_artifacts, "cache"), job.encoder_ladder, job.active_tier_index
    prev, px = lad[ti], job.chunks[0].width * job.chunks[0].height
    fails = (*job.tier_failures, TierFailureRecord(ti, prev.encoder_name, prev.codec, idx, cleaned))
    if (nxt := next((i for i in range(ti + 1, len(lad)) if _v.fits(lad[i], px)), None)) is None:
        msg = f"All video encoder tiers exhausted at chunk {idx}: {cleaned}"
        return replace(job, phase="failed", tier_failures=fails, error_message=msg)
    nenc, cchg = lad[nxt], lad[nxt].codec != prev.codec
    j2 = replace(job, active_tier_index=nxt, tier_failures=fails, invalidated_for_codec_change=cchg)
    merged = {**dict(job.completed_artifacts), **extra}
    return _v.sync(j2, nenc, merged, cchg or require_uniform_encoder_for_concat)


def cancel_export_job(state: VideoExportJobState) -> VideoExportJobState:
    job = _v.is_(state, VideoExportJobState, "state")
    _req(job.phase in _CANC, f"cannot cancel in phase {job.phase!r}", "invalid_state")
    return replace(job, phase="cancelled")


def resume_export_job(
    state: VideoExportJobState, *, cached_artifacts: Mapping[str, str] | None = None
) -> VideoExportJobState:
    job = _v.is_(state, VideoExportJobState, "state")
    _req(job.phase == "cancelled", f"cannot resume in phase {job.phase!r}", "invalid_state")
    merged = {**dict(job.completed_artifacts), **_v.cache(cached_artifacts, "cached_artifacts")}
    return _v.sync(job, job.encoder_ladder[job.active_tier_index], merged, False)


def export_job_progress(state: VideoExportJobState) -> ExportProgressSnapshot:
    job = _v.is_(state, VideoExportJobState, "state")
    c, r = len(job.cached_chunk_indices), len(job.rendered_chunk_indices)
    p, tot, done = len(job.pending_chunk_indices), len(job.chunks), c + r
    frac = {"completed": 1.0, "muxing_master": 0.95}.get(job.phase, 0.95 * done / tot)
    enc = job.encoder_ladder[job.active_tier_index]
    return ExportProgressSnapshot(job.phase, tot, done, c, r, p, frac, enc.encoder_name, enc.tier)


@dataclass(frozen=True)
class IosChunkExportPolicy(_DictMixin):
    mode: Literal["in_process_single_chunk", "queue_to_host"]
    max_concurrent_chunks: int
    use_bg_continued_processing: bool
    required_memory_bytes: int
    available_memory_bytes: int
    reason: Literal["ok", "no_videotoolbox", "insufficient_ios_memory"]


def evaluate_ios_chunk_export_policy(
    *,
    available_memory_bytes: int,
    width: int,
    height: int,
    has_videotoolbox: bool,
    ios_26_continued_processing_available: bool = False,
) -> IosChunkExportPolicy:
    avail, pol = _v.int_(available_memory_bytes, "available_memory_bytes"), IosChunkExportPolicy
    _v.ints(1, width, height)
    vt = _v.is_(has_videotoolbox, bool, "has_videotoolbox")
    bg = _v.is_(ios_26_continued_processing_available, bool, "ios_26_continued_processing")
    tiers = (IOS_MIN_MEMORY_720P_BYTES, IOS_MIN_MEMORY_1080P_BYTES, IOS_MIN_MEMORY_4K_BYTES)
    req = tiers[(width * height > 1280 * 720) + (width * height > _vp.OPENH264_MAX_PIXELS)]
    if not vt:
        return pol("queue_to_host", 0, False, req, avail, "no_videotoolbox")
    if avail < req:
        return pol("queue_to_host", 0, False, req, avail, "insufficient_ios_memory")
    return pol("in_process_single_chunk", 1, bg, req, avail, "ok")


@dataclass(frozen=True)
class SocialClipExportPlan(_DictMixin):
    clip_id: str
    video_relpath: str
    sidecar_relpath: str
    sidecar: dict[str, Any]


def plan_social_clip_export(
    *,
    clip_id: str,
    preset_id: _vp.PresetId,
    duration_sec: float,
    master_audio_sha256: str,
    subplan_hash: str,
    encoder: EncoderCandidate,
    captions_format: Literal["none", "burned_in", "srt", "vtt"] = "none",
) -> SocialClipExportPlan:
    _req(isinstance(clip_id, str) and bool(_CLIP_RE.fullmatch(clip_id)), "invalid clip_id")
    preset = _vp.get_export_preset(_v.in_(preset_id, _PRESETS, "preset_id"))
    dur, enc = _v.flt(duration_sec, "duration", 0.0, True), _v.is_(encoder, EncoderCandidate, "enc")
    asha, psha = _v.s(master_audio_sha256, "audio", "sha"), _v.s(subplan_hash, "subplan", "sha")
    _req(_v.fits(enc, preset.width * preset.height), f"encoder {enc.encoder_name!r} pixel limit")
    _v.in_(captions_format, _CAPTIONS, "captions_format")
    vrel, srel = f"export/clips/{clip_id}.mp4", f"export/clips/{clip_id}.json"
    sc: dict[str, Any] = {k: getattr(preset, k) for k in ("aspect", "width", "height")}
    sc.update(schema_version=1, clip_id=clip_id, video_relpath=vrel, preset_id=preset.id)
    sc.update(duration_sec=dur, master_audio_sha256=asha, subplan_hash=psha)
    sc.update(encoder=enc.to_dict(), captions_format=captions_format)
    return SocialClipExportPlan(clip_id, vrel, srel, sc)


@dataclass(frozen=True)
class DeliverReadinessRow(_DictMixin):
    status: DeliverReadinessStatus
    blockers: tuple[str, ...]
    warnings: tuple[str, ...]
    estimated_output_bytes: int
    required_disk_bytes: int
    available_disk_bytes: int
    encoder_tier: EncoderTier


def evaluate_video_deliver_readiness(
    *,
    master_audio_present: bool,
    encoder_probe: VideoEncoderProbe,
    unsynced_cameras: int,
    missing_media_count: int,
    available_disk_bytes: int,
    estimated_output_bytes: int,
    estimated_cache_bytes: int = 0,
    disk_headroom_multiplier: float = 1.2,
) -> DeliverReadinessRow:
    has_audio, (p, _, _) = _v.is_(master_audio_present, bool, "a"), _v.probe(encoder_probe, "p")
    u, m, av = unsynced_cameras, missing_media_count, available_disk_bytes
    ob, cb = estimated_output_bytes, estimated_cache_bytes
    _v.ints(0, u, m, av, ob, cb)
    base_req = ob + cb
    req = math.ceil(Fraction(base_req) * Fraction(str(_v.flt(disk_headroom_multiplier, "m", 1.0))))
    bp = (
        (not has_audio, "The episode has no audible track to mix."),
        (p.tier == "none" or not p.encoder, "No compatible video encoder available."),
        (u > 0, f"{u} active program camera angle(s) are not yet time-synced."),
        (m > 0, f"{m} camera file(s) missing, offline or changed since the import."),
        (av < ob, f"Not enough free disk space. Free about {size_text(max(ob - av, 10**6))} more."),
    )
    wp = (
        (p.tier == "openh264", "OpenH264 software encoding is slower and limited to 1080p."),
        (
            ob <= av < req,
            f"Little free disk space: this may need {size_text(req)}, and {size_text(av)} is free.",
        ),
    )
    b, w = tuple(msg for ok, msg in bp if ok), tuple(msg for ok, msg in wp if ok)
    st: DeliverReadinessStatus = "blocked" if b else ("warning" if w else "ready")
    return DeliverReadinessRow(st, b, w, ob, req, av, p.tier)
