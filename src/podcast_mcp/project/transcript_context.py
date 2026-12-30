from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Mapping
from contextlib import AbstractContextManager
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Protocol
from uuid import uuid4

import yaml
from filelock import FileLock
from typing_extensions import TypedDict

from podcast_mcp.config.defaults import BAD_SCALAR, defaults_dir, load_defaults
from podcast_mcp.engines.asr_timing import DEFAULT_MAX_WORD_DURATION_SEC
from podcast_mcp.models import EpisodeProject
from podcast_mcp.models.episode_setup import ContextLeaf
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.dicts import deep_merge
from podcast_mcp.util.file_locks import hold_shared_file_lock
from podcast_mcp.util.hashing import short_digest
from podcast_mcp.util.project_state import transcript_context_lock_path
from podcast_mcp.util.wer import normalize_token

_GLOBAL_DEFAULTS_PATH = defaults_dir() / "transcript_glossary.yaml"

# Primes Whisper's first decode window into a punctuated, cased register. A bare
# comma-joined vocabulary list, or no prompt at all, can decode as an unpunctuated
# run-on for content Whisper finds ambiguous (rambling, filler-heavy speech); with
# condition_on_previous_text on, that first window's style then carries through the
# rest of the file (#769). Always prepended, even with no vocabulary set.
DEFAULT_PROMPT_PRIMER = "Podcast episode transcript."

LEARNED_MATCH_TYPES = ("word", "homophone")

_EPISODE_FILE = "transcript_context.yaml"

VOCABULARY_MAX_ENTRIES = 100
VOCABULARY_MAX_ENTRY_CHARS = 100
GLOSSARY_TEXT_MAX_CHARS = 200


def _truncate_vocabulary(vocabulary: str, limit: int) -> str:
    """``vocabulary`` cut at a comma boundary to fit ``limit`` characters.

    Never a partial term: when even the first term does not fit (or ``limit`` leaves
    no room at all, e.g. a negative budget), the vocabulary is dropped entirely rather
    than cut mid-word (#804).
    """
    if limit <= 0:
        return ""
    if not vocabulary or len(vocabulary) <= limit:
        return vocabulary
    candidate = vocabulary[:limit]
    return candidate.rsplit(",", 1)[0] if "," in candidate else ""


@dataclass(frozen=True)
class ReplacementRule:
    match: str
    replace: str
    match_type: str = "phrase"
    learned: bool = False


@dataclass(frozen=True)
class LearnedReplacement:
    id: str
    match: str
    replace: str
    match_type: str
    added_at: str


@dataclass(frozen=True)
class SkipSpan:
    start_sec: float
    end_sec: float
    reason: str | None = None


@dataclass(frozen=True)
class CrossTrackConfig:
    min_overlap_sec: float = 0.2
    min_similarity: float = 0.55
    confidence_margin: float = 0.15
    # Substring floor only when both tokens are similar in length (avoids "i" in "talking").
    min_substring_len_ratio: float = 0.6
    # Skip rewrite when one word is far longer than the other (ASR stretch junk).
    max_duration_ratio: float = 4.0
    max_word_duration_sec: float = DEFAULT_MAX_WORD_DURATION_SEC
    min_overlap_of_both_frac: float = 0.5


@dataclass(frozen=True)
class SpeakerIdConfig:
    mode: str = "never"
    bleed_word_threshold: int = 50
    bleed_ratio_threshold: float = 0.02
    min_enrollment_sec: float = 30.0
    min_window_sec: float = 0.3
    min_margin: float = 0.15
    min_enrollment_confidence: float = 0.6
    auto_suppress: bool = False
    sample_rate: int = 16000
    expected_speaker_count: int | None = None
    speaker_count_source: str | None = None
    max_speaker_gap_sec: float = 0.55
    gate_window_sec: float = 0.75
    gate_hop_sec: float = 0.25


@dataclass(frozen=True)
class TranscriptionVocabulary:
    initial_prompt: str | None
    revision: str | None


