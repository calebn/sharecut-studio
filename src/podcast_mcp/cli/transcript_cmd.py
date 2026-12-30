from __future__ import annotations

import json
from dataclasses import asdict
from pathlib import Path
from typing import Any

import typer
import yaml
from pydantic import ValidationError

from podcast_mcp.cli.agent_policy import new_files_only, refuse_beyond_vocabulary
from podcast_mcp.cli.context import get_progress
from podcast_mcp.cli.cut_speech import cli_actor
from podcast_mcp.export.transcript import CaptionLimits, format_clock, resolve_caption_limits
from podcast_mcp.models.actor import agent_is_held, must_ask, writer_label
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import TranscriptService, WordTimingTarget
from podcast_mcp.services.document_sync import (
    DocumentConflictError,
    submit_gate_stamp,
    submit_glossary_add,
    submit_glossary_remove,
    submit_host_command_result,
    submit_vocabulary,
)
from podcast_mcp.services.media import (
    GlossaryLearnService,
    TranscriptContextBusyError,
    TranscriptPrecorrectService,
    TranscriptRefineService,
)
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.project_state import TRANSCRIPT_CONTEXT_BUSY_MESSAGE
from podcast_mcp.util.text import has_meaningful_text

transcript_app = typer.Typer(help="Transcript correction and export.")
context_app = typer.Typer(help="Episode transcript context and glossary.")
transcript_app.add_typer(context_app, name="context")
glossary_app = typer.Typer(help="Learned word list: fix a heard word once, keep it fixed.")
transcript_app.add_typer(glossary_app, name="glossary")


def _caption_limits(
    ws: ProjectWorkspace,
    *,
    max_duration_sec: float | None,
    max_chars_per_line: int | None,
    max_lines: int | None,
) -> CaptionLimits:
    """Pipeline defaults' ``export.captions``, overridden by any CLI flags given.

    A given flag is validated here (bad value -> ``typer.BadParameter``, a usage error,
    exit 2); an invalid ``export.captions`` yaml default is a domain ``ValueError`` from
    ``CaptionLimits`` itself, exit 1 (#790).
    """
    if max_duration_sec is not None and max_duration_sec <= 0:
        raise typer.BadParameter("must be > 0", param_hint="'--max-duration-sec'")
    if max_lines is not None and max_lines < 1:
        raise typer.BadParameter("must be >= 1", param_hint="'--max-lines'")
    base = resolve_caption_limits(ws.effective_config().get("export", {}))
    if max_duration_sec is not None and max_duration_sec < base.min_duration_sec:
        # Caught here, against the flag, rather than left to CaptionLimits below: that
        # raises a domain ValueError naming min_duration_sec, a yaml key this user never
        # set (#816). The value is still worth surfacing, just not as something to flag.
        raise typer.BadParameter(
            f"must be >= the configured min_duration_sec ({base.min_duration_sec})",
            param_hint="'--max-duration-sec'",
        )
    return CaptionLimits(
        max_duration_sec=base.max_duration_sec if max_duration_sec is None else max_duration_sec,
        max_chars_per_line=(
            base.max_chars_per_line if max_chars_per_line is None else max_chars_per_line
        ),
        max_lines=base.max_lines if max_lines is None else max_lines,
        min_duration_sec=base.min_duration_sec,
        merge_max_gap_sec=base.merge_max_gap_sec,
    )


@transcript_app.command("correct")
def transcript_correct_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str = typer.Option(..., "--track"),
    word_index: int = typer.Option(..., "--word-index"),
    text: str = typer.Option(..., "--text"),
    expected_text: str | None = typer.Option(
        None,
        "--expected-text",
        help="Word text you read at --word-index; refuse the fix if it changed meanwhile (#650).",
    ),
    source: str | None = typer.Option(
        None,
        "--source",
        help="Recording id whose words --word-index counts; required on a multi-take track.",
    ),
) -> None:
    try:
        submit_host_command_result(
            project,
            "CorrectTranscriptWord",
            {
                "track_id": track,
                "source_id": source,
                "word_index": word_index,
                "text": text,
                "expected_text": expected_text,
            },
            client_id=cli_actor(),
        )
    except DocumentConflictError as exc:
        if exc.code != "transcript_changed":
            raise
        typer.echo(str(exc), err=True)
        raise typer.Exit(1) from exc
    except ValidationError as exc:
        if not has_meaningful_text(text):
            raise CodedValueError("correction text must not be empty", code="empty_text") from exc
        raise
    typer.echo("Corrected.")


