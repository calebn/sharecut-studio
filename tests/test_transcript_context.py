from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from podcast_mcp.project.transcript_context import (
    DEFAULT_PROMPT_PRIMER,
    TranscriptContext,
    context_from_dict,
    load_transcript_context,
)


def test_vocabulary_edit_marks_existing_transcript_stale(minimal_project: Path) -> None:
    from podcast_mcp.models import Transcript
    from podcast_mcp.services.app.workspace import ProjectWorkspace
    from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService

    ws = ProjectWorkspace.open(minimal_project)
    ws.project.transcripts = [Transcript(track_id="host", words=[])]
    svc = TranscriptPrecorrectService(ws)
    result = svc.set_vocabulary(terms=["Kaczynski"], guest_names=["Alice"], base_revision=None)
    assert result["needs_retranscription"] is True
    assert "Kaczynski" in svc.load_context().initial_prompt_text()
    assert (
        svc.set_vocabulary(
            terms=["Kaczynski"], guest_names=["Alice"], base_revision=result["revision"]
        )
        == result
    )


def test_vocabulary_rejects_terms_outside_whisper_prompt(minimal_project: Path) -> None:
    from podcast_mcp.services.app.workspace import ProjectWorkspace
    from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService

    svc = TranscriptPrecorrectService(ProjectWorkspace.open(minimal_project))
    with pytest.raises(ValueError, match="prompt limit"):
        svc.set_vocabulary(
            terms=[str(index) + "a" * 99 for index in range(5)], guest_names=[], base_revision=None
        )
    assert svc.get_vocabulary()["terms"] == []


def test_vocabulary_save_allowed_below_primer_length_when_it_fits(
    minimal_project: Path,
) -> None:
    """A limit under the primer's 27 chars must not reject every save (#804 item 3)."""
    from podcast_mcp.services.app.workspace import ProjectWorkspace
    from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService

    ws = ProjectWorkspace.open(minimal_project)
    TranscriptContext(transcribe={"initial_prompt_max_chars": 10}).save(ws.project.workspace_path())
    svc = TranscriptPrecorrectService(ws)
    result = svc.set_vocabulary(
        terms=["Alpha"], guest_names=[], base_revision=svc.get_vocabulary()["revision"]
    )
    assert result["terms"] == ["Alpha"]


def test_vocabulary_save_allowed_with_empty_vocabulary_below_primer_length(
    minimal_project: Path,
) -> None:
    """An empty vocabulary always fits (nothing to truncate) regardless of the limit."""
    from podcast_mcp.services.media.transcript_precorrect import _ensure_prompt_covers_vocabulary

    ctx = TranscriptContext(transcribe={"initial_prompt_max_chars": 5})
    _ensure_prompt_covers_vocabulary(ctx)  # must not raise


def test_vocabulary_save_still_rejected_when_it_actually_overflows_a_low_limit(
    minimal_project: Path,
) -> None:
    from podcast_mcp.services.app.workspace import ProjectWorkspace
    from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService

    ws = ProjectWorkspace.open(minimal_project)
    TranscriptContext(transcribe={"initial_prompt_max_chars": 5}).save(ws.project.workspace_path())
    svc = TranscriptPrecorrectService(ws)
    with pytest.raises(ValueError, match="prompt limit"):
        svc.set_vocabulary(
            terms=["Kaczynski"], guest_names=[], base_revision=svc.get_vocabulary()["revision"]
        )


def test_context_update_merges_latest_vocabulary(minimal_project: Path) -> None:
    from podcast_mcp.services.app.workspace import ProjectWorkspace
    from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService

    first = TranscriptPrecorrectService(ProjectWorkspace.open(minimal_project))
    second = TranscriptPrecorrectService(ProjectWorkspace.open(minimal_project))
    first.set_vocabulary(terms=["A"], guest_names=[], base_revision=None)
    second.update_context(values={"show_title": "Episode"}, terms=["B"])
    assert first.get_vocabulary()["terms"] == ["A", "B"]