@dataclass
class TranscriptContext:
    show_title: str | None = None
    languages: list[str] = field(default_factory=lambda: ["en"])
    terms: list[str] = field(default_factory=list)
    guest_names: list[str] = field(default_factory=list)
    vocabulary_revision: str | None = None
    replacements: list[ReplacementRule] = field(default_factory=list)
    learned_replacements: list[LearnedReplacement] = field(default_factory=list)
    preserve_tokens: list[str] = field(default_factory=list)
    skip_spans: list[SkipSpan] = field(default_factory=list)
    filler_tokens: list[str] = field(default_factory=list)
    cross_track: CrossTrackConfig = field(default_factory=CrossTrackConfig)
    transcribe: dict[str, Any] = field(default_factory=dict)
    speaker_id: SpeakerIdConfig = field(default_factory=SpeakerIdConfig)
    garble_patterns: list[str] = field(default_factory=list)

    def learned_is_active(self, row: LearnedReplacement) -> bool:
        key = replacement_match_key(row.match)
        if any(replacement_match_key(r.match) == key for r in self.replacements):
            return False
        replace_key = replacement_match_key(row.replace)
        return not any(clashes(key, replace_key, h) for h in self.replacements)

    def glossary_rules(self) -> list[ReplacementRule]:
        learned = [
            ReplacementRule(row.match, row.replace, row.match_type, learned=True)
            for row in self.learned_replacements
            if self.learned_is_active(row)
        ]
        return sorted(
            [*self.replacements, *learned], key=lambda r: len(r.match.split()), reverse=True
        )

    def transcription_vocabulary(self) -> TranscriptionVocabulary:
        return TranscriptionVocabulary(self.initial_prompt_text(), self.vocabulary_revision)

    def initial_prompt_enabled(self) -> bool:
        return bool((self.transcribe or {}).get("initial_prompt", True))

    def initial_prompt_limit(self, *, max_chars: int = 400) -> int:
        return int((self.transcribe or {}).get("initial_prompt_max_chars", max_chars))

    def full_prompt_text(self) -> str:
        """Untruncated vocabulary: show title, terms, guest names; stripped, deduped, comma-joined."""
        parts = [self.show_title or "", *self.terms, *self.guest_names]
        return ", ".join(dict.fromkeys(p.strip() for p in parts if p.strip()))

    def primed_prompt_text(self) -> str:
        """Untruncated Whisper prompt: the punctuation primer, then any vocabulary."""
        vocabulary = self.full_prompt_text()
        if not vocabulary:
            return DEFAULT_PROMPT_PRIMER
        return f"{DEFAULT_PROMPT_PRIMER} {vocabulary}"

    def _fit_prompt(self, *, max_chars: int) -> tuple[str, bool]:
        """The prompt to send within ``max_chars``, and whether vocabulary was cut to fit it.

        The primer is never split mid-word: when it alone is longer than the budget,
        vocabulary is sent by itself (truncated to fit) instead of a partial primer
        sentence. Otherwise vocabulary is truncated at a comma boundary to leave the
        full primer intact, and dropped entirely if none of it fits alongside the primer
        (including when there is no room left for it at all, #804).
        """
        vocabulary = self.full_prompt_text()
        primer = DEFAULT_PROMPT_PRIMER
        if len(primer) > max_chars:
            fitted = _truncate_vocabulary(vocabulary, max_chars)
            return fitted, fitted != vocabulary
        room = max_chars - len(primer) - (1 if vocabulary else 0)
        fitted_vocabulary = _truncate_vocabulary(vocabulary, room)
        text = f"{primer} {fitted_vocabulary}" if fitted_vocabulary else primer
        return text, fitted_vocabulary != vocabulary

    def initial_prompt_text(self, *, max_chars: int = 400) -> str | None:
        if not self.initial_prompt_enabled():
            return None
        text, _truncated = self._fit_prompt(
            max_chars=self.initial_prompt_limit(max_chars=max_chars)
        )
        return text or None

    def initial_prompt_vocabulary_truncated(self, *, max_chars: int = 400) -> bool:
        """True when ``initial_prompt_text`` had to cut saved vocabulary to fit the budget."""
        if not self.initial_prompt_enabled():
            return False
        _text, truncated = self._fit_prompt(
            max_chars=self.initial_prompt_limit(max_chars=max_chars)
        )
        return truncated

    def context_path(self, workspace: Path) -> Path:
        return workspace / "transcript_context.yaml"

    def save(self, workspace: Path, *, defaults: Mapping[str, Any] | None = None) -> Path:
        """Atomically replace transcript_context.yaml under ``context_lock`` (re-entrant)."""
        path = self.context_path(workspace)
        lower = context_to_dict(context_from_dict(_lower_layers(workspace, defaults)))
        episode = _episode_diff(dict(context_to_dict(self)), dict(lower))
        text = yaml.safe_dump(episode, sort_keys=False)
        with context_lock(workspace):
            write_text_atomic(path, text)
        return path