@transcript_app.command("correct-phrase")
def transcript_correct_phrase_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str = typer.Option(..., "--track"),
    start_word_index: int = typer.Option(..., "--start-word-index"),
    end_word_index: int = typer.Option(..., "--end-word-index"),
    text: str = typer.Option(..., "--text"),
    expected_text: str | None = typer.Option(
        None,
        "--expected-text",
        help=(
            "Space-joined words you read for this range; refuse the fix if they "
            "changed meanwhile (#650)."
        ),
    ),
    source: str | None = typer.Option(
        None,
        "--source",
        help="Recording id whose words --word-index counts; required on a multi-take track.",
    ),
) -> None:
    """Replace a word range's text in one undo step.

    Re-times the replaced words over the seconds the old ones were said in, so word-level
    ``correct`` is a better fit for casing/phrase fixes that must keep
    original timings; use this for merging split ASR tokens or short phrases.
    """
    submit_host_command_result(
        project,
        "CorrectTranscriptPhrase",
        {
            "track_id": track,
            "source_id": source,
            "start_word_index": start_word_index,
            "end_word_index": end_word_index,
            "text": text,
            "expected_text": expected_text,
        },
        client_id=cli_actor(),
    )
    typer.echo("Corrected.")


@transcript_app.command("set-word-timing")
def transcript_set_word_timing_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str = typer.Option(..., "--track"),
    word_index: int = typer.Option(..., "--word-index"),
    start: float = typer.Option(..., "--start", help="New start in source seconds"),
    end: float = typer.Option(..., "--end", help="New end in source seconds"),
    source: str | None = typer.Option(
        None, "--source", help="Recording id whose transcript holds the word"
    ),
    expected_text: str | None = typer.Option(
        None, "--expected-text", help="Word text you read; refuse the change if it changed"
    ),
    end_word_index: int | None = typer.Option(
        None,
        "--end-word-index",
        help="Last word of a run (inclusive); moves the run's outer edges only",
    ),
) -> None:
    """Set one word's, or a word run's, source-clock start and end (Adjust word timing)."""
    from podcast_mcp.services.document_sync import (
        host_command_result,
        submit_host_document_command,
    )

    target = WordTimingTarget(
        track_id=track, source_id=source, word_index=word_index, end_word_index=end_word_index
    )
    context = TranscriptService(ProjectWorkspace.open(project)).word_timing_context(
        target, expected_text=expected_text
    )
    reply = submit_host_document_command(
        project,
        "SetTranscriptWordTiming",
        {
            "target": context.model_dump()["target"],
            "expected_token": context.expected_token,
            "start": start,
            "end": end,
        },
        client_id="cli",
    )
    typer.echo(json.dumps(host_command_result(reply), indent=2))


@transcript_app.command("find-replace")
def transcript_find_replace_cmd(
    project: Path = typer.Option(..., "--project"),
    search: str = typer.Option(..., "--search", help="Word or phrase to find"),
    replacement: str = typer.Option(..., "--replace", help="Replacement text"),
    match_case: bool = typer.Option(False, "--match-case"),
    dry_run: bool = typer.Option(False, "--dry-run", help="List matches; change nothing"),
    only: int | None = typer.Option(
        None, "--only", help="Replace only this match, counted from 0 in the --dry-run list"
    ),
) -> None:
    """Replace a literal word or phrase everywhere in the transcript, in one undo step."""
    if dry_run and only is not None:
        raise typer.BadParameter("--only cannot be combined with --dry-run.")
    from podcast_mcp.services.document_sync import (
        host_command_result,
        submit_host_document_command,
    )

    preview = TranscriptService(ProjectWorkspace.open(project)).preview_transcript_replacement(
        search, replacement, match_case=match_case
    )
    payload = preview.model_dump()
    if dry_run:
        typer.echo(json.dumps(payload, indent=2))
        return
    reply = submit_host_document_command(
        project,
        "ReplaceTranscriptMatches",
        {
            "search": search,
            "replacement": replacement,
            "match_case": match_case,
            "preview_token": preview.preview_token,
            **({} if only is None else {"only": only}),
        },
        client_id="cli",
    )
    typer.echo(json.dumps({**payload, **host_command_result(reply)}, indent=2))


