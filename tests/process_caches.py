"""Registry of process-wide caches under ``src/`` and how tests treat each.

A cache is an ``lru_cache`` function or a module-level ``util.bounded_cache.BoundedCache``.

A cache whose key omits the state a test patches (Silero availability, which
manifest file to read, a mocked probe result) leaks that state to every later
test in the same pytest-xdist worker. ``ISOLATED`` caches are cleared around
every test by the autouse fixture in ``conftest.py``. ``SHARED`` caches key on
every input they read, so a stale entry cannot answer a different question and
clearing would only cost recompute time. ``tests/test_process_caches.py`` fails
when a cache is added to ``src/`` without being listed in one of the two.
"""

from __future__ import annotations

from importlib import import_module
from typing import Any

from podcast_mcp.engines.decode_memo import DecodeMemo
from podcast_mcp.engines.track_evidence import RetainedEvidence
from podcast_mcp.util.bounded_cache import BoundedCache

ISOLATED: dict[str, str] = {
    "podcast_mcp.services.collaboration.guest_audio:_DRAWN": (
        "Keyed by project file revision and share row; tests rewrite published snapshots in place."
    ),
    "podcast_mcp.export.presets:_engine_for": (
        "Keyed by the admitted FFmpeg pair and file stamp; tests patch encoder/muxer listings "
        "without changing that stamp and must start with fresh capability evidence."
    ),
    "podcast_mcp.export.render_record:_SHA256_CACHE": (
        "Keyed by resolved path, size, mtime_ns and ctime_ns; cleared so tests stubbing file hashing stay isolated."
    ),
    "podcast_mcp.services.record.inbox.cipher:_backend_has_mlkem": (
        "Whether cryptography's backend has ML-KEM; tests patch the key class to simulate a "
        "backend without it and must not leave that answer behind."
    ),
    "podcast_mcp.engines.gate_fill:_COMFORT_SPECTRA": (
        "Tests can instrument the source spectrum measurement without changing the media."
    ),
    "podcast_mcp.engines.windowed_rms:_RESAMPLED_TOTAL_CACHE": (
        "Keyed by (from_rate, rate, size, locality); cleared between tests for isolation."
    ),
    "podcast_mcp.engines.ffmpeg.probe:_cached_audio_extent": (
        "Tests replace packet subprocess output and deadlines without changing file revisions."
    ),
    "podcast_mcp.engines.video_encoder_tier:_ENCODER_TIER_CACHE": (
        "Keyed by FFmpeg binary SHA-256 and host kernel; tests patch listed encoders or "
        "process.run without changing the binary hash and must start empty."
    ),
    "podcast_mcp.services.media.object_store_cors:_cache": (
        "Keyed by store host and origin with a TTL; tests stub the probe and expect a fresh answer."
    ),
    "podcast_mcp.services.record.room_clock:_read_boot": (
        "Key is empty; the value depends on the host kernel, which tests patch."
    ),
    "podcast_mcp.services.record.service:_SID_CACHE": (
        "Keyed by workspace path with a half-second TTL; a test that reuses a path must not see "
        "the previous test's session id."
    ),
    "podcast_mcp.services.document.play_cache:_SCAN_MEMO": (
        "Keyed by the play-cache directory's device and inode; a test that patches eviction ages "
        "or caps must not inherit another test's skipped-scan answer."
    ),
    "podcast_mcp.engines.vad_silero:_cached_vad": (
        "Key is empty; the value depends on is_available(), which tests patch."
    ),
    "podcast_mcp.util.asset_sources:_read_manifest": (
        "Key is empty; the value depends on contracts_dir(), which tests patch."
    ),
    "podcast_mcp.util.ffmpeg_policy:_cached_ffmpeg_policy": (
        "Key is empty; the value depends on contracts_dir(), which tests patch."
    ),
    "podcast_mcp.util.hardware:_probed": (
        "Key is empty; the value depends on the providers, nvidia-smi and cgroup files tests patch."
    ),
    "podcast_mcp.util.workspace_admission:_linux_statx": (
        "Key is empty; tests replace ctypes.CDLL, which resolves the process's statx symbol."
    ),
    "podcast_mcp.engines.media_probe:_cached_media_probe": (
        "Tests mock the probe result for a path another test may probe for real."
    ),
    "podcast_mcp.engines.cleanup_detection:_EVIDENCE": (
        "File revision keyed; tests replace source media and patch measurements."
    ),
    "podcast_mcp.edits.recording_slices:_BASELINES": (
        "Keyed by path and a stat revision, as _FILE_PROFILES is"
    ),
    "podcast_mcp.engines.level_profile:_FILE_PROFILES": (
        "Keyed by path and a stat revision (inode, size, mtime); a different file written at the "
        "same path inside one clock tick would read the earlier profile, so each test starts "
        "empty (#2269)."
    ),
    "podcast_mcp.engines.dynamics_calibration:_FILE_F0_CACHE": (
        "Keyed by path and a stat revision (inode, size, mtime); a different file written at the "
        "same path inside one clock tick would read the earlier F0 estimate, so each test starts "
        "empty (#5580)."
    ),
    "podcast_mcp.services.media._see_through:_looked_at": (
        "Keyed by path and a stat revision; a different picture written at the same path inside one "
        "clock tick would read the earlier answer, so each test starts empty (#6037)."
    ),
    "podcast_mcp.services.pipeline.project_settings:_saved_at": (
        "Keyed by path and a FileStamp; a different project written at the same path inside one "
        "clock tick would read the earlier saved room-tone switch, so each test starts empty (#7505)."
    ),
    "podcast_mcp.engines.decode_memo:_MEMO": (
        "Keyed by path and a stat stamp; tests patch the decoder and rewrite fixtures at the same "
        "path inside one clock tick, so each test starts empty (#2359)."
    ),
    "podcast_mcp.engines.track_evidence:_RETAINED": (
        "Keyed by the track's tree and the stat stamp of its sources; tests patch the evaluator and "
        "rewrite fixtures at the same path inside one clock tick, so each test starts empty."
    ),
    "podcast_mcp.edits.verdict_cache:_STORE": (
        "Entries are keyed by the project's clips, words, media revisions and settings; a test "
        "that edits any of them behind the key's back must not see another test's verdict (#1958)."
    ),
    "podcast_mcp.engines.render_clock:_NATIVE_FORMATS": (
        "Tests count the probe spawns of a render and expect the first one to probe."
    ),
    "podcast_mcp.engines.speaker_id:_content_digest": (
        "Keyed by path and a stat revision (inode, size, mtime); a test that rewrites a stem at the "
        "same path inside one clock tick would read the earlier digest, so each test starts empty "
        "(#4578)."
    ),
    "podcast_mcp.services.media.copy_sound:_FOUND": (
        "Keyed by the content of two audio files; tests replace the comparison on the same "
        "fixture audio, so each test starts empty (#6041)."
    ),
    "podcast_mcp.util.fingerprint:_sha256_at": (
        "Keyed by resolved path and file_stamp; tests patch the hasher and rewrite fixtures at the "
        "same path inside one clock tick, so each test starts empty."
    ),
    "podcast_mcp.engines.utterance_runs:_MERGED_ROWS_CACHE": (
        "Keyed by words revision, transcript identities, and track speakers; a test that patches "
        "the merge must not read an earlier test's rows."
    ),
    "podcast_mcp.services.document.track_topology:_PAIRS": (
        "Keyed by track ids, levels and a digest of the samples; tests patch and count the "
        "classifier on the same fixture audio, so each test starts empty (#6632)."
    ),
    "podcast_mcp.project.store:_INDEX_CACHE": (
        "Keyed by resolved index path and file_stamp; tests rewrite or corrupt history/index.json "
        "within one clock tick and must start empty."
    ),
    "podcast_mcp.project.store:_SNAPSHOT_MATCH_CACHE": (
        "Keyed by resolved snapshot path, file_stamp and workspace; tests rewrite or remove "
        "snapshot files within one clock tick and must start empty."
    ),
    "podcast_mcp.services.document_sync.projection_mapper:_MAPPED_RECORDING_CACHE": (
        "Keyed by recording words, clip clocks, heard spans and utterances; tests patch "
        "mapper/row helpers and must start empty."
    ),
    "podcast_mcp.services.document_sync.snapshot_cache:_DEFAULTS_DIGEST_CACHE": (
        "Keyed by defaults path, whisper model and cache dir; tests patch defaults loaders "
        "and must start empty."
    ),
    "podcast_mcp.services.collaboration.transcript_words:_RECORDING_WORDS_CACHE": (
        "Keyed by recording key, packed words, unsure rule and ordinals; tests patch "
        "facts_rev or word helpers and must start empty."
    ),
}

