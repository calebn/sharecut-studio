"""FFmpeg filter formatters and the authoritative supported-effect registry."""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from types import MappingProxyType
from typing import Any

from podcast_mcp.engines.filter_escape import escape_ffmpeg_filter_text
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.model_assets import resolve_rnnoise_model

EffectFormatter = Callable[[Mapping[str, Any]], str]


@dataclass(frozen=True)
class _Number:
    low: float
    high: float
    integer: bool = False


@dataclass(frozen=True)
class _Choice:
    options: frozenset[str]


@dataclass(frozen=True)
class _Text:
    pass


_Param = _Number | _Choice | _Text

_EFFECT_PARAMS: Mapping[str, Mapping[str, _Param]] = MappingProxyType(
    {
        "highpass": {"frequency": _Number(1, 96_000, integer=True)},
        "acompressor": {
            "threshold_db": _Number(-60, 0),
            "ratio": _Number(1, 20),
            "attack_ms": _Number(0.01, 2000),
            "release_ms": _Number(0.01, 9000),
            "makeup_db": _Number(0, 36),
        },
        "loudnorm": {"integrated_lufs": _Number(-70, -5), "true_peak_db": _Number(-9, 0)},
        "afftdn": {"nr": _Number(0.01, 97), "nf": _Number(-80, -20)},
        "arnndn": {"model": _Text()},
        "bandreject": {"f": _Number(1, 96_000), "w": _Number(1, 96_000)},
        "deesser": {"intensity": _Number(0, 1), "frequency": _Number(0, 1)},
        "agate": {
            "threshold_db": _Number(-60, 0),
            "range_db": _Number(-90, 0),
            "attack_ms": _Number(0.01, 9000),
            "release_ms": _Number(0.01, 9000),
        },
        "equalizer": {
            "f": _Number(1, 96_000),
            "t": _Choice(frozenset("qhosk")),
            "w": _Number(0.01, 96_000),
            "g": _Number(-60, 60),
        },
    }
)


_FILTERGRAPH_SYNTAX = frozenset(",;[]")


def _invalid(effect: str, key: str, why: str) -> CodedValueError:
    return CodedValueError(
        f"invalid {effect} parameter {key!r}: {why}", code="invalid_effect_params"
    )


def _coerce(effect: str, key: str, spec: _Param, value: Any) -> int | float | str:
    if isinstance(spec, _Choice):
        if not isinstance(value, str) or value not in spec.options:
            raise _invalid(effect, key, f"must be one of {', '.join(sorted(spec.options))}")
        return value
    if isinstance(spec, _Text):
        if not isinstance(value, str) or not value or any(ord(c) < 32 for c in value):
            raise _invalid(effect, key, "must be a non-empty single-line string")
        if any(c in _FILTERGRAPH_SYNTAX for c in value):
            raise _invalid(effect, key, "must not contain , ; [ or ]")
        return value
    if isinstance(value, bool) or not isinstance(value, int | float | str):
        raise _invalid(effect, key, "must be a number")
    try:
        number = float(value)
    except (ValueError, OverflowError):
        raise _invalid(effect, key, "must be a number") from None
    if not math.isfinite(number) or not spec.low <= number <= spec.high:
        raise _invalid(effect, key, f"must be between {spec.low:g} and {spec.high:g}")
    return int(number) if spec.integer or number.is_integer() else number


def validate_effect_params(effect: str, params: Mapping[str, Any] | None) -> dict[str, Any]:
    """The params coerced to their bounded types; unknown keys and unsafe values are refused.

    Effects this renderer does not know pass through: they are never rendered.
    """
    if not isinstance(effect, str):
        raise CodedValueError("effect must be a string", code="invalid_effect_params")
    if params is not None and not isinstance(params, Mapping):
        raise CodedValueError(f"{effect} params must be an object", code="invalid_effect_params")
    schema = _EFFECT_PARAMS.get(effect)
    given = dict(params or {})
    if schema is None:
        return given
    unknown = sorted(set(given) - set(schema))
    if unknown:
        allowed = ", ".join(sorted(schema)) or "none"
        raise CodedValueError(
            f"unknown {effect} parameter {unknown[0]!r}; allowed: {allowed}",
            code="invalid_effect_params",
        )
    return {key: _coerce(effect, key, schema[key], value) for key, value in given.items()}


def _compressor(params: Mapping[str, Any]) -> str:
    rendered = (
        f"acompressor=threshold={params.get('threshold_db', -18)}dB"
        f":ratio={params.get('ratio', 3)}"
        f":attack={params.get('attack_ms', 15)}"
        f":release={params.get('release_ms', 150)}"
    )
    makeup_db = float(params.get("makeup_db", 0))
    if makeup_db == 0.0:
        return rendered
    makeup_linear = min(64.0, max(1.0, 10.0 ** (makeup_db / 20.0)))
    return f"{rendered}:makeup={makeup_linear:.6g}"