@transcript_app.command("suppress-word")
def transcript_suppress_word_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str = typer.Option(..., "--track"),
    word_index: int = typer.Option(..., "--word-index"),
    suppressed: bool | None = typer.Option(
        None,
        "--suppressed/--unsuppressed",
        help="Suppress (default) or restore (unsuppress) the word. Mutually exclusive with --automatic.",
    ),
    automatic: bool = typer.Option(
        False,
        "--automatic",
        help=(
            "Clear the word's suppression lock instead of setting it (#824): `suppressed` is "
            "left as is until the next reconcile pass. Mutually exclusive with "
            "--suppressed/--unsuppressed."
        ),
    ),
    expected_text: str | None = typer.Option(
        None,
        "--expected-text",
        help="Word text you read at --word-index; refuse the change if it changed meanwhile (#744).",
    ),
    source: str | None = typer.Option(
        None,
        "--source",
        help="Recording id whose words --word-index counts; required on a multi-take track.",
    ),
) -> None:
    """Suppress, unsuppress, or return to automatic one per-track word (text only; audio unchanged)."""
    if automatic and suppressed is not None:
        raise typer.BadParameter(
            "--automatic is mutually exclusive with --suppressed/--unsuppressed."
        )
    payload = {
        "track_id": track,
        "source_id": source,
        "word_index": word_index,
        "expected_text": expected_text,
    }
    result = submit_host_command_result(
        project,
        "SetTranscriptWordAutomatic" if automatic else "SetTranscriptWordSuppressed",
        payload
        if automatic
        else {**payload, "suppressed": suppressed if suppressed is not None else True},
        client_id=cli_actor(),
    )
    typer.echo(json.dumps(result, indent=2))


@transcript_app.command("cleanup-batch")
def transcript_cleanup_batch_cmd(
    project: Path = typer.Option(..., "--project"),
    track: str = typer.Option(..., "--track"),
    corrections_json: str = typer.Option(
        ...,
        "--corrections-json",
        help=(
            'JSON {"words": [{"word_index": i, "text": "..."}], '
            '"phrases": [{"start_word_index": i, "end_word_index": j, "text": "..."}]}. '
            "An entry may also have source_id (required on a track recorded as several takes) "
            "and expected_text (refuses the batch if the words there read differently)."
        ),
    ),
) -> None:
    """Batch word + phrase corrections on one track in a single undo step."""
    try:
        payload = json.loads(corrections_json)
    except json.JSONDecodeError as exc:
        raise typer.BadParameter(f"--corrections-json is not valid JSON: {exc}") from exc
    if not isinstance(payload, dict):
        raise typer.BadParameter("--corrections-json must be a JSON object")
    result = submit_host_command_result(
        project,
        "ApplyTranscriptCleanup",
        {**payload, "track_id": track},
        client_id=cli_actor(),
    )
    typer.echo(f"Applied {result['applied']} correction(s).")


@transcript_app.command("review")
def transcript_review_cmd(
    project: Path = typer.Option(..., "--project"),
    threshold: float | None = typer.Option(
        None,
        "--threshold",
        help=(
            "Confidence line (default: analysis.unsure_word_confidence, 0.7 as shipped). "
            "Suppressed words are not listed."
        ),
    ),
) -> None:
    ws = ProjectWorkspace.open(project)
    words = TranscriptService(ws).low_confidence_words(threshold)
    typer.echo(json.dumps(words, indent=2))


_FORMAT_CHOICES = ("txt", "md", "readable.txt", "srt", "vtt")


@transcript_app.command("export")
def transcript_export_cmd(
    project: Path = typer.Option(..., "--project"),
    formats: list[str] = typer.Option(
        None,
        "--format",
        help="txt, md, readable.txt, srt or vtt; repeat for several (default: md and srt).",
    ),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Preview the turns and a cue sample; write nothing."
    ),
    text: bool = typer.Option(False, "--text", help="Print the reading text to stdout."),
    max_duration_sec: float | None = typer.Option(
        None, "--max-duration-sec", help="Cue duration cap in seconds (default: export.captions)."
    ),
    max_chars_per_line: int | None = typer.Option(
        None, "--max-chars-per-line", help="Cue line-length cap (default: export.captions)."
    ),
    max_lines: int | None = typer.Option(
        None, "--max-lines", help="Cue line-count cap (default: export.captions)."
    ),
    as_json: bool = typer.Option(False, "--json", help="Emit the full result as JSON."),
) -> None:
    """Write the edited episode's transcript next to the audio in selected formats."""
    chosen = list(formats) if formats else ["md", "srt"]
    for fmt in chosen:
        if fmt not in _FORMAT_CHOICES:
            raise typer.BadParameter(
                f"{fmt!r} is not one of {', '.join(_FORMAT_CHOICES)}", param_hint="'--format'"
            )
    ws = ProjectWorkspace.open(project)
    limits = _caption_limits(
        ws,
        max_duration_sec=max_duration_sec,
        max_chars_per_line=max_chars_per_line,
        max_lines=max_lines,
    )
    with new_files_only("transcript.export") as replaceable:
        result = TranscriptService(ws).export(
            chosen, dry_run=dry_run, with_text=text, limits=limits, replaceable=replaceable
        )
    if as_json:
        typer.echo(json.dumps(asdict(result), indent=2))
        return
    if text:
        typer.echo(result.text or "")
        if not dry_run:
            for f in result.files:
                typer.echo(f.path, err=True)
        return
    if dry_run:
        for turn in result.preview:
            typer.echo(f"{turn.speaker}  {format_clock(turn.start_sec)}  {turn.text}")
        typer.echo(
            f"{len(result.preview)} of {result.turns} turns - "
            f"{format_clock(result.duration_sec)} - {result.language}"
        )
        if result.cue_sample:
            typer.echo(result.cue_sample)
        return
    for f in result.files:
        typer.echo(f.path)