def test_context_from_dict_initial_prompt() -> None:
    ctx = context_from_dict(
        {
            "show_title": "My Show",
            "terms": ["Guest Name"],
            "guest_names": ["Alice"],
        }
    )
    prompt = ctx.initial_prompt_text(max_chars=200)
    assert prompt is not None
    assert "My Show" in prompt
    assert "Guest Name" in prompt
    assert "Alice" in prompt


def test_load_transcript_context_merges_episode(tmp_path: Path) -> None:
    (tmp_path / "show_glossary.yaml").write_text(
        yaml.safe_dump({"show_title": "Show A", "terms": ["Term A"]}),
        encoding="utf-8",
    )
    (tmp_path / "transcript_context.yaml").write_text(
        yaml.safe_dump({"guest_names": ["Bob"]}),
        encoding="utf-8",
    )
    ctx = load_transcript_context(tmp_path)
    assert ctx.show_title == "Show A"
    assert "Term A" in ctx.terms
    assert "Bob" in ctx.guest_names


def test_load_transcript_context_merges_nested_speaker_id(tmp_path: Path) -> None:
    (tmp_path / "show_glossary.yaml").write_text(
        yaml.safe_dump({"analysis": {"speaker_id": {"auto_suppress": True}}}),
        encoding="utf-8",
    )
    ctx = load_transcript_context(tmp_path)
    assert ctx.speaker_id.auto_suppress is True
    # Sibling keys from the shipped transcript_glossary.yaml survive the nested merge.
    assert ctx.speaker_id.mode == "auto"


def test_load_transcript_context_keeps_underscore_transcribe_keys(tmp_path: Path) -> None:
    (tmp_path / "show_glossary.yaml").write_text(
        yaml.safe_dump({"transcribe": {"_vendor_hint": "x"}}),
        encoding="utf-8",
    )
    ctx = load_transcript_context(tmp_path)
    assert ctx.transcribe.get("_vendor_hint") == "x"


def test_replacements_sorted_longest_first() -> None:
    ctx = context_from_dict(
        {
            "replacements": [
                {"match": "foo", "replace": "a"},
                {"match": "foo bar", "replace": "b"},
            ]
        }
    )
    assert ctx.replacements[0].match == "foo bar"


def test_context_roundtrip_save(tmp_path: Path) -> None:
    ctx = TranscriptContext(show_title="Test", terms=["One"])
    path = ctx.save(tmp_path)
    assert path.is_file()
    loaded = load_transcript_context(tmp_path)
    assert loaded.show_title == "Test"
    assert loaded.terms == ["One"]


def test_initial_prompt_disabled_and_truncated() -> None:
    ctx = TranscriptContext(
        show_title="Show",
        terms=["a" * 200],
        transcribe={"initial_prompt": False},
    )
    assert ctx.initial_prompt_text() is None

    ctx2 = TranscriptContext(
        show_title="Show",
        terms=[f"term{i}" for i in range(30)],
        transcribe={"initial_prompt_max_chars": 40},
    )
    prompt = ctx2.initial_prompt_text()
    assert prompt is not None
    assert len(prompt) <= 40


def test_initial_prompt_never_truncates_primer_mid_word() -> None:
    """A budget under the primer's length sends vocabulary alone, never a cut primer."""
    ctx = TranscriptContext(
        terms=["Kaczynski"], transcribe={"initial_prompt_max_chars": len(DEFAULT_PROMPT_PRIMER) - 1}
    )
    assert ctx.initial_prompt_text() == "Kaczynski"

    empty = TranscriptContext(
        transcribe={"initial_prompt_max_chars": len(DEFAULT_PROMPT_PRIMER) - 1}
    )
    assert empty.initial_prompt_text() is None


def test_initial_prompt_vocabulary_truncated_flag() -> None:
    fits = TranscriptContext(terms=["Kaczynski"])
    assert fits.initial_prompt_vocabulary_truncated() is False

    overflows = TranscriptContext(terms=["a" * 380], transcribe={"initial_prompt_max_chars": 400})
    assert overflows.initial_prompt_vocabulary_truncated() is True
    # The primer survives whole even though vocabulary was cut.
    assert overflows.initial_prompt_text().startswith(DEFAULT_PROMPT_PRIMER)

    disabled = TranscriptContext(
        terms=["a" * 380], transcribe={"initial_prompt": False, "initial_prompt_max_chars": 400}
    )
    assert disabled.initial_prompt_vocabulary_truncated() is False


