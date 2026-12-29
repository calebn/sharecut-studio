"""Speaker profile/score types, embedding backends, and pure scoring helpers."""

from __future__ import annotations

import glob
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol, runtime_checkable

import numpy as np

from podcast_mcp.models import EpisodeProject
from podcast_mcp.project.transcript_context import SpeakerIdConfig
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.model_missing import ModelMissing

log = logging.getLogger(__name__)


@dataclass
class SpeakerProfile:
    speaker_id: str
    track_id: str
    embedding: list[float]
    enrollment_sec: float
    stem_hash: str
    confidence: float = 1.0
    home_track_id: str | None = None
    source_start: float | None = None
    source_end: float | None = None
    audio_source: str | None = None
    stem_content: str | None = None
    source_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "speaker_id": self.speaker_id,
            "track_id": self.track_id,
            "embedding": self.embedding,
            "enrollment_sec": self.enrollment_sec,
            "stem_hash": self.stem_hash,
            "confidence": self.confidence,
            "home_track_id": self.home_track_id,
            "source_start": self.source_start,
            "source_end": self.source_end,
        }
        if self.audio_source is not None:
            out["audio_source"] = self.audio_source
        if self.stem_content is not None:
            out["stem_content"] = self.stem_content
        if self.source_id is not None:
            out["source_id"] = self.source_id
        return out

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> SpeakerProfile:
        track_id = str(data["track_id"])
        return cls(
            speaker_id=str(data.get("speaker_id", track_id)),
            track_id=track_id,
            embedding=[float(x) for x in data["embedding"]],
            enrollment_sec=float(data.get("enrollment_sec", 0)),
            stem_hash=str(data.get("stem_hash", "")),
            confidence=float(data.get("confidence", 1.0)),
            home_track_id=(
                str(data["home_track_id"]) if data.get("home_track_id") is not None else None
            ),
            source_start=(
                float(data["source_start"]) if data.get("source_start") is not None else None
            ),
            source_end=(float(data["source_end"]) if data.get("source_end") is not None else None),
            audio_source=(
                str(data["audio_source"]) if data.get("audio_source") is not None else None
            ),
            stem_content=(
                str(data["stem_content"]) if data.get("stem_content") is not None else None
            ),
            source_id=(str(data["source_id"]) if data.get("source_id") is not None else None),
        )


@dataclass
class WindowScore:
    track_id: str
    start_sec: float
    end_sec: float
    scores: dict[str, float]
    best_track_id: str
    margin: float
    best_identity: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "track_id": self.track_id,
            "start_sec": self.start_sec,
            "end_sec": self.end_sec,
            "scores": self.scores,
            "best_track_id": self.best_track_id,
            "best_identity": self.best_identity,
            "margin": self.margin,
        }


@runtime_checkable
class SpeakerBackend(Protocol):
    def embed(self, samples: np.ndarray, sample_rate: int) -> np.ndarray: ...

    def name(self) -> str: ...


def _cosine_similarity(a: np.ndarray, b: np.ndarray) -> float:
    na = np.linalg.norm(a)
    nb = np.linalg.norm(b)
    if na < 1e-9 or nb < 1e-9:
        return 0.0
    return float(np.dot(a, b) / (na * nb))


MOCK_BACKEND_ENV = "PODCAST_SPEAKER_BACKEND"
"""Set to ``mock`` to let a bare ``resolve_speaker_backend()`` use the development mock."""


SPEAKER_UNAVAILABLE_MESSAGE = (
    "Speaker recognition is switched off on this computer: the development mock is selected "
    f"with {MOCK_BACKEND_ENV}. Unset it to use the real speaker model "
    "(missing models are fetched with Get in Studio or podcast bootstrap)."
)


def _override_unusable(reason: object) -> SpeakerBackendUnavailable:
    return SpeakerBackendUnavailable(
        "The speaker model file set in PODCAST_MCP_SPEAKER_ECAPA_MODEL cannot be used "
        f"({reason}). Point it at a working ONNX file or unset it; downloading will not help."
    )


class SpeakerBackendUnavailable(CodedValueError, ImportError):
    code = "speaker_backend_unavailable"

    def __init__(self, message: str | None = None) -> None:
        super().__init__(message or SPEAKER_UNAVAILABLE_MESSAGE)


class SpeakerModelMissing(ModelMissing, SpeakerBackendUnavailable):
    """The pinned speaker model is not downloaded, so a download would fix it.

    Still an ``ImportError`` and a ``SpeakerBackendUnavailable``, so the callers that treat
    "no backend here" as a skip keep doing so; the HTTP handler sees ``ModelMissing`` first.
    """


def _speaker_model_missing() -> SpeakerModelMissing:
    from podcast_mcp.engines.models.registry import model_record

    return SpeakerModelMissing.from_record(model_record("speaker-ecapa"))


class MockSpeakerBackend:
    """Deterministic pseudo-embeddings from audio hash for CI."""

    def name(self) -> str:
        return "mock"

    def embed(self, samples: np.ndarray, sample_rate: int) -> np.ndarray:
        if samples.size == 0:
            return np.zeros(8, dtype=np.float32)
        chunk = samples[: min(samples.size, sample_rate)]
        vec = np.array(
            [
                float(np.mean(chunk)),
                float(np.std(chunk)),
                float(np.max(np.abs(chunk))),
                float(np.sum(chunk**2)),
                float(chunk.size),
                float(np.median(chunk)),
                float(np.percentile(chunk, 25)),
                float(np.percentile(chunk, 75)),
            ],
            dtype=np.float32,
        )
        return vec