@transcript_app.command("exports")
def transcript_exports_cmd(
    project: Path = typer.Option(..., "--project"),
    as_json: bool = typer.Option(False, "--json", help="Emit the list as JSON."),
) -> None:
    """List transcript files already exported next to the audio."""
    ws = ProjectWorkspace.open(project)
    files = TranscriptService(ws).exported()
    if as_json:
        typer.echo(json.dumps([asdict(f) for f in files], indent=2))
        return
    for f in files:
        typer.echo(f"{f.path}{'' if f.current else '  (edited since export)'}")


@transcript_app.command("precorrect")
def transcript_precorrect_cmd(
    project: Path = typer.Option(..., "--project"),
    dry_run: bool = typer.Option(True, "--dry-run/--apply"),
) -> None:
    ws = ProjectWorkspace.open(project)
    result = TranscriptPrecorrectService(ws).precorrect(
        dry_run=dry_run,
        progress=get_progress(),
        client_id=cli_actor(),
    )
    typer.echo(json.dumps(result, indent=2))


@transcript_app.command("precorrect-report")
def transcript_precorrect_report_cmd(
    project: Path = typer.Option(..., "--project"),
    command_id: str = typer.Option(..., "--command-id"),
) -> None:
    """Read a saved correction report without applying the edit again."""
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps(TranscriptPrecorrectService(ws).report(command_id), indent=2))


@transcript_app.command("refine-status")
def transcript_refine_status_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps(TranscriptRefineService(ws).status(), indent=2))


@transcript_app.command("refine-brief")
def transcript_refine_brief_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps(TranscriptRefineService(ws).brief(), indent=2))


@transcript_app.command("refine-done")
def transcript_refine_done_cmd(
    project: Path = typer.Option(..., "--project"),
    notes: str | None = typer.Option(None, "--notes", help="Short note, up to 2000 characters."),
    expected_fingerprint: str | None = typer.Option(
        None,
        "--expected-fingerprint",
        help="Refuse if the transcript no longer matches this fingerprint from refine-status.",
    ),
) -> None:
    gate = TranscriptRefineService(ProjectWorkspace.open(project))
    if agent_is_held(gate.ws.project):
        result = submit_gate_stamp(
            gate,
            "done",
            notes,
            expected_fingerprint=expected_fingerprint,
        )
    else:
        result = gate.mark_done(
            notes=notes, source=writer_label("cli"), expected_fingerprint=expected_fingerprint
        )
    typer.echo(json.dumps(result, indent=2))


@transcript_app.command("refine-waive")
def transcript_refine_waive_cmd(
    project: Path = typer.Option(..., "--project"),
    reason: str = typer.Option(..., "--reason", help="Why, up to 2000 characters."),
) -> None:
    gate = TranscriptRefineService(ProjectWorkspace.open(project))
    if agent_is_held(gate.ws.project):
        result = submit_gate_stamp(gate, "waived", reason)
    else:
        result = gate.waive(reason=reason, source=writer_label("cli"))
    typer.echo(json.dumps(result, indent=2))


@context_app.command("show")
def transcript_context_show_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    typer.echo(json.dumps(TranscriptPrecorrectService(ws).get_context(), indent=2))


