from __future__ import annotations

import copy
import logging
import re
import threading
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager
from pathlib import Path
from stat import S_ISREG
from typing import TYPE_CHECKING, Any, TypeVar

import numpy as np
from filelock import FileLock, Timeout

from podcast_mcp.config.defaults import EffectiveConfig, whisper_cache_dir
from podcast_mcp.engines import transcribe_decode as _decode
from podcast_mcp.engines import transcribe_flags as _flags
from podcast_mcp.engines import transcribe_jobs as _jobs
from podcast_mcp.engines.asr_loops import LoopReport, guard_transcript
from podcast_mcp.engines.asr_options import AsrOptions, normalize_language
from podcast_mcp.engines.asr_silence import SpeechLevels, evidence_applies
from podcast_mcp.engines.asr_timing import DEFAULT_MAX_WORD_DURATION_SEC
from podcast_mcp.engines.media_probe import has_several_audio_streams
from podcast_mcp.engines.models.whisper import (
    DEFAULT_WHISPER_MODEL,
    english_only_refusal,
    english_only_whisper,
    resolve_whisper_model_path,
    validate_whisper_model,
)
from podcast_mcp.engines.mono_downmix import holds_microphones
from podcast_mcp.engines.transcribe_decode import DECODE_SEED as DECODE_SEED
from podcast_mcp.engines.transcribe_decode import (
    TRANSCRIBE_CANCELLED as TRANSCRIBE_CANCELLED,
)
from podcast_mcp.engines.transcribe_flags import (
    ALIGNMENT_SUCCESS_STATUSES as ALIGNMENT_SUCCESS_STATUSES,
)
from podcast_mcp.engines.transcribe_flags import (
    PUNCTUATION_RATE_OUTLIER_REASON as PUNCTUATION_RATE_OUTLIER_REASON,
)
from podcast_mcp.engines.transcribe_flags import (
    collect_anomalous_asr_duration_flags as collect_anomalous_asr_duration_flags,
)
from podcast_mcp.engines.transcribe_flags import (
    collect_punctuation_outlier_flags as collect_punctuation_outlier_flags,
)
from podcast_mcp.engines.transcribe_flags import flag_anomalous_asr_durations
from podcast_mcp.engines.transcribe_flags import (
    forced_alignment_succeeded as forced_alignment_succeeded,
)
from podcast_mcp.engines.transcribe_flags import (
    track_punctuation_rate as track_punctuation_rate,
)
from podcast_mcp.engines.transcribe_jobs import TranscribeJob as TranscribeJob
from podcast_mcp.engines.transcribe_jobs import (
    cache_id_part,
    dialogue_transcribe_jobs,
    track_transcribe_job,
)
from podcast_mcp.engines.transcribe_pool import run_jobs_concurrently, transcribe_worker_count
from podcast_mcp.engines.utterance_runs import merge_project_transcripts
from podcast_mcp.engines.whisper_device import CPU_PLACEMENT, WhisperPlacement, choose_placement
from podcast_mcp.models import (
    CombinedTranscript,
    EpisodeProject,
    Transcript,
    TranscriptKey,
    TranscriptWord,
)
from podcast_mcp.util import host_platform, native_whisper
from podcast_mcp.util.atomic_json import write_text_atomic
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.file_locks import hold_shared_file_lock
from podcast_mcp.util.hashing import sha256_file
from podcast_mcp.util.progress import ProgressReporter
from podcast_mcp.util.project_state import asr_cache_lock_path
from podcast_mcp.util.workspace_paths import resolve_cache_file

if TYPE_CHECKING:
    from podcast_mcp.engines.word_align import WordAligner, WordAlignResult

log = logging.getLogger(__name__)

ASR_CACHE_VARIANTS = 2
ASR_CACHE_LOCK_TIMEOUT_SEC = 10.0

_T = TypeVar("_T")


