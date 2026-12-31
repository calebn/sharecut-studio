from __future__ import annotations

import copy
import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from podcast_mcp import settings
from podcast_mcp.config.setting_kinds import with_shipped_kinds
from podcast_mcp.util import host_platform
from podcast_mcp.util.batch_scope import frozen, scoped_by_file
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.coded_error import CodedValueError

EffectiveConfig = dict[str, Any]
"""The merged pipeline config one request runs against: the project's staged working set, else shipped defaults."""

_REPO_ROOT = Path(__file__).resolve().parents[3]


def defaults_dir() -> Path:
    """Shipped default YAMLs: ``podcast_mcp/defaults`` in a wheel, ``<repo>/.agents/defaults`` in a checkout."""
    packaged = Path(__file__).resolve().parents[1] / "defaults"
    return packaged if packaged.is_dir() else _REPO_ROOT / ".agents" / "defaults"


_DEFAULTS_PATH = defaults_dir() / "pipeline.yaml"


def repo_root() -> Path:
    return _REPO_ROOT


def _cache_root() -> Path:
    return Path(settings.value("PODCAST_MCP_CACHE", str(host_platform.data_roots().cache)))


def cache_dir() -> Path:
    base = _cache_root()
    base.mkdir(parents=True, exist_ok=True)
    return base


def whisper_cache_dir() -> Path:
    d = cache_dir() / "whisper"
    d.mkdir(parents=True, exist_ok=True)
    return d


def bin_cache_dir() -> Path:
    """Existing source-use directory for a locally supplied FFmpeg/FFprobe pair."""
    return _cache_root() / "bin"


def models_dir() -> Path:
    """Where bootstrapped model assets (e.g. RNNoise `.rnnn` files) are cached."""
    d = cache_dir() / "models"
    d.mkdir(parents=True, exist_ok=True)
    return d


def word_aligner_cache_dir() -> Path:
    """Hugging Face cache for the forced aligner (Get ready and a bare `podcast bootstrap` download it)."""
    d = cache_dir() / "word-aligner"
    d.mkdir(parents=True, exist_ok=True)
    return d


class DefaultsFileError(CodedValueError, yaml.YAMLError):
    """The pipeline defaults file can't be used: which one, what is wrong and where."""

    def __init__(self, path: Path, problem: str, line: int | None = None) -> None:
        where = "" if line is None else f" on line {line}"
        super().__init__(
            f'The pipeline defaults file "{path}" {problem}{where}. Correct it, or unset '
            "PODCAST_MCP_PIPELINE_DEFAULTS to use the shipped settings.",
            code="pipeline_config_value_invalid",
        )


def _yaml_mistake(path: Path, exc: yaml.MarkedYAMLError) -> DefaultsFileError:
    mark = exc.problem_mark or exc.context_mark
    tab = r"\t" in (exc.problem or "")
    problem = "is indented with a tab instead of spaces" if tab else "has a mistake"
    return DefaultsFileError(path, problem, None if mark is None else mark.line + 1)


#: What PyYAML lets through from a value it can't build, such as the date 2026-99-99.
BAD_SCALAR = (ValueError, TypeError, IndexError, KeyError, AttributeError)

_PARSED_DEFAULTS: BoundedCache[str, tuple[bytes, dict[str, Any]]] = BoundedCache(16)


def _load_parsed_defaults(path: Path) -> dict[str, Any]:
    raw = path.read_bytes()
    key = str(path)
    hit = _PARSED_DEFAULTS.get(key)
    if hit is None or hit[0] != raw:
        try:
            data = yaml.safe_load(raw.decode("utf-8"))
        except UnicodeDecodeError as exc:
            line = raw.count(b"\n", 0, exc.start) + 1
            raise DefaultsFileError(path, "isn't saved as UTF-8", line) from exc
        except yaml.MarkedYAMLError as exc:
            raise _yaml_mistake(path, exc) from exc
        except (yaml.YAMLError, *BAD_SCALAR) as exc:
            raise DefaultsFileError(path, "has a value that can't be read") from exc
        if not isinstance(data, dict | None):
            raise DefaultsFileError(path, "has no settings by name, such as `master:`")
        if path != _DEFAULTS_PATH:
            data = with_shipped_kinds(data, bundled_defaults(), strict=False)
        hit = (raw, data or {})
        _PARSED_DEFAULTS.put(key, hit)
    return hit[1]


