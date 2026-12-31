from __future__ import annotations

import ast
import hashlib
import json
from pathlib import Path
from typing import Literal

import pytest

from podcast_mcp.edits import precorrect_reuse
from podcast_mcp.edits.glossary_learn import learned_id
from podcast_mcp.edits.glossary_plan import apply_glossary_plan, plan_glossary_fixes
from podcast_mcp.edits.pending_preview import suggested_transcript_digest
from podcast_mcp.edits.speaker_split import _transfer_transcript_words
from podcast_mcp.edits.transcript_correct import (
    apply_corrections_to_transcript,
    build_phrase_replacement,
    correct_phrase,
    correct_transcript_word,
    correct_word,
    set_word_automatic,
    set_word_suppressed,
    set_words_ignored,
    text_source_for_writer,
)
from podcast_mcp.models import (
    EpisodeProject,
    Transcript,
    TranscriptWord,
    load_project,
    save_project,
)
from podcast_mcp.models.actor import HostAgent, HostPerson, System, acting_as
from podcast_mcp.models.editorial import RangeInterval
from podcast_mcp.models.word_text_source import (
    TextSource,
    TextSourceProtectedError,
    next_text_source,
)
from podcast_mcp.project.history.author import history_author
from podcast_mcp.project.store import TranscriptVocabularyState, WriteGrantKind, write_grant
from podcast_mcp.project.transcript_context import (
    LearnedReplacement,
    ReplacementRule,
    TranscriptContext,
    replacement_match_key,
)
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document.review_triage import ReviewTriageService
from podcast_mcp.services.document_sync import submit_host_command_result
from podcast_mcp.services.media import GlossaryLearnService
from podcast_mcp.util.coded_error import CodedError

SRC = Path(__file__).resolve().parents[1] / "src" / "podcast_mcp"

TEXT_WRITERS_ALLOWED: dict[str, str] = {
    "models/transcript.py": "TranscriptWord.rewritten is the one text-writing primitive",
    "models/word_text_source.py": "the source rule itself",
    "engines/asr_segments.py": "builds new ASR words, which default to asr",
    "engines/whisper_cpp.py": "builds ASR words from engine drafts and joins subword pieces",
    "edits/transcript_correct.py": "build_phrase_replacement builds rewritten words with a source",
    "models/stored_transcripts.py": "decodes stored word blobs back into the words they were packed from",
    "engines/off_record.py": "blanks words no clip plays in a read view; stored words are not written",
    "util/wer.py": "loads reference words from files for scoring, never into a project",
}


def _rel(path: Path) -> str:
    return path.relative_to(SRC).as_posix()


def _dict_has_text(node: ast.AST | None) -> bool:
    return isinstance(node, ast.Dict) and any(
        isinstance(key, ast.Constant) and key.value == "text" for key in node.keys
    )


def _update_dicts(func: ast.AST) -> dict[str, ast.AST]:
    named: dict[str, ast.AST] = {}
    for node in ast.walk(func):
        if isinstance(node, ast.Assign) and len(node.targets) == 1:
            target = node.targets[0]
            if isinstance(target, ast.Name):
                named[target.id] = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name) and node.value:
            named[node.target.id] = node.value
    return named


def _text_copies(tree: ast.AST) -> int:
    count = 0
    scopes = [n for n in ast.walk(tree) if isinstance(n, ast.FunctionDef | ast.AsyncFunctionDef)]
    for scope in scopes or [tree]:
        names = _update_dicts(scope)
        for node in ast.walk(scope):
            if not (
                isinstance(node, ast.Call)
                and isinstance(node.func, ast.Attribute)
                and node.func.attr == "model_copy"
            ):
                continue
            for keyword in node.keywords:
                if keyword.arg != "update":
                    continue
                value = keyword.value
                if isinstance(value, ast.Name):
                    value = names.get(value.id, value)
                count += _dict_has_text(value)
    return count


def _word_constructions(tree: ast.AST) -> int:
    count = 0
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if (isinstance(func, ast.Name) and func.id == "TranscriptWord") or (
            isinstance(func, ast.Attribute)
            and func.attr == "model_validate"
            and isinstance(func.value, ast.Name)
            and func.value.id == "TranscriptWord"
        ):
            count += 1
    return count


def _text_assignments(tree: ast.AST) -> int:
    count = 0
    for node in ast.walk(tree):
        targets: list[ast.expr] = []
        if isinstance(node, ast.Assign):
            targets = node.targets
        elif isinstance(node, ast.AugAssign | ast.AnnAssign):
            targets = [node.target]
        count += sum(isinstance(t, ast.Attribute) and t.attr == "text" for t in targets)
    return count