def _canonical_transcript_names(project: EpisodeProject) -> set[str]:
    return {
        "combined.json",
        *(f"{track.id}.json" for track in project.tracks),
        *(f"{transcript.track_id}.json" for transcript in project.transcripts),
    }


def _cache_file(project: EpisodeProject, cache_id: str, name: str) -> Path:
    if name in _canonical_transcript_names(project):
        raise CodedValueError(
            f"transcript cache collides with a retired transcript file name: {cache_id}",
            code="transcript_cache_collision",
        )
    directory = project.transcripts_dir()
    path = resolve_cache_file(directory, name, kind="transcript", cache_id=cache_id)
    if path != directory.resolve() / name:
        raise CodedValueError(
            f"transcript cache aliases another file: {cache_id}", code="transcript_cache_collision"
        )
    return path


def _cache_publication_lock(
    project: EpisodeProject, asr_cache: Path
) -> AbstractContextManager[FileLock]:
    family = asr_cache.stem.rsplit("_", 1)[0]
    return hold_shared_file_lock(
        asr_cache_lock_path(project, family), timeout=ASR_CACHE_LOCK_TIMEOUT_SEC
    )


def _prune_asr_cache(project: EpisodeProject, cache: Path) -> None:
    family = re.escape(cache.stem.rsplit("_", 1)[0])
    pattern = re.compile(family + r"(?:_[0-9a-f]{16})?(?:\.word_align_[0-9a-f]{16})?\.json")
    protected = _canonical_transcript_names(project)
    files: list[tuple[Path, int]] = []
    try:
        for path in cache.parent.iterdir():
            if path.name in protected or not pattern.fullmatch(path.name):
                continue
            try:
                stat = path.lstat()
                if S_ISREG(stat.st_mode):
                    files.append((path, stat.st_mtime_ns))
            except FileNotFoundError:
                continue
        variants = sorted(
            (
                (path, mtime)
                for path, mtime in files
                if re.fullmatch(family + r"_[0-9a-f]{16}\.json", path.name) and path != cache
            ),
            key=lambda item: (item[1], item[0].name),
            reverse=True,
        )
        kept = {cache.stem, *(path.stem for path, _mtime in variants[: ASR_CACHE_VARIANTS - 1])}
        for path, _mtime in files:
            if path.name.partition(".word_align_")[0].removesuffix(".json") in kept:
                continue
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                log.warning("could not prune transcript cache %s: %s", path.name, exc)
    except OSError as exc:
        log.warning("could not scan transcript cache family %s: %s", cache.name, exc)


def _read_cache(path: Path) -> Transcript | None:
    return _decode.read_json_cache(path, "transcript cache", Transcript.model_validate)


def _write_align_cache(
    project: EpisodeProject,
    path: Path,
    asr_cache: Path,
    aligner: WordAligner,
    result: WordAlignResult,
) -> None:
    """Best-effort: the cache only saves a re-align, so a failed write keeps the aligned spans."""
    try:
        with _cache_publication_lock(project, asr_cache):
            if not asr_cache.is_file():
                return
            write_text_atomic(path, _decode.build_align_cache_payload(aligner, result))
            # One live sidecar per ASR cache: older words / aligner identities are stale.
            protected = _canonical_transcript_names(project)
            for stale in path.parent.glob(f"{asr_cache.stem}.word_align_*.json"):
                if (
                    stale != path
                    and stale.name not in protected
                    and re.fullmatch(
                        re.escape(asr_cache.stem) + r"\.word_align_[0-9a-f]{16}\.json", stale.name
                    )
                    and not stale.is_symlink()
                    and stale.is_file()
                ):
                    stale.unlink(missing_ok=True)
    except (OSError, Timeout) as exc:
        log.warning("could not update word-alignment cache %s: %s", path.name, exc)


_CACHE_AUDIO_KEY = r"_([0-9a-f]{16})(?:_[0-9a-f]{16})?\.json"