def _parsed_defaults(path: Path) -> dict[str, Any]:
    """A private copy of *path*'s parsed YAML, re-parsed only when the file's bytes change.

    Comparing bytes (not mtime/size) catches a same-length edit saved within a coarse
    filesystem's mtime granularity; reading the small file is cheap, parsing it is not.
    Inside an active batch scope, key by stat stamp so tight loops avoid opening the YAML.
    """
    try:
        parsed = scoped_by_file("parsed_defaults", path, None, lambda: _load_parsed_defaults(path))
    except OSError:
        parsed = _load_parsed_defaults(path)
    return copy.deepcopy(parsed)


def bundled_defaults() -> dict[str, Any]:
    """The pipeline YAML as shipped (the wheel's copy, else the repo's), ignoring ``PODCAST_MCP_PIPELINE_DEFAULTS`` and overlays.

    ``{}`` when the file is absent (an install without the repo tree), as ``load_defaults`` does.
    """
    return _parsed_defaults(_DEFAULTS_PATH) if _DEFAULTS_PATH.is_file() else {}


def _load_defaults_uncached(override: str | None, path: Path) -> dict[str, Any]:
    if override and not path.is_file():
        raise DefaultsFileError(path, "doesn't exist")
    if path.is_file():
        data = _parsed_defaults(path)
        from podcast_mcp.engines.models.whisper import apply_whisper_model_to_defaults

        apply_whisper_model_to_defaults(data)
        return data
    return {}


def load_defaults() -> dict[str, Any]:
    """Pipeline defaults (``PODCAST_MCP_PIPELINE_DEFAULTS`` or the repo YAML) with the Whisper overlay.

    The YAML is parsed once per change to the file's contents; each caller gets its own copy.
    A file of your own that is missing or has a mistake raises :class:`DefaultsFileError`.
    """
    override = settings.raw("PODCAST_MCP_PIPELINE_DEFAULTS")
    path = Path(override).expanduser() if override else _DEFAULTS_PATH
    return copy.deepcopy(
        frozen(
            (
                "load_defaults",
                override,
                str(path),
                settings.raw("PODCAST_WHISPER_MODEL"),
                settings.raw("PODCAST_MCP_CACHE"),
            ),
            lambda: _load_defaults_uncached(override, path),
        )
    )


def shipped_tighten_defaults() -> dict[str, Any]:
    """The ``tighten`` block as shipped, the baseline that tells a tuned key from an untouched one."""
    return load_defaults().get("tighten") or {}


def unsure_word_confidence(defaults: Mapping[str, Any] | None = None) -> float:
    """The one ASR confidence below which a transcript word is unsure (``analysis.unsure_word_confidence``).

    ``defaults`` is a pipeline config (a run's merged config); one without the key (or
    ``None``) reads the shipped default, so there is no second copy of the number.
    """
    for source in (defaults or {}, bundled_defaults()):
        value = (source.get("analysis") or {}).get("unsure_word_confidence")
        if value is not None:
            line = float(value)
            if not 0.0 <= line <= 1.0:
                raise ValueError(f"analysis.unsure_word_confidence must be 0..1, got {line}")
            return line
    raise ValueError("analysis.unsure_word_confidence is missing from the shipped defaults")


DEFAULT_PREMIX_PEAK_CEILING_DB = -1.0


def mix_peak_ceiling_db(defaults: Mapping[str, Any]) -> float:
    """True-peak ceiling (dBTP) the premix, bounce and compose sums are trimmed under.

    ``defaults`` is a pipeline config (a run's merged config).
    """
    mix = defaults.get("mix") or {}
    return float(mix.get("premix_peak_ceiling_db", DEFAULT_PREMIX_PEAK_CEILING_DB))


DEFAULT_MICRO_FADE_MS = 10


def join_micro_fade_ms(defaults: Mapping[str, Any]) -> int:
    """Declick micro-fade (ms) at a join: ``inaudible_cuts.micro_fade_ms``.

    ``defaults`` is a pipeline config.
    """
    return int((defaults.get("inaudible_cuts") or {}).get("micro_fade_ms", DEFAULT_MICRO_FADE_MS))


def bounded_float(value: Any, default: float, lo: float, hi: float) -> float:
    """Parse a numeric config value, clamped to ``[lo, hi]``; ``default`` if invalid."""
    try:
        parsed = float(value)
    except (TypeError, ValueError):
        return default
    if not math.isfinite(parsed):
        return default
    return max(lo, min(hi, parsed))