CONTEXT_LOCK_TIMEOUT_SEC = 10.0


def context_lock(workspace: Path) -> AbstractContextManager[FileLock]:
    """Writer lock for ``transcript_context.yaml`` at ``artifacts/transcript_context.yaml.lock``.

    One FileLock instance per workspace (``util.file_locks.shared_file_lock``), acquired with
    this call's own ``CONTEXT_LOCK_TIMEOUT_SEC`` (``util.file_locks.hold_shared_file_lock``),
    so ``TranscriptContext.save`` can re-enter it while a service holds it across
    load-modify-save. Raises ``filelock.Timeout`` after ``CONTEXT_LOCK_TIMEOUT_SEC``.
    """
    return hold_shared_file_lock(
        transcript_context_lock_path(workspace), timeout=CONTEXT_LOCK_TIMEOUT_SEC
    )


def new_vocabulary_revision() -> str:
    return uuid4().hex


class WordListFileError(CodedValueError, yaml.YAMLError):
    """A word list file that can't be read: which one, and where the mistake is."""

    def __init__(self, path: Path, line: int | None) -> None:
        where = "" if line is None else f": there is a mistake on line {line}"
        super().__init__(
            f"The word list in {path.name} can't be read{where}. Correct the file, or delete it to "
            "start a new list.",
            code="word_list_unreadable",
        )


def _load_yaml(path: Path) -> dict[str, Any]:
    if not path.is_file():
        return {}
    with path.open("rb") as f:
        raw = f.read()
    try:
        data = yaml.safe_load(raw.decode("utf-8"))
    except UnicodeDecodeError as exc:
        raise WordListFileError(path, raw.count(b"\n", 0, exc.start) + 1) from exc
    except yaml.MarkedYAMLError as exc:
        mark = exc.problem_mark or exc.context_mark
        raise WordListFileError(path, None if mark is None else mark.line + 1) from exc
    except (yaml.YAMLError, *BAD_SCALAR) as exc:
        raise WordListFileError(path, None) from exc
    if not isinstance(data, dict | None):
        raise WordListFileError(path, None)
    return data or {}


def _parse_replacements(raw: list[Any] | None) -> list[ReplacementRule]:
    rules: list[ReplacementRule] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        match = str(item.get("match", "")).strip()
        replace = str(item.get("replace", "")).strip()
        if not match:
            continue
        rules.append(
            ReplacementRule(
                match=match,
                replace=replace,
                match_type=str(item.get("match_type", "phrase")),
            )
        )
    rules.sort(key=lambda r: len(r.match.split()), reverse=True)
    return rules


def replacement_match_key(text: str) -> str:
    return " ".join(token for token in (normalize_token(t) for t in text.split()) if token)


def learned_id(match_key: str, replace: str) -> str:
    return hashlib.sha1(f"{match_key}\x1f{replace}".encode(), usedforsecurity=False).hexdigest()[
        :12
    ]


class _RulePair(Protocol):
    @property
    def match(self) -> str: ...

    @property
    def replace(self) -> str: ...


def clashes(match_key: str, replace_key: str, rule: _RulePair) -> bool:
    rule_match = replacement_match_key(rule.match)
    rule_replace = replacement_match_key(rule.replace)
    if rule_match == rule_replace:
        return False
    return rule_match == replace_key or rule_replace == match_key


def _parse_learned(raw: list[Any] | None) -> list[LearnedReplacement]:
    rows: list[LearnedReplacement] = []
    seen: set[str] = set()
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        match = str(item.get("match", "")).strip()
        replace = str(item.get("replace", "")).strip()
        match_type = str(item.get("match_type", "")).strip()
        if not match or not replace or match_type not in LEARNED_MATCH_TYPES:
            continue
        row_id = learned_id(replacement_match_key(match), replace)
        if row_id in seen:
            continue
        seen.add(row_id)
        rows.append(
            LearnedReplacement(
                id=row_id,
                match=match,
                replace=replace,
                match_type=match_type,
                added_at=str(item.get("added_at", "")),
            )
        )
    return rows