SHARED: dict[str, str] = {
    "podcast_mcp.services.remote_mcp.tools:_document_command_tool_schema": (
        "Takes no input; built from the command models."
    ),
    "podcast_mcp.services.app.workspace:_READING": (
        "Keyed by the project file, its folder's generation and its stamp; nobody changes a value."
    ),
    "podcast_mcp.edits.unsure_words:unsure_predicate": "Pure function of the threshold.",
    "podcast_mcp.util.text:lexicon_form": "Pure function of text; reads no mutable state.",
    "podcast_mcp.services.collaboration.transcript_words:_facts_held": (
        "Keyed by the packed words, the cut words' places and the unsure rule."
    ),
    "podcast_mcp.models.video:_defaults": "Keyed by model class; a class's field defaults never change.",
    "podcast_mcp.services.media._video_render_captions:_timed_lines": (
        "Keyed by the whole caption script it splits."
    ),
    "podcast_mcp.services.media._video_file_check:_QUICK_FP": (
        "Keyed by path and the full stat identity (device, inode, size, mtime, ctime)."
    ),
    "podcast_mcp.services.record.live_place:_PLACES": (
        "Keyed by the workspace, the takes' places, every clip and the edits of the log."
    ),
    "podcast_mcp.project.history.held_writes:at": (
        "A new one for each approval, which it doesn't outlive."
    ),
    "podcast_mcp.util.binaries:_PAIR_CACHE": (
        "Keyed by the selectors, PATH, working directory and the stat identity of every candidate."
    ),
    "podcast_mcp.project.store:_VOCABULARY_CACHE": "Keyed by the project and history file signatures.",
    "podcast_mcp.config.defaults:_PARSED_DEFAULTS": "Keyed by path; a hit also compares the file's bytes.",
    "podcast_mcp.util.host_prefs:_PARSED_HOST_PREFS": "Keyed by path; a hit also compares the file's text.",
    "podcast_mcp.services.media.waveform:_INDEX": "Keyed by project path and file revision.",
    "podcast_mcp.services.media.waveform:_META": "Keyed by pyramid path and content key.",
    "podcast_mcp.services.media.waveform:_PCM": "Keyed by media path, content key and block.",
    "podcast_relay.offline:_static_text": "Keyed by file name; static package asset.",
    "podcast_mcp.util.model_manifest:_sha256_for": "Keyed by path, size and mtime.",
    "podcast_mcp.util.timeline_zoom:load_timeline_zoom": "Static contract file in the repo.",
    "podcast_mcp.engines.bleed_echo:_cached_profiles": "Keyed by every profile input.",
    "podcast_mcp.engines.debleed_spectral:_tap_pairs_match_einsum": (
        "No key; the answer depends only on the numpy build."
    ),
    "podcast_mcp.engines.asr_silence:_cached_silent_fraction": "Keyed by every input.",
    "podcast_mcp.engines.session_timeline:_build_index": "Keyed by the full clip tuple.",
    "podcast_mcp.util.dsp:_band_gain_curve": (
        "Pure function of (size, sample_rate, band) returning a read-only array."
    ),
    "podcast_mcp.util.dsp:next_fast_len": "Pure math function of integer target length.",
    "podcast_mcp.util.voicing:_hum_basis": (
        "Pure function of (n, sample_rate) returning read-only FFT hum basis arrays."
    ),
    "podcast_mcp.util.voicing:_yin_lags": "Pure function of tau_max returning a read-only lag grid.",
    "podcast_mcp.edits.join_cost_spectral:_mel_filterbank": "Pure function of (sr, n_fft).",
    "podcast_mcp.edits.join_cost_spectral:_lsf_unit_grid": (
        "Pure function of n_fft returning read-only angle and unit-circle arrays."
    ),
    "podcast_mcp.edits.join_cost_spectral:hann_window": (
        "Pure function of window length returning a read-only array."
    ),
    "podcast_mcp.edits.join_cost_spectral:_dct_matrix": (
        "Pure function of (n_mfcc, n_m) returning a read-only DCT-II matrix."
    ),
    "podcast_mcp.edits.join_cost_spectral:_rfft_freqs": (
        "Pure function of (n_fft, sr) returning a read-only frequency grid."
    ),
    "podcast_mcp.engines.copy_timbre:_smoothing_matrix": "Pure function of the band width.",
    "podcast_mcp.services.collaboration.share_playback:_review_versions_at_revision": (
        "Keyed by project path and file revision."
    ),
    "podcast_mcp.services.document.play_headroom:_stem_mix_trim_db": "Keyed by stems and ceiling.",
    "podcast_mcp.engines.room_tone_floor:_track_floor": (
        "Keyed by path and file revision; reads only the decoded audio, never VAD."
    ),
    "podcast_mcp.engines.gate_fill:_detect": (
        "Keyed by path and file revision; reads only the decoded audio."
    ),
    "podcast_mcp.engines.room_tone_synth:_analyse": (
        "Keyed by path, file revision and the basis; reads only the decoded audio."
    ),
    "podcast_mcp.services.remote_mcp.tools:_arguments_model": (
        "Keyed by the handler function itself; a patched handler is a new key."
    ),
    "podcast_mcp.services.remote_mcp.tools:_request_models": (
        "Builds a dict of the guest request model classes, which are static."
    ),
    "podcast_mcp.gui.routes.handoff:_click_root": (
        "Keyed by the Typer app object; the click command tree it builds is static."
    ),
}


def _resolve(ref: str) -> Any:
    module, name = ref.split(":")
    return getattr(import_module(module), name)


def reset_isolated_caches() -> None:
    for ref in ISOLATED:
        cached: Any = _resolve(ref)
        if isinstance(cached, BoundedCache | DecodeMemo | RetainedEvidence):
            cached.clear()
        else:
            cached.cache_clear()