@context_app.command("set")
def transcript_context_set_cmd(
    project: Path = typer.Option(..., "--project"),
    context_file: Path | None = typer.Option(
        None, "--file", help="YAML file to merge into transcript_context.yaml"
    ),
    show_title: str | None = typer.Option(None, "--show-title"),
    guest_name: list[str] = typer.Option(None, "--guest-name"),
    term: list[str] = typer.Option(None, "--term"),
    remove_term: list[str] = typer.Option(None, "--remove-term"),
    remove_guest_name: list[str] = typer.Option(None, "--remove-guest-name"),
) -> None:
    ws = ProjectWorkspace.open(project)
    svc = TranscriptPrecorrectService(ws)
    if not context_file and not (
        show_title or guest_name or term or remove_term or remove_guest_name
    ):
        raise typer.BadParameter("Provide --file or at least one field flag")
    try:
        data: dict[str, Any] = {}
        if context_file:
            loaded = yaml.safe_load(context_file.read_text(encoding="utf-8"))
            data = {} if loaded is None else loaded
            if not isinstance(data, dict):
                raise ValueError("Context file must contain a YAML mapping")
        if show_title:
            data["show_title"] = show_title
        update: dict[str, Any] = {
            "values": data,
            "guest_names": guest_name,
            "terms": term,
            "remove_terms": remove_term,
            "remove_guest_names": remove_guest_name,
        }
        held = svc.plan_vocabulary(**update) if must_ask(Effect.NO_STEP) else None
        path = None if held else svc.update_context(**update)
    except ValueError as exc:
        raise typer.BadParameter(str(exc)) from exc
    except TranscriptContextBusyError as exc:
        typer.echo(f"Error: {TRANSCRIPT_CONTEXT_BUSY_MESSAGE}", err=True)
        raise typer.Exit(1) from exc
    if held is None:
        typer.echo(f"Wrote {path}")
        return
    if held.beyond_vocabulary:
        settings = [
            "--show-title" if name == "show_title" and show_title else name
            for name in held.beyond_vocabulary
        ]
        asks = (held.terms, held.guest_names) != (held.base_terms, held.base_guest_names)
        refuse_beyond_vocabulary(settings, vocabulary_changes=asks)
    saved = submit_vocabulary(
        ws,
        terms=held.terms,
        guest_names=held.guest_names,
        base_revision=held.base_revision,
        base_terms=held.base_terms,
        base_guest_names=held.base_guest_names,
    )
    typer.echo(json.dumps(saved, indent=2))


def _echo_glossary(result: object) -> None:
    typer.echo(json.dumps(result, indent=2))


@glossary_app.command("suggest")
def transcript_glossary_suggest_cmd(
    project: Path = typer.Option(..., "--project"),
    heard: str = typer.Option(..., "--heard", help="The text as transcribed."),
    corrected: str = typer.Option(..., "--corrected", help="The text as fixed."),
) -> None:
    ws = ProjectWorkspace.open(project)
    _echo_glossary(GlossaryLearnService(ws).suggest(heard, corrected))


@glossary_app.command("add")
def transcript_glossary_add_cmd(
    project: Path = typer.Option(..., "--project"),
    heard: str = typer.Option(..., "--heard", help="The text as transcribed."),
    corrected: str = typer.Option(..., "--corrected", help="The text as fixed."),
) -> None:
    ws = ProjectWorkspace.open(project)
    if must_ask(Effect.NO_STEP):
        _echo_glossary(submit_glossary_add(ws, heard, corrected))
    else:
        _echo_glossary(GlossaryLearnService(ws).add(heard, corrected))


@glossary_app.command("apply")
def transcript_glossary_apply_cmd(
    project: Path = typer.Option(..., "--project"),
    dry_run: bool = typer.Option(
        False, "--dry-run", help="Preview what would change; write nothing."
    ),
    plan_token: str | None = typer.Option(
        None, "--plan-token", help="Apply only the plan a --dry-run returned."
    ),
) -> None:
    payload: dict[str, object] = {"dry_run": dry_run}
    if plan_token is not None:
        payload["expected_plan_token"] = plan_token
    _echo_glossary(submit_host_command_result(project, "ApplyWordList", payload))


@glossary_app.command("remove")
def transcript_glossary_remove_cmd(
    project: Path = typer.Option(..., "--project"),
    entry_id: str = typer.Option(..., "--id", help="Entry id from suggest, add or list."),
) -> None:
    ws = ProjectWorkspace.open(project)
    if must_ask(Effect.NO_STEP):
        _echo_glossary(submit_glossary_remove(ws, entry_id))
    else:
        _echo_glossary(GlossaryLearnService(ws).remove(entry_id))


@glossary_app.command("list")
def transcript_glossary_list_cmd(
    project: Path = typer.Option(..., "--project"),
) -> None:
    ws = ProjectWorkspace.open(project)
    _echo_glossary(GlossaryLearnService(ws).list())