def test_default_prompt_primer_is_27_characters() -> None:
    """Pins the length docs/transcript-workflow.md cites (#804: it was documented as 28)."""
    assert len(DEFAULT_PROMPT_PRIMER) == 27


@pytest.mark.parametrize(
    ("limit", "expected_prompt", "expected_truncated"),
    [
        (0, None, True),
        (10, "Alpha", True),
        # The primer alone (27 chars) does not fit at 26, so vocabulary is sent on its
        # own; "Alpha, Beta" (11 chars) fits whole here and must not be cut (#804 item 2).
        (26, "Alpha, Beta", False),
        # room == max_chars - len(primer) - 1 == -1: the old code sliced with a negative
        # index and cut the last character of the last term instead of dropping it (#804
        # item 1).
        (27, DEFAULT_PROMPT_PRIMER, True),
        # room == 0: no vocabulary character fits alongside the primer.
        (28, DEFAULT_PROMPT_PRIMER, True),
        (400, f"{DEFAULT_PROMPT_PRIMER} Alpha, Beta", False),
    ],
)
def test_initial_prompt_fit_matrix(limit, expected_prompt, expected_truncated) -> None:
    ctx = TranscriptContext(terms=["Alpha", "Beta"], transcribe={"initial_prompt_max_chars": limit})
    assert ctx.initial_prompt_text() == expected_prompt
    assert ctx.initial_prompt_vocabulary_truncated() is expected_truncated


def test_initial_prompt_drops_a_term_longer_than_the_room_entirely() -> None:
    """No comma to cut at: the term must be dropped whole, never cut mid-word (#804)."""
    term = "Supercalifragilisticexpialidocious"
    ctx = TranscriptContext(terms=[term], transcribe={"initial_prompt_max_chars": 35})
    assert ctx.initial_prompt_text() == DEFAULT_PROMPT_PRIMER
    assert ctx.initial_prompt_vocabulary_truncated() is True


def test_initial_prompt_empty_vocabulary_is_never_reported_truncated() -> None:
    ctx = TranscriptContext(transcribe={"initial_prompt_max_chars": 27})
    assert ctx.initial_prompt_text() == DEFAULT_PROMPT_PRIMER
    assert ctx.initial_prompt_vocabulary_truncated() is False


def test_initial_prompt_vocabulary_that_fits_exactly_is_sent_whole() -> None:
    # room == len("Alpha, Beta") == 11 exactly, at max_chars 27 + 1 + 11.
    ctx = TranscriptContext(terms=["Alpha", "Beta"], transcribe={"initial_prompt_max_chars": 39})
    assert ctx.initial_prompt_text() == f"{DEFAULT_PROMPT_PRIMER} Alpha, Beta"
    assert ctx.initial_prompt_vocabulary_truncated() is False


def test_parse_replacements_and_skip_spans_skips_invalid() -> None:
    from podcast_mcp.project.transcript_context import context_from_dict

    ctx = context_from_dict(
        {
            "replacements": ["bad", {"match": "", "replace": "x"}, {"match": "ok", "replace": "y"}],
            "skip_spans": ["bad", {"start_sec": 1.0, "end_sec": 2.0, "reason": "noise"}],
        }
    )
    assert len(ctx.replacements) == 1
    assert ctx.replacements[0].match == "ok"
    assert len(ctx.skip_spans) == 1


def test_speaker_id_config_roundtrip(tmp_path: Path) -> None:
    ctx = TranscriptContext()
    ctx.speaker_id = ctx.speaker_id.__class__(
        mode="auto",
        expected_speaker_count=3,
        speaker_count_source="user",
        max_speaker_gap_sec=0.4,
    )
    ctx.save(tmp_path)
    loaded = load_transcript_context(tmp_path)
    assert loaded.speaker_id.mode == "auto"
    assert loaded.speaker_id.expected_speaker_count == 3
    assert loaded.speaker_id.speaker_count_source == "user"
    assert loaded.speaker_id.max_speaker_gap_sec == 0.4