class OnnxEcapaBackend:
    """ECAPA embeddings from the pinned ONNX export; needs onnxruntime, not torch (#1998)."""

    # ORT's session.run is thread-safe and EcapaOnnx._load is locked, so windows may embed
    # concurrently (the export's batch axis is static, so threads are the only lever, #2893).
    concurrent_embed = True

    def __init__(self) -> None:
        from podcast_mcp.engines.models.speaker_ecapa import EcapaOnnx

        self._model = EcapaOnnx()

    def name(self) -> str:
        return "ecapa-onnx"

    def embed(self, samples: np.ndarray, sample_rate: int) -> np.ndarray:
        return self._model.embed(samples)

    def check_loads(self) -> None:
        """Builds the session now, so a file that is not a model fails here, not mid-run."""
        self._model._load()


def profile_home_track(profile: SpeakerProfile) -> str:
    return profile.home_track_id or profile.track_id


def profile_cache_path(project: EpisodeProject, identity_id: str, stem_hash: str) -> Path:
    d = project.artifacts_dir() / "speaker_profiles"
    d.mkdir(parents=True, exist_ok=True)
    safe = identity_id.replace("/", "_")
    return d / f"{safe}_{stem_hash.replace(':', '')}.json"


def _load_profile_files(project: EpisodeProject) -> dict[str, SpeakerProfile]:
    d = project.artifacts_dir() / "speaker_profiles"
    if not d.is_dir():
        return {}
    out: dict[str, SpeakerProfile] = {}
    for f in sorted(d.glob("*.json")):
        data = json.loads(f.read_text(encoding="utf-8"))
        prof = SpeakerProfile.from_dict(data)
        out[prof.speaker_id] = prof
    return out


def _drop_superseded_profiles(current: Path, profile: SpeakerProfile) -> None:
    """Remove cache files left by earlier stem revisions of the same speaker and track.

    Files for the same speaker enrolled from a different track are kept.
    """
    safe = profile.speaker_id.replace("/", "_")
    sibling = re.compile(rf"^{re.escape(safe)}_[0-9a-f]+\.json$")
    for f in current.parent.glob(f"{glob.escape(safe)}_*.json"):
        if f == current or not sibling.match(f.name):
            continue
        try:
            old = SpeakerProfile.from_dict(json.loads(f.read_text(encoding="utf-8")))
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if old.speaker_id == profile.speaker_id and old.track_id == profile.track_id:
            try:
                f.unlink(missing_ok=True)
            except OSError:
                log.warning("could not remove superseded speaker profile %s", f)


def _rank_scores(
    emb: np.ndarray, profiles: dict[str, SpeakerProfile]
) -> tuple[dict[str, float], str, float, str]:
    scores: dict[str, float] = {}
    for sid, prof in profiles.items():
        if len(prof.embedding) != emb.shape[-1]:
            raise CodedValueError(
                f"Speaker profile {sid!r} has {len(prof.embedding)} embedding values but the "
                f"speaker model gives {emb.shape[-1]}. It was enrolled with a different speaker "
                "model: enroll that speaker again.",
                code="speaker_profile_outdated",
            )
        scores[sid] = _cosine_similarity(emb, np.array(prof.embedding, dtype=np.float32))
    ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    best_id, best_score = ranked[0]
    second = ranked[1][1] if len(ranked) > 1 else 0.0
    best_home = profile_home_track(profiles[best_id])
    return scores, best_id, best_score - second, best_home


def classify_track_role(
    ws: WindowScore | None,
    track_id: str,
    cfg: SpeakerIdConfig,
) -> tuple[str, str | None]:
    if ws is None or ws.margin < cfg.min_margin:
        return "uncertain", None
    if ws.best_track_id == track_id:
        return "own", ws.best_identity
    return "bleed", ws.best_identity


class _FirstBleedWindowIndex:
    """Find the first appended overlapping bleed window without a full scan."""

    def __init__(self, hits: list[tuple[float, float, WindowScore]]) -> None:
        self.hits = hits
        self.size = 1 << (max(len(hits), 1) - 1).bit_length()
        self.min_start = [float("inf")] * (2 * self.size)
        self.max_end = [float("-inf")] * (2 * self.size)
        for i, (start, end, _score) in enumerate(hits):
            self.min_start[self.size + i] = start
            self.max_end[self.size + i] = end
        for i in range(self.size - 1, 0, -1):
            self.min_start[i] = min(self.min_start[2 * i], self.min_start[2 * i + 1])
            self.max_end[i] = max(self.max_end[2 * i], self.max_end[2 * i + 1])

    def first(self, start: float, end: float) -> WindowScore | None:
        def visit(node: int) -> WindowScore | None:
            if self.min_start[node] >= end or self.max_end[node] <= start:
                return None
            if node >= self.size:
                return self.hits[node - self.size][2]
            return visit(node * 2) or visit(node * 2 + 1)

        return visit(1)