def test_word_text_is_written_only_by_the_allowlisted_primitives() -> None:
    offenders: list[str] = []
    for path in sorted(SRC.rglob("*.py")):
        rel = _rel(path)
        if rel in TEXT_WRITERS_ALLOWED or rel.startswith("gui/"):
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        if _text_copies(tree):
            offenders.append(f"{rel}: model_copy(update=...) writes text")
        if _word_constructions(tree):
            offenders.append(f"{rel}: builds a TranscriptWord")
        if rel.startswith(("edits/", "services/", "engines/")) and _text_assignments(tree):
            offenders.append(f"{rel}: assigns .text")
    assert not offenders, "\n".join(offenders)


def test_every_allowlisted_text_writer_carries_a_reason() -> None:
    for rel, reason in TEXT_WRITERS_ALLOWED.items():
        assert (SRC / rel).is_file(), rel
        assert reason.strip(), rel


def test_the_text_guard_catches_each_banned_shape() -> None:
    copy_literal = ast.parse("w.model_copy(update={'text': 'x'})")
    copy_named = ast.parse(
        "def f(w):\n    u = {'text': 'x', 'a': 1}\n    return w.model_copy(update=u)"
    )
    build = ast.parse("TranscriptWord(text='x', start=0, end=1)")
    validate = ast.parse("TranscriptWord.model_validate({})")
    assign = ast.parse("w.text = 'x'")
    clean = ast.parse("w.model_copy(update={'suppressed': True})")
    assert _text_copies(copy_literal) == 1 and _text_copies(copy_named) == 1
    assert _word_constructions(build) == 1 and _word_constructions(validate) == 1
    assert _text_assignments(assign) == 1
    assert _text_copies(clean) == 0


def _word(text: str, start: float = 0.0, **kw: object) -> TranscriptWord:
    return TranscriptWord(text=text, start=start, end=start + 0.4, **kw)  # type: ignore[arg-type]


def _tr(*words: TranscriptWord) -> Transcript:
    return Transcript(track_id="host", words=list(words))


@pytest.mark.parametrize(
    ("old", "source", "same", "override", "expected"),
    [
        (["asr"], "auto", False, False, "auto"),
        (["auto"], "auto", False, False, "auto"),
        (["asr"], "auto", True, False, "asr"),
        (["person"], "auto", True, False, "person"),
        (["unknown"], "auto", True, False, "unknown"),
        (["person"], "person", True, False, "person"),
        (["asr"], "agent", False, False, "agent"),
        (["person"], "agent", False, False, "agent"),
        (["person"], "auto", False, True, "person"),
        (["agent"], "auto", False, True, "agent"),
        (["unknown"], "auto", False, True, "unknown"),
        (["asr", "agent", "person"], "auto", False, True, "person"),
        (["unknown", "agent"], "auto", False, True, "agent"),
        (["asr", "auto"], "auto", False, False, "auto"),
    ],
)
def test_next_text_source_table(
    old: list[TextSource], source: str, same: bool, override: bool, expected: str
) -> None:
    got = next_text_source(
        old,
        source=source,  # type: ignore[arg-type]
        same_text=same,
        override_deliberate=override,
    )
    assert got == expected


@pytest.mark.parametrize("deliberate", ["person", "agent", "unknown"])
def test_an_automatic_write_over_a_deliberate_word_raises(deliberate: TextSource) -> None:
    with pytest.raises(TextSourceProtectedError) as caught:
        next_text_source([deliberate], source="auto", same_text=False)
    assert caught.value.code == "text_source_protected"
    assert isinstance(caught.value, CodedError) and isinstance(caught.value, ValueError)


def test_auto_over_asr_is_auto_and_the_same_text_keeps_the_source() -> None:
    tr = _tr(_word("a"), _word("b", 1.0))
    correct_transcript_word(tr, 0, "A", source="auto", keep_evidence=True)
    correct_transcript_word(tr, 1, "b", source="auto", keep_evidence=True)
    assert [w.text_source for w in tr.words] == ["auto", "asr"]


def test_a_person_confirming_the_same_text_records_the_person() -> None:
    tr = _tr(_word("a", text_source="auto"))
    correct_transcript_word(tr, 0, "a", source="person")
    assert tr.words[0].text_source == "person"
    assert tr.words[0].confidence == 1.0