def _parse_skip_spans(raw: list[Any] | None) -> list[SkipSpan]:
    spans: list[SkipSpan] = []
    for item in raw or []:
        if not isinstance(item, dict):
            continue
        spans.append(
            SkipSpan(
                start_sec=float(item.get("start_sec", 0)),
                end_sec=float(item.get("end_sec", 0)),
                reason=item.get("reason"),
            )
        )
    return spans


def _parse_cross_track(raw: dict[str, Any] | None) -> CrossTrackConfig:
    raw = raw or {}
    return CrossTrackConfig(
        min_overlap_sec=float(raw.get("min_overlap_sec", 0.2)),
        min_similarity=float(raw.get("min_similarity", 0.55)),
        confidence_margin=float(raw.get("confidence_margin", 0.15)),
        min_substring_len_ratio=float(raw.get("min_substring_len_ratio", 0.6)),
        max_duration_ratio=float(raw.get("max_duration_ratio", 4.0)),
        max_word_duration_sec=float(
            raw.get("max_word_duration_sec", DEFAULT_MAX_WORD_DURATION_SEC)
        ),
        min_overlap_of_both_frac=float(raw.get("min_overlap_of_both_frac", 0.5)),
    )


def _parse_speaker_id(raw: dict[str, Any] | None) -> SpeakerIdConfig:
    raw = raw or {}
    return SpeakerIdConfig(
        mode=str(raw.get("mode", "never")).lower(),
        bleed_word_threshold=int(raw.get("bleed_word_threshold", 50)),
        bleed_ratio_threshold=float(raw.get("bleed_ratio_threshold", 0.02)),
        min_enrollment_sec=float(raw.get("min_enrollment_sec", 30.0)),
        min_window_sec=float(raw.get("min_window_sec", 0.3)),
        min_margin=float(raw.get("min_margin", 0.15)),
        min_enrollment_confidence=float(raw.get("min_enrollment_confidence", 0.6)),
        auto_suppress=bool(raw.get("auto_suppress", False)),
        sample_rate=int(raw.get("sample_rate", 16000)),
        expected_speaker_count=(
            int(raw["expected_speaker_count"])
            if raw.get("expected_speaker_count") is not None
            else None
        ),
        speaker_count_source=(
            str(raw["speaker_count_source"])
            if raw.get("speaker_count_source") is not None
            else None
        ),
        max_speaker_gap_sec=float(raw.get("max_speaker_gap_sec", 0.55)),
        gate_window_sec=float(raw.get("gate_window_sec", 0.75)),
        gate_hop_sec=float(raw.get("gate_hop_sec", 0.25)),
    )


def context_from_dict(data: dict[str, Any]) -> TranscriptContext:
    analysis = data.get("analysis") or {}
    nested_speaker = analysis.get("speaker_id")
    top_speaker = data.get("speaker_id")
    speaker_raw: dict[str, Any] = (
        dict(nested_speaker) if isinstance(nested_speaker, Mapping) else {}
    )
    if isinstance(top_speaker, Mapping):
        speaker_raw = deep_merge(speaker_raw, dict(top_speaker), skip_private=False)
    return TranscriptContext(
        show_title=data.get("show_title"),
        languages=list(data.get("languages") or ["en"]),
        terms=[str(t) for t in data.get("terms") or []],
        guest_names=[str(n) for n in data.get("guest_names") or []],
        vocabulary_revision=data.get("vocabulary_revision"),
        replacements=_parse_replacements(data.get("replacements")),
        learned_replacements=_parse_learned(data.get("learned_replacements")),
        preserve_tokens=[str(t).lower() for t in (data.get("preserve_tokens") or [])],
        skip_spans=_parse_skip_spans(data.get("skip_spans")),
        filler_tokens=[str(t).lower() for t in (data.get("filler_tokens") or [])],
        cross_track=_parse_cross_track(data.get("cross_track")),
        transcribe=dict(data.get("transcribe") or {}),
        speaker_id=_parse_speaker_id(speaker_raw),
        garble_patterns=list(data.get("garble_patterns") or []),
    )


