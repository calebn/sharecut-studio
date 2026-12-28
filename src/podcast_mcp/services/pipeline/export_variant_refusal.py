"""Say why a loudness version was not made."""

from __future__ import annotations

from typing import TYPE_CHECKING

from podcast_mcp.engines.mastering import DYNAMIC_FALLBACK_ISSUE, MasterTarget
from podcast_mcp.util.coded_error import CodedValueError

if TYPE_CHECKING:
    from .export_variant import VariantQc


def failed_qc(qc: VariantQc, target: MasterTarget) -> CodedValueError:
    """The refusal for a master whose measured loudness broke ``qc.issues``."""
    if qc.issues == (DYNAMIC_FALLBACK_ISSUE,):
        why = (
            "The quiet and loud parts of the mix are too far apart to bring it to "
            f"{target.integrated_lufs:.6g} LUFS without changing how it sounds. Raise the quiet "
            "parts or lower the loud ones, then export again."
        )
    else:
        why = (
            f"Loudness QC failed. Requested {target.integrated_lufs:.6g} LUFS and at most "
            f"{target.true_peak_db:.6g} dBTP; measured "
            f"{_number(qc.measured.get('integrated_lufs'))} LUFS and "
            f"{_number(qc.measured.get('true_peak_db'))} dBTP."
        )
    return CodedValueError(f"{why} No variant was published.", code="export_variant_qc_failed")


def _number(value: float | None) -> str:
    if value is None:
        return "unavailable"
    text = format(value, ".6g")
    return text if "." in text or "e" in text else text + ".0"