def test_a_phrase_gives_every_new_word_the_writers_source() -> None:
    words = [_word("a"), _word("b", 0.5, text_source="agent"), _word("c", 1.0)]
    for source in ("person", "agent"):
        built = build_phrase_replacement(words, ["x", "y", "z", "w"], source=source)
        assert [w.text_source for w in built] == [source] * 4
    auto = build_phrase_replacement([words[0], words[2]], ["x", "y", "z"], source="auto")
    assert [w.text_source for w in auto] == ["auto"] * 3


def test_a_phrase_over_mixed_words_follows_the_precedence_with_override() -> None:
    mixed = [_word("a", text_source="unknown"), _word("b", 0.5, text_source="agent")]
    built = build_phrase_replacement(mixed, ["x", "y"], source="auto", override_deliberate=True)
    assert {w.text_source for w in built} == {"agent"}
    mixed.append(_word("c", 1.0, text_source="person"))
    built = build_phrase_replacement(mixed, ["x"], source="auto", override_deliberate=True)
    assert [w.text_source for w in built] == ["person"]
    plain = build_phrase_replacement([_word("a"), _word("b", 0.5)], ["x", "y"], source="auto")
    assert {w.text_source for w in plain} == {"auto"}


def test_auto_over_person_without_override_raises_and_changes_nothing() -> None:
    tr = _tr(_word("wazoo", text_source="person", confidence=1.0))
    before = tr.model_dump_json()
    with pytest.raises(TextSourceProtectedError):
        apply_corrections_to_transcript(
            tr, source="auto", words=[{"word_index": 0, "text": "Wazzu"}], keep_evidence=True
        )
    with pytest.raises(TextSourceProtectedError):
        apply_corrections_to_transcript(
            tr,
            source="auto",
            phrases=[{"start_word_index": 0, "end_word_index": 0, "text": "Wazzu"}],
            keep_evidence=True,
        )
    assert tr.model_dump_json() == before


def test_a_hand_rule_item_over_a_person_applies_and_stays_person() -> None:
    tr = _tr(_word("wazoo", text_source="person", confidence=1.0))
    apply_corrections_to_transcript(
        tr,
        source="auto",
        words=[{"word_index": 0, "text": "Wazzu", "override_deliberate": True}],
        keep_evidence=True,
    )
    assert (tr.words[0].text, tr.words[0].text_source) == ("Wazzu", "person")


def test_the_writer_source_follows_the_history_author() -> None:
    assert text_source_for_writer() == "person"
    with history_author("system"), acting_as(System(author="share:abc")):
        assert text_source_for_writer() == "person"
    with history_author("agent:x"):
        assert text_source_for_writer() == "agent"
    with history_author("agent"):
        assert text_source_for_writer() == "agent"
    with acting_as(HostAgent("claude-code", "c")):  # type: ignore[arg-type]
        assert text_source_for_writer() == "agent"


def test_correct_word_and_phrase_record_the_actor() -> None:
    p = EpisodeProject.create("t", "/tmp")
    p.transcripts = [_tr(_word("a"), _word("b", 0.5), _word("c", 1.0))]
    correct_word(p, "host", 0, "A")
    with history_author("agent:x"):
        correct_phrase(p, "host", 1, 2, "B C")
    assert [w.text_source for w in p.transcripts[0].words] == ["person", "agent", "agent"]


def _learned(match: str, replace: str) -> LearnedReplacement:
    return LearnedReplacement(
        learned_id(replacement_match_key(match), replace), match, replace, "word", "2026-01-01"
    )


def _ctx(
    *rows: LearnedReplacement, rules: list[ReplacementRule] | None = None
) -> TranscriptContext:
    return TranscriptContext(
        replacements=rules or [], learned_replacements=list(rows), skip_spans=[]
    )


def _project(*words: TranscriptWord) -> EpisodeProject:
    p = EpisodeProject.create("t", "/tmp")
    p.transcripts = [_tr(*words)]
    return p


def test_a_person_fix_the_aligner_rescored_is_held() -> None:
    p = _project(_word("wazoo", text_source="person", confidence=1.0, alignment_score=0.9))
    plan = plan_glossary_fixes(p, _ctx(_learned("wazoo", "Wazzu")), only_learned=True)
    assert (plan.count, plan.held_back, plan.held_back_unknown) == (0, 1, 0)


def test_an_auto_word_with_no_score_is_not_held() -> None:
    p = _project(_word("wazoo", text_source="auto", confidence=1.0))
    plan = plan_glossary_fixes(p, _ctx(_learned("wazoo", "Wazzu")), only_learned=True)
    assert (plan.count, plan.held_back) == (1, 0)
    apply_glossary_plan(plan)
    assert (p.transcripts[0].words[0].text, p.transcripts[0].words[0].text_source) == (
        "Wazzu",
        "auto",
    )