class ReplacementRow(TypedDict):
    match: str
    replace: str
    match_type: str


class LearnedRow(TypedDict):
    id: str
    match: str
    replace: str
    match_type: str
    added_at: str


class SkipSpanRow(TypedDict):
    start_sec: float
    end_sec: float
    reason: str | None


class CrossTrackSettings(TypedDict):
    min_overlap_sec: float
    min_similarity: float
    confidence_margin: float
    min_substring_len_ratio: float
    max_duration_ratio: float
    max_word_duration_sec: float
    min_overlap_of_both_frac: float


class SpeakerIdSettings(TypedDict):
    mode: str
    bleed_word_threshold: int
    bleed_ratio_threshold: float
    min_enrollment_sec: float
    min_window_sec: float
    min_margin: float
    min_enrollment_confidence: float
    auto_suppress: bool
    sample_rate: int
    expected_speaker_count: int | None
    speaker_count_source: str | None
    max_speaker_gap_sec: float
    gate_window_sec: float
    gate_hop_sec: float


class AnalysisSettings(TypedDict):
    speaker_id: SpeakerIdSettings


class TranscriptContextView(TypedDict):
    show_title: str | None
    languages: list[str]
    terms: list[str]
    guest_names: list[str]
    vocabulary_revision: str | None
    replacements: list[ReplacementRow]
    learned_replacements: list[LearnedRow]
    preserve_tokens: list[str]
    skip_spans: list[SkipSpanRow]
    filler_tokens: list[str]
    cross_track: CrossTrackSettings
    transcribe: Mapping[str, Any]
    analysis: AnalysisSettings
    garble_patterns: list[str]


def learned_row(row: LearnedReplacement) -> LearnedRow:
    return {
        "id": row.id,
        "match": row.match,
        "replace": row.replace,
        "match_type": row.match_type,
        "added_at": row.added_at,
    }


def context_to_dict(ctx: TranscriptContext) -> TranscriptContextView:
    return {
        "show_title": ctx.show_title,
        "languages": ctx.languages,
        "terms": ctx.terms,
        "guest_names": ctx.guest_names,
        "vocabulary_revision": ctx.vocabulary_revision,
        "replacements": [
            {
                "match": r.match,
                "replace": r.replace,
                "match_type": r.match_type,
            }
            for r in ctx.replacements
        ],
        "learned_replacements": [learned_row(r) for r in ctx.learned_replacements],
        "preserve_tokens": ctx.preserve_tokens,
        "skip_spans": [
            {
                "start_sec": s.start_sec,
                "end_sec": s.end_sec,
                "reason": s.reason,
            }
            for s in ctx.skip_spans
        ],
        "filler_tokens": ctx.filler_tokens,
        "cross_track": {
            "min_overlap_sec": ctx.cross_track.min_overlap_sec,
            "min_similarity": ctx.cross_track.min_similarity,
            "confidence_margin": ctx.cross_track.confidence_margin,
            "min_substring_len_ratio": ctx.cross_track.min_substring_len_ratio,
            "max_duration_ratio": ctx.cross_track.max_duration_ratio,
            "max_word_duration_sec": ctx.cross_track.max_word_duration_sec,
            "min_overlap_of_both_frac": ctx.cross_track.min_overlap_of_both_frac,
        },
        "transcribe": ctx.transcribe,
        "analysis": {
            "speaker_id": {
                "mode": ctx.speaker_id.mode,
                "bleed_word_threshold": ctx.speaker_id.bleed_word_threshold,
                "bleed_ratio_threshold": ctx.speaker_id.bleed_ratio_threshold,
                "min_enrollment_sec": ctx.speaker_id.min_enrollment_sec,
                "min_window_sec": ctx.speaker_id.min_window_sec,
                "min_margin": ctx.speaker_id.min_margin,
                "min_enrollment_confidence": ctx.speaker_id.min_enrollment_confidence,
                "auto_suppress": ctx.speaker_id.auto_suppress,
                "sample_rate": ctx.speaker_id.sample_rate,
                "expected_speaker_count": ctx.speaker_id.expected_speaker_count,
                "speaker_count_source": ctx.speaker_id.speaker_count_source,
                "max_speaker_gap_sec": ctx.speaker_id.max_speaker_gap_sec,
                "gate_window_sec": ctx.speaker_id.gate_window_sec,
                "gate_hop_sec": ctx.speaker_id.gate_hop_sec,
            }
        },
        "garble_patterns": ctx.garble_patterns,
    }