def test_cross_track_max_word_duration_matches_asr_default() -> None:
    from podcast_mcp.engines.analysis_policy import AnalysisPolicy
    from podcast_mcp.engines.asr_timing import DEFAULT_MAX_WORD_DURATION_SEC
    from podcast_mcp.project.transcript_context import CrossTrackConfig

    assert CrossTrackConfig().max_word_duration_sec == DEFAULT_MAX_WORD_DURATION_SEC
    assert AnalysisPolicy().max_word_audibility_sec == DEFAULT_MAX_WORD_DURATION_SEC


def test_vocabulary_needs_retranscription_only_for_mismatched_transcripts(
    minimal_project: Path,
) -> None:
    from podcast_mcp.models import Transcript
    from podcast_mcp.services.app.workspace import ProjectWorkspace
    from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService

    ws = ProjectWorkspace.open(minimal_project)
    ws.project.transcripts = []
    svc = TranscriptPrecorrectService(ws)
    saved = svc.set_vocabulary(terms=["Kaczynski"], guest_names=[], base_revision=None)
    assert saved["needs_retranscription"] is False
    ws.project.transcripts = [
        Transcript(track_id="host", words=[], vocabulary_revision=saved["revision"])
    ]
    assert svc.get_vocabulary()["needs_retranscription"] is False
    ws.project.transcripts.append(Transcript(track_id="guest", words=[]))
    assert svc.get_vocabulary()["needs_retranscription"] is True


def test_vocabulary_lists_edited_tracks_once(minimal_project: Path) -> None:
    from podcast_mcp.models import Transcript
    from podcast_mcp.services.app.workspace import ProjectWorkspace
    from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService

    ws = ProjectWorkspace.open(minimal_project)
    ws.project.transcripts = [
        Transcript(track_id="host", words=[], user_edited=True),
        Transcript(track_id="host", source_id="b", words=[], user_edited=True),
        Transcript(track_id="guest", words=[]),
    ]
    assert TranscriptPrecorrectService(ws).get_vocabulary()["edited_tracks"] == ["host"]


def test_vocabulary_save_rejects_stale_base_revision(minimal_project: Path) -> None:
    from podcast_mcp.services.app.workspace import ProjectWorkspace
    from podcast_mcp.services.media.transcript_precorrect import (
        TranscriptPrecorrectService,
        VocabularyConflictError,
    )

    first = TranscriptPrecorrectService(ProjectWorkspace.open(minimal_project))
    second = TranscriptPrecorrectService(ProjectWorkspace.open(minimal_project))
    base = first.get_vocabulary()["revision"]
    first.set_vocabulary(terms=["A"], guest_names=[], base_revision=base)
    with pytest.raises(VocabularyConflictError):
        second.set_vocabulary(terms=["B"], guest_names=[], base_revision=base)
    assert first.get_vocabulary()["terms"] == ["A"]


def test_full_prompt_text_matches_untruncated_initial_prompt() -> None:
    ctx = TranscriptContext(show_title=" Show ", terms=["A", "A", " B "], guest_names=["C"])
    assert ctx.full_prompt_text() == "Show, A, B, C"
    assert ctx.initial_prompt_text() == f"{DEFAULT_PROMPT_PRIMER} Show, A, B, C"


def test_initial_prompt_primed_even_without_vocabulary() -> None:
    """#769: an empty vocabulary must not send Whisper no prompt at all.

    A bare comma-joined vocabulary list, or no prompt, can decode its first
    window unpunctuated; with condition_on_previous_text on that style then
    persists for the whole track. A punctuated primer is always sent.
    """
    ctx = TranscriptContext()
    assert ctx.full_prompt_text() == ""
    assert ctx.initial_prompt_text() == DEFAULT_PROMPT_PRIMER