def require_rnnoise_model() -> Path:
    """The ready RNNoise model; ``ModelMissing`` (no path) when it is not downloaded."""
    from podcast_mcp.engines.models.registry import require_model

    require_model("rnnoise")
    return resolve_rnnoise_model()


def _in_time(before: str, late: str, delay_sec: float) -> str:
    """``late``, which plays ``delay_sec`` behind its input, brought back in time.

    Both noise reducers look ahead that far and leave the delay in the sound. On one of two
    microphones that hear the same voice, that is an echo.
    """
    pad = f"{before}apad=pad_dur={delay_sec}"
    return f"{pad},{late},atrim=start={delay_sec},asetpts=PTS-{delay_sec}/TB"


# afftdn's window is three hops of 1/80 s, and it puts out the oldest one.
_AFFTDN_DELAY_SEC = 0.025
# One 480-sample frame at 48 kHz.
_ARNNDN_DELAY_SEC = 0.01


def _afftdn(params: Mapping[str, Any]) -> str:
    late = f"afftdn=nr={params.get('nr', 12)}:nf={params.get('nf', -25)}"
    return _in_time("", late, _AFFTDN_DELAY_SEC)


#: In place of a noise model's path, its content: what a recipe that is only compared names.
MODEL_DIGEST = "sha256_"
_MODEL_CONTENT = re.compile(rf"{MODEL_DIGEST}[0-9a-f]{{64}}")
_NOISE_MODEL_HEADER = "rnnoise-nu model file version 1"


def check_noise_model(effect: str, params: Mapping[str, Any]) -> None:
    """Refuse a file that is no noise model, which FFmpeg only says by failing.

    One answer for a file that isn't there, can't be read or is something else: an assistant
    names the path, and must not learn what is on the disk.
    """
    model = params.get("model") if effect == "arnndn" else None
    if not model or _MODEL_CONTENT.fullmatch(str(model)):
        return
    header = b""
    try:
        if Path(model).is_file():
            with Path(model).open("rb") as file:
                header = file.read(len(_NOISE_MODEL_HEADER) + 1)
    except (OSError, ValueError):  # also a name that no file can have
        pass
    if header.rstrip() != _NOISE_MODEL_HEADER.encode():
        raise _invalid(
            effect,
            "model",
            "it must be the path of an RNNoise model, a text file whose first line is "
            f"'{_NOISE_MODEL_HEADER}'. Leave it out to use the one that comes with the app",
        )


# The input is converted to 48 kHz float, so filters before arnndn stay float and are not
# moved to integer samples.
def _arnndn(params: Mapping[str, Any]) -> str:
    check_noise_model("arnndn", params)
    model = params.get("model") or str(require_rnnoise_model())
    late = f"asetnsamples=n=480:p=1,arnndn=m={escape_ffmpeg_filter_text(str(model))}"
    return _in_time("aformat=sample_fmts=fltp:sample_rates=48000,", late, _ARNNDN_DELAY_SEC)


_EFFECT_FORMATTERS: Mapping[str, EffectFormatter] = MappingProxyType(
    {
        "highpass": lambda p: f"highpass=f={int(p.get('frequency', 80))}",
        "acompressor": _compressor,
        "loudnorm": lambda p: (
            f"loudnorm=I={p.get('integrated_lufs', -16)}:TP={p.get('true_peak_db', -1.5)}:LRA=11"
        ),
        "afftdn": _afftdn,
        "arnndn": _arnndn,
        "bandreject": lambda p: (
            f"bandreject=f={p.get('f', 6500)}:width_type=h:w={p.get('w', 3000)}"
        ),
        "deesser": lambda p: f"deesser=i={p.get('intensity', 0.5)}:f={p.get('frequency', 0.5)}",
        "agate": lambda p: (
            f"agate=threshold={p.get('threshold_db', -30)}dB"
            f":range={p.get('range_db', -20)}dB"
            f":attack={p.get('attack_ms', 5)}"
            f":release={p.get('release_ms', 50)}"
        ),
        "equalizer": lambda p: (
            f"equalizer=f={p.get('f', 1000)}:t={p.get('t', 'q')}"
            f":w={p.get('w', 1.0)}:g={p.get('g', 0)}"
        ),
    }
)


# Effects whose output depends on the audio before it (loudness, noise estimate, envelopes): a
# window rendered cold differs from the same window inside the whole track.
ADAPTIVE_EFFECTS = frozenset({"loudnorm", "afftdn", "arnndn", "acompressor", "agate", "deesser"})


def supported_effect_names() -> tuple[str, ...]:
    """Return the stable, sorted names this renderer can apply to an FX chain."""
    return tuple(sorted(_EFFECT_FORMATTERS))