def _replacement_key(row: Mapping[str, Any]) -> str:
    return " ".join(str(row.get("match", "")).lower().split())


def _union_replacements(*layers: list[Any] | None) -> list[Any]:
    merged: dict[str, Any] = {}
    for layer in layers:
        for row in layer or []:
            if isinstance(row, Mapping):
                merged[_replacement_key(row)] = row
    return list(merged.values())


def _load_layer(path: Path) -> dict[str, Any]:
    """One YAML layer, its top-level ``speaker_id`` folded into ``analysis.speaker_id``.

    Folding per layer keeps the layer order: a block a person wrote in a lower file does not
    beat what a higher layer sets.
    """
    data = _load_yaml(path)
    top = data.get("speaker_id")
    if not isinstance(top, Mapping):
        return data
    data = {key: value for key, value in data.items() if key != "speaker_id"}
    return deep_merge(data, {"analysis": {"speaker_id": dict(top)}}, skip_private=False)


def _lower_layers(workspace: Path, defaults: Mapping[str, Any] | None) -> dict[str, Any]:
    global_layer = _load_layer(_GLOBAL_DEFAULTS_PATH)
    merged: dict[str, Any] = global_layer
    effective = load_defaults() if defaults is None else defaults
    analysis_cfg = effective.get("analysis")
    if isinstance(analysis_cfg, Mapping):
        speaker_cfg = analysis_cfg.get("speaker_id")
        if isinstance(speaker_cfg, Mapping):
            merged = deep_merge(
                merged,
                {"analysis": {"speaker_id": dict(speaker_cfg)}},
                skip_private=False,
            )
    show_layer = _load_layer(workspace / "show_glossary.yaml")
    merged = deep_merge(merged, show_layer, skip_private=False)
    merged["replacements"] = _union_replacements(
        global_layer.get("replacements"), show_layer.get("replacements")
    )
    return merged