def test_an_asr_word_at_exactly_one_is_not_held() -> None:
    p = _project(_word("wazoo", confidence=1.0))
    plan = plan_glossary_fixes(p, _ctx(_learned("wazoo", "Wazzu")), only_learned=True)
    assert (plan.count, plan.held_back) == (1, 0)


def test_an_unknown_word_is_held_and_counted_apart() -> None:
    p = _project(
        _word("wazoo", text_source="unknown", confidence=1.0),
        _word("wazoo", 1.0, text_source="person", confidence=1.0),
        _word("wazoo", 2.0),
    )
    plan = plan_glossary_fixes(p, _ctx(_learned("wazoo", "Wazzu")), only_learned=True)
    assert (plan.count, plan.held_back, plan.held_back_unknown) == (1, 2, 1)


def test_a_phrase_with_a_person_and_an_unknown_word_is_not_counted_unknown() -> None:
    p = _project(
        _word("pie", text_source="unknown", confidence=1.0),
        _word("torch", 0.5, text_source="person", confidence=1.0),
    )
    row = LearnedReplacement(
        learned_id(replacement_match_key("pie torch"), "PyTorch"),
        "pie torch",
        "PyTorch",
        "homophone",
        "2026-01-01",
    )
    plan = plan_glossary_fixes(p, _ctx(row), only_learned=True)
    assert (plan.held_back, plan.held_back_unknown) == (1, 0)


def test_a_hand_rule_over_a_deliberate_word_applies_and_keeps_it_protected() -> None:
    p = _project(_word("teh", text_source="person", confidence=1.0))
    plan = plan_glossary_fixes(p, _ctx(rules=[ReplacementRule("teh", "the", "word")]))
    apply_glossary_plan(plan)
    word = p.transcripts[0].words[0]
    assert (word.text, word.text_source) == ("the", "person")


def test_set_word_state_changes_keep_the_text_source() -> None:
    p = _project(_word("a", text_source="person", confidence=1.0), _word("b", 0.5))
    set_word_suppressed(p, "host", 0, True)
    set_word_automatic(p, "host", 0)
    set_words_ignored(p, "host", 0, 1, True)
    set_words_ignored(p, "host", 0, 1, False)
    assert [w.text_source for w in p.transcripts[0].words] == ["person", "asr"]


def test_retime_keeps_the_text_source() -> None:
    word = _word("a", text_source="agent", confidence=1.0)
    word.retime(1.0, 1.5, by_person=True)
    word.retime(2.0, 2.5)
    assert word.text_source == "agent"


def test_a_speaker_move_carries_the_source_there_and_back() -> None:
    p = EpisodeProject.create("t", "/tmp")
    p.transcripts = [
        Transcript(track_id="a", words=[_word("x", 0.0, text_source="person", confidence=1.0)]),
        Transcript(track_id="b", words=[_word("y", 5.0)]),
    ]
    line = [(0.0, 1.0)]
    assert _transfer_transcript_words(p, ("a", "b"), line, line, line) == 1
    moved = p.transcripts[1].words[0]
    assert (moved.text, moved.text_source) == ("x", "person")
    assert _transfer_transcript_words(p, ("b", "a"), line, line, line) == 1
    assert p.transcripts[0].words[0].text_source == "person"


def test_a_snapshot_round_trip_keeps_every_source() -> None:
    sources: list[TextSource] = ["asr", "person", "agent", "auto", "unknown"]
    tr = _tr(*(_word(s, i * 0.5, text_source=s) for i, s in enumerate(sources)))
    back = Transcript.model_validate_json(tr.model_dump_json())
    assert [w.text_source for w in back.words] == sources


def test_new_asr_words_default_to_asr() -> None:
    assert _word("a").text_source == "asr"
    assert _word("a", confidence=1.0).text_source == "asr"


def test_a_guest_payload_cannot_carry_a_source() -> None:
    from podcast_mcp.services.document_sync.payloads import validate_payload

    payload = validate_payload(
        "CorrectTranscriptWord",
        {"track_id": "a", "word_index": 0, "text": "x", "text_source": "agent"},
    )
    assert "text_source" not in dict(payload)