def test_vocabulary_saves_long_lists_when_prompting_disabled(minimal_project: Path) -> None:
    from podcast_mcp.services.app.workspace import ProjectWorkspace
    from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService

    ws = ProjectWorkspace.open(minimal_project)
    TranscriptContext(transcribe={"initial_prompt": False}).save(ws.project.workspace_path())
    svc = TranscriptPrecorrectService(ws)
    terms = [str(index) + "a" * 99 for index in range(5)]
    result = svc.set_vocabulary(
        terms=terms, guest_names=[], base_revision=svc.get_vocabulary()["revision"]
    )
    assert result["terms"] == terms


def test_context_update_dedupes_without_new_revision(minimal_project: Path) -> None:
    from podcast_mcp.services.app.workspace import ProjectWorkspace
    from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService

    svc = TranscriptPrecorrectService(ProjectWorkspace.open(minimal_project))
    svc.update_context(terms=["A"])
    revision = svc.get_vocabulary()["revision"]
    svc.update_context(terms=[" A "])
    assert svc.get_vocabulary()["terms"] == ["A"]
    assert svc.get_vocabulary()["revision"] == revision


def test_context_update_validates_entry_length(minimal_project: Path) -> None:
    from podcast_mcp.services.app.workspace import ProjectWorkspace
    from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService

    svc = TranscriptPrecorrectService(ProjectWorkspace.open(minimal_project))
    with pytest.raises(ValueError, match="Vocabulary allows up to"):
        svc.update_context(terms=["x" * 101])


def test_context_lock_is_reentrant_and_under_artifacts(tmp_path: Path) -> None:
    from podcast_mcp.project.transcript_context import context_lock
    from podcast_mcp.util.file_locks import shared_file_lock
    from podcast_mcp.util.project_state import transcript_context_lock_path

    path = transcript_context_lock_path(tmp_path)
    assert path.parent == (tmp_path / "artifacts").resolve()
    with context_lock(tmp_path) as held:
        assert held is shared_file_lock(path)
        # Re-enters the same instance while already held (TranscriptContext.save does this).
        TranscriptContext(terms=["A"]).save(tmp_path)
    saved = yaml.safe_load((tmp_path / "transcript_context.yaml").read_text())
    assert saved["terms"] == ["A"]
    assert not (tmp_path / "transcript_context.yaml.lock").exists()


def test_context_lock_times_out_after_context_lock_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import threading

    from filelock import Timeout

    import podcast_mcp.project.transcript_context as tc_module

    monkeypatch.setattr(tc_module, "CONTEXT_LOCK_TIMEOUT_SEC", 0.05)
    started = threading.Event()
    release = threading.Event()

    def hold() -> None:
        with tc_module.context_lock(tmp_path):
            started.set()
            release.wait(timeout=5)

    thread = threading.Thread(target=hold)
    thread.start()
    try:
        assert started.wait(timeout=5)
        with pytest.raises(Timeout):
            with tc_module.context_lock(tmp_path):
                pass
    finally:
        release.set()
        thread.join(timeout=5)


@pytest.mark.parametrize("enabled", [True, False])
def test_transcription_vocabulary_snapshot(enabled):
    ctx = TranscriptContext(
        terms=["Kaczynski"],
        vocabulary_revision="revision-one",
        transcribe={"initial_prompt": enabled},
    )
    snapshot = ctx.transcription_vocabulary()
    ctx.terms = ["Changed"]
    ctx.vocabulary_revision = "revision-two"
    assert snapshot.initial_prompt == (f"{DEFAULT_PROMPT_PRIMER} Kaczynski" if enabled else None)
    assert snapshot.revision == "revision-one"


@pytest.mark.parametrize("method", ["set_context", "update_context", "set_vocabulary"])
def test_context_service_wraps_busy_lock(minimal_project, monkeypatch, method):
    from contextlib import contextmanager

    from filelock import Timeout

    import podcast_mcp.services.media.transcript_precorrect as module
    from podcast_mcp.services.app.workspace import ProjectWorkspace
    from podcast_mcp.util.project_state import TRANSCRIPT_CONTEXT_BUSY_MESSAGE

    @contextmanager
    def busy(_workspace):
        raise Timeout("/secret/transcript_context.yaml.lock")
        yield

    monkeypatch.setattr(module, "context_lock", busy)
    service = module.TranscriptPrecorrectService(ProjectWorkspace.open(minimal_project))
    kwargs = {
        "set_context": {"ctx": TranscriptContext()},
        "update_context": {"terms": ["A"]},
        "set_vocabulary": {"terms": ["A"], "guest_names": [], "base_revision": None},
    }[method]
    with pytest.raises(module.TranscriptContextBusyError) as error:
        getattr(service, method)(**kwargs)
    assert str(error.value) == TRANSCRIPT_CONTEXT_BUSY_MESSAGE
    assert isinstance(error.value.__cause__, Timeout)
    assert not service.load_context().terms


