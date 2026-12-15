from typing import Literal

SampleAbsentCause = Literal[
    "missing_track",
    "missing_media",
    "missing_file",
    "unreadable_file",
    "digital_silence",
    "gated_live",
    "no_quiet_run",
    "too_short",
    "excluded",
    "rejected",
    "window_unreadable",
    "candidate_limit",
    "no_fill_requested",
    "voice_detector_missing",
    "bed_changed",
    "unsafe_path",
    "access_denied",
    "disk_full",
]