def test_the_reuse_sidecar_from_the_previous_algorithm_is_not_reused(tmp_path: Path) -> None:
    assert precorrect_reuse.ALGO_VERSION == 6
    p = EpisodeProject.create("t", str(tmp_path))
    p.ensure_dirs()
    report = precorrect_reuse.report_artifact_path(p)
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text("{}", encoding="utf-8")
    sidecar = precorrect_reuse.reuse_sidecar_path(p)
    sidecar.parent.mkdir(parents=True, exist_ok=True)

    def write(version: int) -> None:
        sidecar.write_text(
            json.dumps(
                {
                    "version": version,
                    "moved": False,
                    "key": "k",
                    "summary": "s",
                    "report_sha256": hashlib.sha256(b"{}").hexdigest(),
                }
            ),
            encoding="utf-8",
        )

    write(5)
    assert precorrect_reuse._load_reusable_summary(p, expected_key="k") is None
    write(6)
    assert precorrect_reuse._load_reusable_summary(p, expected_key="k") == "s"


def test_the_pending_preview_digest_ignores_the_text_source(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from podcast_mcp.edits import pending_preview as module
    from podcast_mcp.models import Clip, EditDecision

    p = EpisodeProject.create("t", "/tmp")
    p.clips = [
        Clip(id="c", track_id="host", source_id="s", source_start=0, source_end=9, timeline_start=0)
    ]
    p.transcripts = [_tr(_word("a", 3.0), _word("b", 3.5))]
    edit = EditDecision(
        id="e",
        track_id="host",
        start=1.0,
        end=2.0,
        source_timeline_span=RangeInterval(start=1.0, end=2.0),
    )
    window = module.PendingPreviewWindow("e", 1.0, 2.0, 0.5, 2.5, None)
    monkeypatch.setattr(module.verdict_cache, "suggested_preview_words", lambda *a, **k: [])
    from podcast_mcp.config.defaults import load_defaults

    defaults = load_defaults()
    first = suggested_transcript_digest(p, edit, window, defaults)
    p.transcripts[0].words[0].text_source = "person"
    p.transcripts[0].words[1].text_source = "unknown"
    assert suggested_transcript_digest(p, edit, window, defaults) == first


def _keep_word(
    tmp_path: Path,
    sources: list[TextSource],
    source: Literal["agent", "human"],
    action: Literal["keep_word", "suppress_word"] = "keep_word",
) -> Path:
    p = EpisodeProject.create("t", str(tmp_path))
    p.ensure_dirs()
    words = [_word("wazoo", i * 0.5, confidence=0.5, text_source=s) for i, s in enumerate(sources)]
    p.transcripts = [_tr(*words)]
    path = save_project(p)
    with acting_as(HostPerson("cli", "tester")), write_grant(WriteGrantKind.DISPATCHER):
        ReviewTriageService(ProjectWorkspace.open(path)).resolve_item(
            "word:host:0",
            action,
            "checked",
            source=source,
        )
    return path


@pytest.mark.parametrize(
    ("old", "source", "expected"),
    [
        ("asr", "human", "person"),
        ("asr", "agent", "agent"),
        ("auto", "agent", "agent"),
        ("unknown", "human", "person"),
        ("person", "agent", "person"),
        ("agent", "human", "person"),
        ("agent", "agent", "agent"),
    ],
)
def test_keep_word_records_who_confirmed_the_word(
    tmp_path: Path, old: TextSource, source: Literal["agent", "human"], expected: TextSource
) -> None:
    path = _keep_word(tmp_path, [old], source)
    kept = load_project(path).transcripts[0].words[0]
    assert (kept.text, kept.confidence, kept.text_source) == ("wazoo", 1.0, expected)


@pytest.mark.parametrize("action", ["keep_word", "suppress_word"])
@pytest.mark.parametrize("source", ["human", "agent"])
def test_a_triage_word_decision_flags_the_transcript_edited(
    tmp_path: Path, source: Literal["agent", "human"], action: Literal["keep_word", "suppress_word"]
) -> None:
    path = _keep_word(tmp_path, ["asr"], source, action)
    project = load_project(path)
    assert project.transcripts[0].user_edited is True
    rows = TranscriptVocabularyState.from_project(project).transcripts
    assert [row.user_edited for row in rows] == [True]


def test_a_kept_word_is_held_back_from_the_word_list(tmp_path: Path) -> None:
    path = _keep_word(tmp_path, ["asr", "asr"], "human")
    with acting_as(HostPerson("cli", "tester")), write_grant(WriteGrantKind.DISPATCHER):
        GlossaryLearnService(ProjectWorkspace.open(path)).add("wazoo", "Wazuh")
        result = dict(submit_host_command_result(path, "ApplyWordList", {"dry_run": False}))
    assert (result["changed"], result["held_back"]) == (1, 1)
    words = load_project(path).transcripts[0].words
    assert [(w.text, w.text_source) for w in words] == [("wazoo", "person"), ("Wazuh", "auto")]