def _episode_diff(full: dict[str, Any], lower: dict[str, Any]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in full.items():
        if key == "vocabulary_revision":
            out[key] = value
        elif key == "learned_replacements":
            if value:
                out[key] = value
        elif key == "replacements":
            known = {
                (_replacement_key(row), row.get("replace"), row.get("match_type"))
                for row in lower.get("replacements") or []
            }
            rows = [
                row
                for row in value
                if (_replacement_key(row), row.get("replace"), row.get("match_type")) not in known
            ]
            if rows:
                out[key] = rows
        elif isinstance(value, dict) and isinstance(lower.get(key), dict):
            nested = _episode_diff(value, lower[key])
            if nested:
                out[key] = nested
        elif key not in lower or lower[key] != value:
            out[key] = value
    return out


def write_learned_replacements(workspace: Path, rows: list[LearnedReplacement]) -> Path:
    path = workspace / "transcript_context.yaml"
    with context_lock(workspace):
        raw = _load_yaml(path)
        raw["learned_replacements"] = [learned_row(r) for r in rows]
        write_text_atomic(path, yaml.safe_dump(raw, sort_keys=False))
    return path


_APP_OWNED = frozenset({"learned_replacements", "vocabulary_revision"})
"""Settings only the app writes, so what it set stays whatever the file holds."""

_NESTED_SETTINGS = (("analysis", "speaker_id"), ("cross_track",), ("transcribe",))
"""Mappings whose members are settings of their own, under a dotted key."""

_SPEAKER_COUNT_KEYS = frozenset(
    {
        "analysis.speaker_id.expected_speaker_count",
        "analysis.speaker_id.speaker_count_source",
    }
)
"""The count and who set it are one value: stored together, and live together."""


def _setting_path(key: str) -> list[str]:
    for prefix in _NESTED_SETTINGS:
        head = f"{'.'.join(prefix)}."
        if key.startswith(head):
            return [*prefix, key[len(head) :]]
    return [key]


def _file_leaf(layer: Mapping[str, Any], key: str) -> Any:
    held: Any = layer
    for part in _setting_path(key):
        if not isinstance(held, Mapping):
            return None
        held = held.get(part)
    return held


def _leaf_digest(value: Any) -> str | None:
    if value is None:
        return None
    return short_digest(json.dumps(value, sort_keys=True, default=str))


def _overlay(episode: dict[str, Any], leaves: Mapping[str, ContextLeaf]) -> dict[str, Any]:
    """The episode file's layer with each live setting the app made put over it.

    A setting is live while the file's leaf is the one it was set over, so a later hand edit
    of that leaf replaces it. The file is never written for it.
    """
    live = {
        key: leaf.value
        for key, leaf in leaves.items()
        if key in _APP_OWNED or _leaf_digest(_file_leaf(episode, key)) == leaf.over
    }
    if not live.keys() >= _SPEAKER_COUNT_KEYS:
        live = {key: value for key, value in live.items() if key not in _SPEAKER_COUNT_KEYS}
    out = copy.deepcopy(episode)
    for key, value in live.items():
        *parents, name = _setting_path(key)
        held = out
        for part in parents:
            if not isinstance(held.get(part), dict):
                held[part] = {}
            held = held[part]
        held[name] = copy.deepcopy(value)
    return out


def _settings(view: TranscriptContextView) -> dict[str, Any]:
    """``view`` as dotted keys and their values."""
    out: dict[str, Any] = dict(view)
    for prefix in _NESTED_SETTINGS:
        held: Any = out
        for part in prefix[:-1]:
            held = held[part]
        for name, value in held.pop(prefix[-1]).items():
            out[".".join((*prefix, name))] = value
    out.pop("analysis", None)
    return out


def context_over_files(
    workspace: Path,
    leaves: Mapping[str, ContextLeaf],
    *,
    defaults: Mapping[str, Any] | None = None,
) -> TranscriptContext:
    """``load_transcript_context`` for a caller that holds only the project's saved settings."""
    lower = _lower_layers(workspace, defaults)
    episode = _overlay(_load_layer(workspace / _EPISODE_FILE), leaves)
    merged = deep_merge(lower, episode, skip_private=False)
    merged["replacements"] = _union_replacements(
        lower.get("replacements"), episode.get("replacements")
    )
    return context_from_dict(merged)


def load_transcript_context(
    project: EpisodeProject,
    *,
    defaults: Mapping[str, Any] | None = None,
) -> TranscriptContext:
    """The layered transcript context of ``project``.

    Glossary defaults, pipeline speaker_id, the show file, the episode file, then what the app
    set, which the project holds so History can undo it.
    """
    return context_over_files(project.workspace_path(), project.setup.context, defaults=defaults)


def store_context(
    project: EpisodeProject,
    ctx: TranscriptContext,
    *,
    defaults: Mapping[str, Any] | None = None,
) -> bool:
    """Keep in ``project`` each setting of ``ctx`` that differs from what it reads now.

    Replaces ``project.setup``; the caller saves it. False, with ``setup`` left as it was,
    when nothing differs.
    """
    before = _settings(context_to_dict(load_transcript_context(project, defaults=defaults)))
    after = _settings(context_to_dict(ctx))
    changed = {key for key, value in after.items() if before.get(key) != value}
    if changed & _SPEAKER_COUNT_KEYS:
        changed |= _SPEAKER_COUNT_KEYS
    if not changed:
        return False
    workspace = project.workspace_path()
    episode = _load_layer(workspace / _EPISODE_FILE)
    leaves = dict(project.setup.context)
    for key in sorted(changed):
        value = after[key]
        if key == "replacements":
            value = _own_replacements(value, _lower_layers(workspace, defaults))
        leaves[key] = ContextLeaf(value=value, over=_leaf_digest(_file_leaf(episode, key)))
    project.setup = project.setup.model_copy(update={"context": leaves})
    return True


def _own_replacements(rows: list[Any], lower: Mapping[str, Any]) -> list[Any]:
    """The rules a lower file does not already give; the load adds those back."""
    given = {
        (_replacement_key(row), row.get("replace"), row.get("match_type", "phrase"))
        for row in lower.get("replacements") or []
    }
    return [
        row
        for row in rows
        if (_replacement_key(row), row.get("replace"), row.get("match_type")) not in given
    ]