def effect_param_bounds(effect: str, key: str) -> tuple[float, float]:
    """Return ``(low, high)`` numeric bounds for a supported effect parameter."""
    spec = _EFFECT_PARAMS[effect][key]
    if not isinstance(spec, _Number):
        raise TypeError(f"{effect}.{key} is not a numeric parameter")
    return (spec.low, spec.high)


def is_supported_effect(effect: str) -> bool:
    return effect in _EFFECT_FORMATTERS


def format_effect(effect: str, params: Mapping[str, Any]) -> str | None:
    """Format a supported effect; unknown saved names remain render-skipped."""
    formatter = _EFFECT_FORMATTERS.get(effect)
    if formatter is None:
        return None
    return formatter(validate_effect_params(effect, params))


# Filters that run at one sample rate only and change what a window and the stem share. FFmpeg
# negotiates that rate back through the whole graph, so a render resamples each recording to it
# before ``atrim`` and every piece, fade and join runs at it (#2456). ``loudnorm`` (192 kHz) is
# left out: the pieces before it are placed as without it, and ``fit_to_rate`` ends it.
_FORCED_RATE_FILTERS = {"arnndn": 48_000}
_FORCED_RATE_FILTER = re.compile(rf"(?:^|,)({'|'.join(_FORCED_RATE_FILTERS)})(?:=|,|$)")


def graph_rate(af: str) -> int | None:
    """The rate a render's pieces run at when ``af`` holds a one-rate filter, else None."""
    found = _FORCED_RATE_FILTER.search(af)
    return _FORCED_RATE_FILTERS[found.group(1)] if found else None


# These fail above half the rate they run at, and at half of it a highpass leaves only silence.
_CUTOFF_KEYS = {"highpass": "frequency", "equalizer": "f", "bandreject": "f"}
_CUTOFF_FILTER = re.compile(rf"(?<![^,])(?:{'|'.join(_CUTOFF_KEYS)})=f=([\d.e+]+)[^,]*")
_LOUDNORM_FILTER = re.compile(r"(?<![^,])loudnorm=[^,]*")
# Half of the lowest rate a source renders at: a lower cutoff fits every recording.
_FITS_ANY_RATE_HZ = 4_000


def cutoff_hz(effect: str, params: Mapping[str, Any]) -> float | None:
    """The frequency an effect works around, its default when none is set; None without one."""
    if effect not in _CUTOFF_KEYS:
        return None
    found = _CUTOFF_FILTER.match(format_effect(effect, params) or "")
    return float(found.group(1)) if found else None


def needs_rate_check(effect: str, params: Mapping[str, Any]) -> bool:
    """Whether some recording is too low for the effect, so that reading its rate pays."""
    hz = cutoff_hz(effect, params)
    return hz is not None and hz >= _FITS_ANY_RATE_HZ


def check_cutoff(effect: str, params: Mapping[str, Any], rate: int) -> None:
    """Refuse a frequency that audio at ``rate`` can't hold."""
    hz = cutoff_hz(effect, params)
    if hz is not None and hz >= rate / 2:
        raise _invalid(
            effect,
            _CUTOFF_KEYS[effect],
            f"must be below {rate / 2:g} Hz, half of this track's sample rate",
        )


def effects_rate(effects: Iterable[str], recorded: int) -> int:
    """The lowest rate the sound has on its way through ``effects``."""
    return min([recorded, *(_FORCED_RATE_FILTERS.get(effect, recorded) for effect in effects)])


def fit_to_rate(af: str, recorded_rates: Callable[[], Iterable[int]]) -> str:
    """``af`` for recordings at these rates, which are read only when it depends on them.

    ``loudnorm`` puts out 192 kHz, which would make the file four times as big, so its sound
    comes back to the recording's rate at once. A filter whose frequency is half the rate
    or more would stop or silence the render, and there is nothing up there to change, so it is
    left out.
    """
    cutoffs = [float(hz) for hz in _CUTOFF_FILTER.findall(af)]
    loudnorm = _LOUDNORM_FILTER.search(af)
    if not loudnorm and max(cutoffs, default=0) < _FITS_ANY_RATE_HZ:
        return af
    rates = {rate for rate in recorded_rates() if rate}
    if not rates:
        return af
    forced = graph_rate(af)
    rate = forced or max(rates)
    fitted = _LOUDNORM_FILTER.sub(rf"\g<0>,aresample={rate}", af)
    fitted = _CUTOFF_FILTER.sub(
        lambda found: "anull" if float(found.group(1)) >= rate / 2 else found.group(0), fitted
    )
    # Recordings of several rates play at the first one's, which may be too low for a filter.
    if not forced and any(min(rates) / 2 <= hz < rate / 2 for hz in cutoffs):
        return f"aresample={rate},{fitted}"
    return fitted
