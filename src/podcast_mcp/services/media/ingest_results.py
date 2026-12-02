from typing_extensions import TypedDict


class SuggestCandidatePayload(TypedDict):
    session_start_in_file_sec: float
    content_align_sec: float
    simultaneous_speech_sec: float
    correlation_peak: float | None


class SuggestPayload(TypedDict):
    reference_speaker: str
    source_speaker: str
    recommended_session_starts: dict[str, float]
    recommended_content_offsets: dict[str, float]
    candidates: list[SuggestCandidatePayload]
    yaml_snippet: str
    waveform_paths: list[str]
    drift_warning: str | None


class ImportedFileRow(TypedDict):
    filename: str
    speaker_label: str
    duration_sec: float
    sample_rate: int
    channels: int


class ImportFolderPayload(TypedDict):
    audio_dir: str
    out_manifest: str | None
    dry_run: bool
    vendor_hint: str
    files: list[ImportedFileRow]
    skipped: list[ImportedFileRow]
    warnings: list[str]
    next_steps: list[str]
    written: bool


class VerifySegment(TypedDict):
    track_id: str
    speaker: str | None
    first_speech_sec: float
    last_speech_sec: float
    segment_count: int


class VerifyPayload(TypedDict):
    status: str
    simultaneous_speech_sec: float
    window_start_sec: float
    window_end_sec: float
    per_track_segments: list[VerifySegment]
    warnings: list[str]
    play_commands: list[str]
    waveform_paths: list[str]