def test_context_vocabulary_removal_merges_then_adds_then_removes(minimal_project):
    from podcast_mcp.services.app.workspace import ProjectWorkspace
    from podcast_mcp.services.media.transcript_precorrect import TranscriptPrecorrectService

    svc = TranscriptPrecorrectService(ProjectWorkspace.open(minimal_project))
    svc.update_context(terms=["Old"], guest_names=["Ada"])
    svc.update_context(
        values={"terms": ["File"], "show_title": "Show"},
        terms=["New", "File"],
        remove_terms=[" File "],
        remove_guest_names=["Ada"],
    )
    ctx = svc.get_context()
    assert ctx["terms"] == ["New"]
    assert ctx["guest_names"] == []
    assert ctx["show_title"] == "Show"
    revision = svc.get_vocabulary()["revision"]
    svc.update_context(remove_terms=["Absent"])
    assert svc.get_vocabulary()["revision"] == revision


def test_load_transcript_context_honors_pipeline_defaults_with_glossary_precedence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # 1. In-memory defaults override shipped defaults.
    ctx_defaults = load_transcript_context(
        tmp_path,
        defaults={
            "analysis": {
                "speaker_id": {
                    "mode": "never",
                    "bleed_word_threshold": 12,
                }
            }
        },
    )
    assert ctx_defaults.speaker_id.mode == "never"
    assert ctx_defaults.speaker_id.bleed_word_threshold == 12
    assert ctx_defaults.speaker_id.bleed_ratio_threshold == 0.02

    # 2. PODCAST_MCP_PIPELINE_DEFAULTS overrides shipped pipeline.yaml when defaults is omitted.
    custom_pipeline = tmp_path / "custom_pipeline.yaml"
    custom_pipeline.write_text(
        yaml.safe_dump({"analysis": {"speaker_id": {"mode": "never", "bleed_word_threshold": 7}}}),
        encoding="utf-8",
    )
    monkeypatch.setenv("PODCAST_MCP_PIPELINE_DEFAULTS", str(custom_pipeline))
    ws = tmp_path / "ep"
    ws.mkdir()
    ctx_env = load_transcript_context(ws)
    assert ctx_env.speaker_id.mode == "never"
    assert ctx_env.speaker_id.bleed_word_threshold == 7

    # 3. show_glossary.yaml overrides pipeline.yaml defaults.
    (ws / "show_glossary.yaml").write_text(
        yaml.safe_dump({"analysis": {"speaker_id": {"mode": "always"}}}),
        encoding="utf-8",
    )
    ctx_show = load_transcript_context(ws)
    assert ctx_show.speaker_id.mode == "always"
    assert ctx_show.speaker_id.bleed_word_threshold == 7

    # 4. transcript_context.yaml overrides show_glossary.yaml and pipeline.yaml.
    (ws / "transcript_context.yaml").write_text(
        yaml.safe_dump({"analysis": {"speaker_id": {"bleed_word_threshold": 3}}}),
        encoding="utf-8",
    )
    ctx_ep = load_transcript_context(ws)
    assert ctx_ep.speaker_id.mode == "always"
    assert ctx_ep.speaker_id.bleed_word_threshold == 3

    # 5. Legacy top-level speaker_id in transcript_context.yaml also overrides pipeline.yaml.
    (ws / "transcript_context.yaml").write_text(
        yaml.safe_dump({"speaker_id": {"mode": "auto"}}),
        encoding="utf-8",
    )
    ctx_legacy = load_transcript_context(ws)
    assert ctx_legacy.speaker_id.mode == "auto"