def cached_audio_keys(project: EpisodeProject, cache_id: str) -> set[str]:
    """Audio identity evidence from input-keyed or obsolete cache names.

    Legacy filenames still protect no-hash project transcripts from stale-audio
    adoption; their contents are never decoded as ASR results.
    """
    tdir = project.transcripts_dir()
    if not tdir.is_dir():
        return set()
    pattern = re.compile(re.escape(cache_id_part(cache_id)) + _CACHE_AUDIO_KEY)
    protected = _canonical_transcript_names(project)
    keys: set[str] = set()
    for path in tdir.iterdir():
        match = pattern.fullmatch(path.name)
        if match and path.name not in protected and not path.is_symlink() and path.is_file():
            keys.add(match.group(1))
    return keys


def _transcription_backend() -> str:
    host = host_platform.current()
    if host.transcription != "whisper_cpp":
        return "faster_whisper"
    if not native_whisper.is_installed():
        raise CodedValueError(
            host_platform.TRANSCRIPTION_UNAVAILABLE, code="transcription_unavailable"
        )
    return "whisper_cpp"


_RUN_STATE = ("silence_filter_skipped", "forced_alignment_jobs", "asr_loop_drops")


class TranscriptionEngine:
    def __init__(
        self,
        model_size: str = DEFAULT_WHISPER_MODEL,
        device: str = "auto",
        options: AsrOptions | None = None,
        *,
        defaults: EffectiveConfig,
        cpu_threads: int | None = None,
    ) -> None:
        self.model_size = validate_whisper_model(model_size)
        self.backend = _transcription_backend()
        # A fixed count keeps the CPU decode the same from run to run (#2632).
        self.cpu_threads = cpu_threads
        self.placement = _decode.initial_placement(device)
        self.device = device
        self.options = (
            options if options is not None else AsrOptions.from_defaults(defaults=defaults)
        )
        self._model: Any = None
        self._model_is_ours = False
        self._model_path: str | None = None
        # Job labels whose silence filter could not decode the audio (step summary).
        self.silence_filter_skipped: list[str] = []
        # Per-job forced-alignment outcomes (transcribe.forced_alignment); read by the step summary.
        self.forced_alignment_jobs: list[dict[str, Any]] = []
        self.asr_loop_drops: list[dict[str, Any]] = []
        # The guard's result for the transcript read or decoded last; transcribe_job records it.
        self._loop_drop: LoopReport | None = None
        self._word_aligner: WordAligner | None = None
        self._word_aligner_error: Exception | None = None
        self._aligner_threads: int | None = None
        # Forked workers build the aligner and speech levels through this engine, under its lock.
        self._owner = self
        self._build_lock = threading.Lock()
        # Dialogue-track levels for the aligner evidence gate (#780), decoded once per engine
        # the first time a scored transcript needs them.
        self._speech_levels: SpeechLevels | None = None

    def _set_model_path(self, path: str) -> None:
        self._model_path = path

    def _get_model(self) -> Any:
        if self._model is None:
            self._model_is_ours = True
            self._model = _decode.load_faster_whisper_model(
                self.model_size,
                self._model_path,
                resolve_model_path=resolve_whisper_model_path,
                on_model_path=self._set_model_path,
                choose_placement=self._choose_placement,
                load_model=self._load_model,
                fall_back_to_cpu=self._fall_back_to_cpu,
            )
        return self._model

    def _release_decode_model(self) -> None:
        """Drop a model this engine loaded, so the next file decodes from a freshly seeded one."""
        if self._model_is_ours:
            self._model = None
            self._model_is_ours = False

    def _choose_placement(self) -> WhisperPlacement:
        if self.placement is None:
            self.placement = choose_placement(self.model_size)
            if self.placement.reason:
                log.warning("Whisper runs on the CPU: %s.", self.placement.reason)
        return self.placement

    def _load_model(self, factory: Any, model_path: str, placement: WhisperPlacement) -> Any:
        threads = placement.model_thread_kwargs(self.cpu_threads)
        return factory(
            model_path,
            device=placement.device,
            compute_type=placement.compute_type,
            download_root=str(whisper_cache_dir()),
            local_files_only=True,
            **threads,
        )

    def _fall_back_to_cpu(self, why: str, exc: BaseException | None = None) -> None:
        log.warning("Whisper runs on the CPU for the life of this engine: %s.", why, exc_info=exc)
        self.placement = CPU_PLACEMENT
        self._model = None

    def _with_cpu_fallback(self, run: Callable[[], _T]) -> _T:
        try:
            return run()
        except Exception as exc:
            if not self._on_gpu_failure(exc):
                raise
        return run()

    def _on_gpu_failure(self, exc: Exception) -> bool:
        """Switch to the CPU after a GPU error; False when there is nothing to fall back from."""
        if self.placement is None or self.placement.device == "cpu":
            return False
        if not _decode.is_gpu_failure(exc):
            return False
        self._fall_back_to_cpu(f"the GPU run failed ({exc})", exc)
        return True

    def _cache_model_key(self) -> str:
        if self.backend == "whisper_cpp":
            from podcast_mcp.engines.whisper_cpp import model_cache_key

            return model_cache_key(self.model_size)
        return self.model_size

    def cache_path(
        self,
        project: EpisodeProject,
        track_id: str,
        audio_path: Path,
        *,
        language: str | None = None,
        initial_prompt: str | None = None,
        audio_sha256: str | None = None,
    ) -> Path:
        audio_key = (audio_sha256 or sha256_file(audio_path))[:16]
        inputs_key = _decode.asr_cache_key(
            self._cache_model_key(),
            self.options,
            language=language,
            initial_prompt=initial_prompt,
            backend=self.backend,
            has_mics=holds_microphones(audio_path),
        )
        return _cache_file(
            project, track_id, f"{cache_id_part(track_id)}_{audio_key}_{inputs_key}.json"
        )

    def _require_supported_language(self, language: str | None) -> None:
        """Refuse a non-English language with an English-only model (faster-whisper alone
        warns and reads English). whisper.cpp checks the model file itself."""
        if self.backend == "whisper_cpp":
            return
        requested = normalize_language(language)
        if requested not in (None, "en") and english_only_whisper(self.model_size):
            raise english_only_refusal(self.model_size, requested)

    def read_asr_cache(
        self,
        project: EpisodeProject,
        job: TranscribeJob,
        *,
        language: str | None,
        initial_prompt: str | None,
        audio_sha256: str,
        guard: bool = True,
    ) -> tuple[Path, Transcript | None]:
        """This job's ASR cache path and its cached words.

        The transcript is None on a miss; Whisper never runs here. ``guard=False`` returns the
        cached words as stored, for callers that only test for a hit.
        """
        cache = self.cache_path(
            project,
            job.cache_id,
            job.audio,
            language=language,
            initial_prompt=initial_prompt,
            audio_sha256=audio_sha256,
        )
        transcript = _read_cache(cache)
        if transcript is not None and guard:
            self._loop_drop = guard_transcript(transcript)
        return cache, transcript

    def load_word_aligner(self, *, job_count: int = 1) -> WordAligner:
        """Load (once per engine) the forced aligner; raises the cached load error on every later call."""
        # Cached per engine lifetime (not across runs); forked workers share one aligner.
        owner = self._owner
        with owner._build_lock:
            if owner._word_aligner_error is not None:
                raise owner._word_aligner_error
            if owner._word_aligner is None:
                from podcast_mcp.engines.transcribe_pool import aligner_cpu_threads
                from podcast_mcp.engines.word_align import WordAligner

                workers = 1 if job_count <= 1 else self._concurrent_workers(job_count)
                threads = owner._aligner_threads or aligner_cpu_threads(workers, owner.cpu_threads)
                try:
                    owner._word_aligner = WordAligner.load(threads=threads)
                except Exception as exc:
                    owner._word_aligner_error = exc
                    raise
            return owner._word_aligner

    def fork_worker(self, default_cpu_threads: int) -> TranscriptionEngine:
        """A copy for one concurrent decode lane.

        A set ``cpu_threads`` is kept as is, so decode does not depend on how many lanes run;
        an unset one becomes ``default_cpu_threads``. The word aligner and the speech levels
        stay shared with this engine: built once under its lock, only read afterwards.
        """
        clone = copy.copy(self)
        clone._model = None
        clone._model_is_ours = False
        clone._loop_drop = None
        if clone.cpu_threads is None:
            clone.cpu_threads = default_cpu_threads
        clone.take_run_state()
        return clone

    def take_run_state(self) -> dict[str, list[Any]]:
        """The per-job reports gathered so far; this engine starts again from empty lists."""
        taken = {name: getattr(self, name) for name in _RUN_STATE}
        for name in _RUN_STATE:
            setattr(self, name, [])
        return taken

    def absorb_run_state(self, state: Mapping[str, list[Any]]) -> None:
        for name in _RUN_STATE:
            getattr(self, name).extend(state[name])

    def word_align_cache_path(
        self,
        project: EpisodeProject,
        cache_id: str,
        asr_cache: Path,
        aligner: WordAligner,
        words: list[TranscriptWord],
        audio: Path | None = None,
    ) -> Path:
        """Alignment cache beside the ASR cache: same audio/inputs key + aligner + Whisper's words.

        Keyed on the first stream when ``audio`` has several.
        """
        key = _decode.align_cache_key(
            aligner,
            words,
            multi_stream=audio is not None and has_several_audio_streams(audio),
        )
        return _cache_file(project, cache_id, f"{asr_cache.stem}.word_align_{key}.json")

    def speech_levels(self, project: EpisodeProject) -> SpeechLevels:
        """The evidence gate's track levels, built once per engine (one run or request).

        Transcription runs before ``align_tracks``, so only the own-track half of the gate
        applies here; ``reconcile_transcript`` re-flags with the full gate.
        """
        owner = self._owner
        with owner._build_lock:
            if owner._speech_levels is None:
                owner._speech_levels = SpeechLevels.for_project(
                    project, self.options, bleed_check=False
                )
            return owner._speech_levels

    def _align_words(
        self,
        project: EpisodeProject,
        job: TranscribeJob,
        transcript: Transcript,
        asr_cache: Path,
        *,
        use_cache: bool,
    ) -> dict[str, Any] | None:
        """Forced alignment (on when the aligner is installed); on any failure Whisper's times
        stay and the job is reported. Returns this job's report entry, None when alignment is off.
        """
        if not self.options.forced_alignment_enabled or not transcript.words:
            return None
        entry: dict[str, Any] = {"label": job.label, "track_id": job.track_id}
        self.forced_alignment_jobs.append(entry)
        hooks = _decode.AlignCacheHooks(
            load_aligner=self.load_word_aligner,
            cache_path=self.word_align_cache_path,
            read_cache=_decode.read_align_cache,
            write_cache=_write_align_cache,
        )
        return _decode.align_transcript_words(
            project, job, transcript, asr_cache, use_cache=use_cache, hooks=hooks, entry=entry
        )

    def transcribe_samples(
        self,
        samples: np.ndarray,
        *,
        language: str | None = "en",
        initial_prompt: str | None = None,
        vad_filter: bool = False,
        vad_parameters: Mapping[str, Any] | None = None,
    ) -> str:
        """What the model hears in 16 kHz mono ``samples`` taken alone, as one string.

        No earlier text to condition on (VAD optional): the model sees only this audio, so a
        sound that is not a word comes back as a filler or nothing. Temperature 0 only: the
        default fallback ladder samples from a shared random generator, so the same span
        could read as a word on one call and not on the next (#2632). Plain temperature 0
        can loop on a short filler ("Uh, uh, uh, ..."), hence the penalised retry.
        """
        self._require_supported_language(language)
        if self.backend == "whisper_cpp":
            return self._transcribe_samples_whisper_cpp(
                samples, language=language, initial_prompt=initial_prompt
            )
        return self._with_cpu_fallback(
            lambda: _decode.decode_samples_faster_whisper(
                self._get_model,
                samples,
                language=language,
                initial_prompt=initial_prompt,
                vad_filter=vad_filter,
                vad_parameters=vad_parameters,
            )
        )

    def _transcribe_samples_whisper_cpp(
        self, samples: np.ndarray, *, language: str | None, initial_prompt: str | None
    ) -> str:
        return _decode.decode_samples_whisper_cpp(
            self.model_size, samples, language=language, initial_prompt=initial_prompt
        )

    def _transcribe_file_whisper_cpp(
        self,
        audio_path: Path,
        language: str | None,
        *,
        initial_prompt: str | None,
        max_word_sec: float,
        progress_label: str | None,
        progress_task_id: str,
    ) -> Transcript:
        transcript, loop_drop = _decode.decode_file_whisper_cpp(
            self.model_size,
            audio_path,
            language,
            initial_prompt=initial_prompt,
            max_word_sec=max_word_sec,
            progress_label=progress_label,
            progress_task_id=progress_task_id,
        )
        self._loop_drop = loop_drop
        flag_anomalous_asr_durations(transcript.words, max_word_sec=max_word_sec)
        return transcript

    def transcribe_file(
        self,
        audio_path: Path,
        language: str | None = "en",
        *,
        initial_prompt: str | None = None,
        max_word_sec: float = DEFAULT_MAX_WORD_DURATION_SEC,
        progress_label: str | None = None,
        progress_task_id: str = "transcribe_audio",
    ) -> Transcript:
        self._require_supported_language(language)
        try:
            return self._with_cpu_fallback(
                lambda: self._transcribe_file(
                    audio_path,
                    language,
                    initial_prompt=initial_prompt,
                    max_word_sec=max_word_sec,
                    progress_label=progress_label,
                    progress_task_id=progress_task_id,
                )
            )
        finally:
            self._release_decode_model()

    def _transcribe_file(
        self,
        audio_path: Path,
        language: str | None,
        *,
        initial_prompt: str | None,
        max_word_sec: float,
        progress_label: str | None,
        progress_task_id: str,
    ) -> Transcript:
        if self.backend == "whisper_cpp":
            return self._transcribe_file_whisper_cpp(
                audio_path,
                language,
                initial_prompt=initial_prompt,
                max_word_sec=max_word_sec,
                progress_label=progress_label,
                progress_task_id=progress_task_id,
            )
        transcript, loop_drop = _decode.decode_file_faster_whisper(
            self._get_model(),
            self.options,
            audio_path,
            language,
            initial_prompt=initial_prompt,
            progress_label=progress_label,
            progress_task_id=progress_task_id,
        )
        self._loop_drop = loop_drop
        flag_anomalous_asr_durations(transcript.words, max_word_sec=max_word_sec)
        return transcript

    def transcribe_job(
        self,
        project: EpisodeProject,
        job: TranscribeJob,
        language: str | None = None,
        use_cache: bool = True,
        *,
        initial_prompt: str | None = None,
        max_word_sec: float = DEFAULT_MAX_WORD_DURATION_SEC,
        audio_sha256: str | None = None,
    ) -> Transcript:
        """Transcribe one job from its input-keyed cache, otherwise run ASR.

        use_cache=False skips the cache.
        """
        self._require_supported_language(language)
        sha = audio_sha256 or sha256_file(job.audio)
        transcript: Transcript | None = None
        self._loop_drop = None
        if use_cache:
            cache, transcript = self.read_asr_cache(
                project, job, language=language, initial_prompt=initial_prompt, audio_sha256=sha
            )
        else:
            cache = self.cache_path(
                project,
                job.cache_id,
                job.audio,
                language=language,
                initial_prompt=initial_prompt,
                audio_sha256=sha,
            )
        fresh = transcript is None
        if transcript is None:
            transcript = self.transcribe_file(
                job.audio,
                language=language,
                initial_prompt=initial_prompt,
                max_word_sec=max_word_sec,
                progress_label=job.label,
                progress_task_id=job.progress_task_id,
            )
        _flags.prepare_job_transcript(transcript, job, sha=sha, language=language)
        self._record_asr_loops(job)
        if fresh:
            # Whisper's own times (transcribe_file already flagged them with this
            # max_word_sec); alignment has its own cache, so the flag never re-runs Whisper.
            with _cache_publication_lock(project, cache):
                write_text_atomic(cache, transcript.model_dump_json(indent=2))
                _prune_asr_cache(project, cache)
        align_entry = self._align_words(project, job, transcript, cache, use_cache=use_cache)
        # Backstop on the final spans (aligned, or Whisper's where alignment was off/failed).
        flag_anomalous_asr_durations(
            transcript.words, max_word_sec=max_word_sec, track_id=job.track_id
        )
        evidence = self._evidence_for(project, job, transcript)
        if _flags.apply_job_silence_and_evidence(
            transcript, job, self.options, sha=sha, evidence=evidence, align_entry=align_entry
        ):
            self.silence_filter_skipped.append(job.label)
        return transcript

    def _record_asr_loops(self, job: TranscribeJob) -> None:
        if (drop := self._loop_drop) is None:
            return
        self.asr_loop_drops.append(drop.as_entry(job.label, job.track_id))

    def _evidence_for(
        self, project: EpisodeProject, job: TranscribeJob, transcript: Transcript
    ) -> SpeechLevels | None:
        """Track levels for the evidence gate, only when a scored word could need them.

        An extra-source job (``source_id``) is not the track's primary media, so its clock
        does not match the track levels; it gets no gate and its low scores never flag.
        """
        if not evidence_applies(transcript.words, self.options, source_id=job.source_id):
            return None
        return self.speech_levels(project)

    def transcribe_track(
        self,
        project: EpisodeProject,
        track_id: str,
        language: str | None = None,
        use_cache: bool = True,
        *,
        initial_prompt: str | None = None,
        max_word_sec: float = DEFAULT_MAX_WORD_DURATION_SEC,
    ) -> Transcript:
        return self.transcribe_job(
            project,
            track_transcribe_job(project, track_id),
            language=language,
            use_cache=use_cache,
            initial_prompt=initial_prompt,
            max_word_sec=max_word_sec,
        )

    def transcribe_all_dialogue(
        self,
        project: EpisodeProject,
        language: str | None = None,
        *,
        initial_prompt: str | None = None,
        progress: ProgressReporter | None = None,
        max_word_sec: float = DEFAULT_MAX_WORD_DURATION_SEC,
        jobs: list[TranscribeJob] | None = None,
        audio_hashes: dict[TranscriptKey, str] | None = None,
        use_cache: bool = True,
    ) -> list[Transcript]:
        self._require_supported_language(language)
        job_list = dialogue_transcribe_jobs(project) if jobs is None else jobs
        return _jobs.run_dialogue_jobs(
            self,
            job_list,
            self._concurrent_workers(len(job_list)),
            lambda engine, job: engine.transcribe_job(
                project,
                job,
                language=language,
                initial_prompt=initial_prompt,
                max_word_sec=max_word_sec,
                audio_sha256=(audio_hashes or {}).get(job.key),
                use_cache=use_cache,
            ),
            progress=progress,
            run_concurrently=run_jobs_concurrently,
        )

    def _concurrent_workers(self, job_count: int) -> int:
        workers = transcribe_worker_count(self.model_size, job_count, self.cpu_threads)
        return 1 if workers > 1 and self._choose_placement().device != "cpu" else workers

    def merge_transcripts(self, project: EpisodeProject) -> CombinedTranscript:
        return merge_project_transcripts(project)
