from __future__ import annotations

import dataclasses
import json
import os
import shutil
import subprocess
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, get_args

import pytest

from actors import NAMED_AGENT, guest_actor
from fixtures.command_samples import (
    ACTION_ID,
    APPROVED_CLIP,
    COMMENT_ID,
    OTHER_EDIT,
    OWN_AUTHOR,
    REVIEW_VERSION,
    SAMPLES,
    build_fixture_project,
    fixture_baseline,
)
from podcast_mcp.models import (
    AppliedEditRecord,
    DebleedSpan,
    EditDecision,
    RestoreDebleed,
    SocialClipCandidate,
    TimelineComment,
    TrackDebleed,
    load_project,
    save_project,
)
from podcast_mcp.models.actor import HostPerson, author_of
from podcast_mcp.models.agent_policy import (
    ActorClass,
    AgentReview,
    AgentRule,
    Allow,
    AllowOwn,
    Hold,
    HoldIf,
    Propose,
    Refuse,
    Verdict,
)
from podcast_mcp.models.edit_inverses import DebleedBefore
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.collaboration import ReviewRole
from podcast_mcp.services.collaboration.share import ShareService
from podcast_mcp.services.collaboration.share_capabilities import capabilities_for_role
from podcast_mcp.services.collaboration.share_comments import (
    share_add_comment,
    share_add_reply,
    share_set_action_done,
)
from podcast_mcp.services.document_sync import DocumentCommand, DocumentSyncService
from podcast_mcp.services.document_sync import actor_policy as policy_module
from podcast_mcp.services.document_sync.actor_policy import (
    ACTOR_CLASSES,
    AGENT_REVIEWS,
    guest_verdict,
    policy_matrix,
    verdict,
)
from podcast_mcp.services.document_sync.capabilities import (
    EDIT_COMMANDS,
    document_command_types_for_caps,
)
from podcast_mcp.services.document_sync.command_summary import generic_describer
from podcast_mcp.services.document_sync.commands import (
    INTERACTIVE_COMMAND,
    DocumentCommandType,
    command_context_for_share,
)
from podcast_mcp.services.document_sync.payloads import validate_payload
from podcast_mcp.services.document_sync.registry import COMMANDS
from podcast_mcp.util.binaries import FFmpegVersionProblem, resolve_ffmpeg
from podcast_mcp.util.coded_error import CodedError, CodedPermissionError, CodedValueError

ROOT = Path(__file__).resolve().parents[1]
GOLDEN = ROOT / "tests" / "fixtures" / "actor_policy_outcomes.json"
UPDATE_GOLDEN = os.environ.get("PODCAST_UPDATE_GOLDEN") == "1"
ALL_TYPES = sorted(get_args(DocumentCommandType))
HOST_AND_GUEST: tuple[ActorClass, ...] = tuple(c for c in ACTOR_CLASSES if c != "host_agent")
GUEST_ROLES = {
    "guest_viewer": "viewer",
    "guest_commenter": "commenter",
    "guest_editor": "editor",
}
COMMENT_PATH = {"AddComment", "AddReply", "SetActionDone"}
NEEDS_FFMPEG_TO_APPLY = {"ExtractRoomToneBed|host_person"}
REFUSED = "refused:share_capability_required"
CUSTOM_CAPABILITIES = (
    ["view", "play", "comment"],
    ["view", "comment"],
    ["view", "play", "comment", "reply", "action"],
    ["view", "play", "edit"],
    ["play"],
)
CUSTOM_TYPES = (
    *sorted(COMMENT_PATH),
    "SuggestPendingEdit",
    "UpdatePendingEdit",
    "SetClipGain",
    "DeleteClip",
    "EditSelectedRange",
    "UndoHistory",
    "RestoreHistory",
)
BARE_LABEL_OK = {
    "AddTrack",
    "ApplyAutoEdits",
    "ApplyFadeRecommendations",
    "CrossfadeJoins",
    "FadeJoins",
    "PrecorrectTranscript",
    "ProposeSocialClips",
    "ProposeTighten",
    "ReconcileTranscript",
    "SuppressBleed",
    "SuppressLowAudibility",
}


@dataclass(frozen=True)
class Case:
    command_type: str
    cls: ActorClass
    variant: str = ""
    override: Mapping[str, Any] = field(default_factory=dict)
    payload_rule: bool = False

    @property
    def key(self) -> str:
        return "|".join(part for part in (self.command_type, self.cls, self.variant) if part)


PAYLOAD_CASES = (
    Case("FillRoomTone", "guest_editor", "no_range", {"start_sec": None, "end_sec": None}, True),
    Case("SetFeedField", "guest_editor", "channel_key", {"key": "channel.title"}, True),
    Case("SetFeedField", "guest_editor", "by_agent", {"by": "agent"}, True),
    Case("AddEffect", "guest_editor", "model_param", {"params": {"model": "voice.onnx"}}, True),
)


OTHER_RETIME = {"id": OTHER_EDIT, "expected": fixture_baseline(OTHER_EDIT)}


def _cases() -> list[Case]:
    cases: list[Case] = []
    for command_type in ALL_TYPES:
        for cls in HOST_AND_GUEST:
            if command_type == "UpdatePendingEdit" and cls in ("guest_commenter", "guest_editor"):
                cases.append(Case(command_type, cls, "own"))
                cases.append(Case(command_type, cls, "other", OTHER_RETIME))
            else:
                cases.append(Case(command_type, cls))
    return cases + list(PAYLOAD_CASES)


CASES = _cases()


@dataclass(frozen=True)
class Cell:
    svc: DocumentSyncService
    file: Path


@pytest.fixture(scope="module")
def template(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("matrix") / "template")


@pytest.fixture
def fresh(template: Path, tmp_path: Path) -> Callable[[], Cell]:
    count = 0

    def copy() -> Cell:
        nonlocal count
        count += 1
        target = tmp_path / f"cell{count}"
        shutil.copytree(template.parent, target)
        return Cell(DocumentSyncService.open(target / template.name), target / template.name)

    return copy


@pytest.fixture(scope="module")
def golden() -> Any:
    recorded: dict[str, str] = (
        json.loads(GOLDEN.read_text(encoding="utf-8")) if GOLDEN.exists() else {}
    )
    yield recorded
    if UPDATE_GOLDEN:
        GOLDEN.write_text(json.dumps(recorded, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def _command(
    svc: DocumentSyncService, command_type: str, role: str, override: Mapping[str, Any]
) -> DocumentCommand:
    payload = {**SAMPLES[command_type](svc.ws.project), **override}
    return DocumentCommand(
        type=command_type,  # type: ignore[arg-type]
        payload=dict(validate_payload(command_type, payload)),
        client_id="matrix",
        role=role,  # type: ignore[arg-type]
        client_seq=None,
    )


def _token(cell: Cell, caps: list[str]) -> str:
    with write_grant(WriteGrantKind.DISPATCHER):
        row = ShareService(cell.svc.ws).create(
            review_version_id=REVIEW_VERSION, capabilities=caps, follow_latest=True
        )
    return str(row["token"])


def _share_call(cell: Cell, command_type: str, caps: list[str]) -> None:
    token = _token(cell, caps)
    if command_type == "AddComment":
        share_add_comment(token, body="b", author="g", timeline_start=1.0)
    elif command_type == "AddReply":
        share_add_reply(token, COMMENT_ID, body="b", author="g")
    else:
        share_set_action_done(token, COMMENT_ID, ACTION_ID)


def _submit_as_host(cell: Cell, command_type: str, override: Mapping[str, Any]) -> None:
    svc = cell.svc
    svc.submit(
        _command(svc, command_type, "viewer", override),
        actor=HostPerson("studio", "matrix"),
        intent="apply",
        trusted_context=INTERACTIVE_COMMAND,
    )


def _submit_as_guest(
    cell: Cell, command_type: str, caps: list[str], override: Mapping[str, Any]
) -> None:
    svc = cell.svc
    svc.submit(
        _command(svc, command_type, "guest", override),
        actor=guest_actor(caps, OWN_AUTHOR, client_id="matrix"),
        intent="apply",
        audience="guest",
        trusted_context=command_context_for_share(caps),
    )


def _run(
    cell: Cell, command_type: str, caps: list[str] | None, override: Mapping[str, Any]
) -> None:
    if caps is None:
        _submit_as_host(cell, command_type, override)
    elif command_type in COMMENT_PATH:
        _share_call(cell, command_type, caps)
    else:
        _submit_as_guest(cell, command_type, caps, override)


def _pending_ids(cell: Cell) -> set[str]:
    return {d.id for d in load_project(cell.file).edit_decisions}


def _document(cell: Cell) -> str:
    return load_project(cell.file).model_dump_json(exclude={"history", "document_sync", "meta"})


def _observe(
    cell: Cell, command_type: str, caps: list[str] | None, override: Mapping[str, Any]
) -> str:
    pending = _pending_ids(cell)
    clips = [c.model_dump() for c in load_project(cell.file).clips]
    document = _document(cell)
    try:
        _run(cell, command_type, caps, override)
    except FFmpegVersionProblem as exc:
        pytest.skip(f"needs the pinned FFmpeg: {str(exc)[:60]}")
    except CodedError as exc:
        if isinstance(exc, CodedPermissionError) and exc.code == "share_capability_required":
            return REFUSED
        return f"handler_error:{exc.code}"
    after = [c.model_dump() for c in load_project(cell.file).clips]
    if _pending_ids(cell) - pending and after == clips:
        return "pending"
    return "unchanged" if _document(cell) == document else "applied"


def _caps_for(cls: ActorClass) -> list[str] | None:
    return None if cls == "host_person" else capabilities_for_role(GUEST_ROLES[cls])


def _agrees(expected: Verdict, outcome: str, *, own_target: bool = True) -> bool:
    match expected:
        case Verdict.REFUSE:
            return outcome == REFUSED
        case Verdict.PROPOSE:
            return outcome == "pending" or outcome.startswith("handler_error:")
        case Verdict.ALLOW_OWN:
            return (outcome != REFUSED) if own_target else (outcome == REFUSED)
        case _:
            return outcome != REFUSED


@pytest.mark.parametrize("case", CASES, ids=lambda c: c.key)
def test_table_matches_today_for_hosts_and_guests(
    fresh: Callable[[], Cell], golden: dict[str, str], case: Case
) -> None:
    if case.key in NEEDS_FFMPEG_TO_APPLY:
        try:
            resolve_ffmpeg()
        except FFmpegVersionProblem as exc:
            pytest.skip(f"needs the pinned FFmpeg: {str(exc)[:60]}")
    outcome = _observe(fresh(), case.command_type, _caps_for(case.cls), case.override)
    expected = verdict(case.cls, case.command_type)
    if case.payload_rule:
        assert outcome == REFUSED
    else:
        assert _agrees(expected, outcome, own_target=case.variant != "other"), (case.key, outcome)
    if UPDATE_GOLDEN:
        golden[case.key] = outcome
    else:
        assert outcome == golden.get(case.key), case.key


def test_an_editor_retimes_another_persons_suggestion(fresh: Callable[[], Cell]) -> None:
    assert verdict("guest_editor", "UpdatePendingEdit") is Verdict.ALLOW
    outcome = _observe(fresh(), "UpdatePendingEdit", capabilities_for_role("editor"), OTHER_RETIME)
    assert outcome == "applied"


@pytest.mark.parametrize("caps", CUSTOM_CAPABILITIES, ids=lambda c: "+".join(c))
@pytest.mark.parametrize("command_type", CUSTOM_TYPES)
def test_custom_capabilities_get_the_verdict_they_get_today(
    fresh: Callable[[], Cell], command_type: str, caps: list[str]
) -> None:
    expected = guest_verdict(caps, command_type)
    targets = (
        {"own": {}, "other": OTHER_RETIME} if command_type == "UpdatePendingEdit" else {"": {}}
    )
    for target, override in targets.items():
        outcome = _observe(fresh(), command_type, caps, override)
        assert _agrees(expected, outcome, own_target=target != "other"), (target, outcome)


def test_capabilities_sets_agree_with_the_table() -> None:
    roles = {role: capabilities_for_role(role.value) for role in ReviewRole}
    for command_type, spec in COMMANDS.items():
        if spec.family == "comments":
            continue
        for role, caps in roles.items():
            listed = command_type in document_command_types_for_caps(caps)
            assert listed == (guest_verdict(caps, command_type) is not Verdict.REFUSE), (
                command_type,
                role,
            )
        editor = guest_verdict(roles[ReviewRole.EDITOR], command_type)
        commenter = guest_verdict(roles[ReviewRole.COMMENTER], command_type)
        assert (command_type in EDIT_COMMANDS) == (
            editor is Verdict.ALLOW and commenter is not Verdict.ALLOW
        ), command_type


@pytest.mark.parametrize("rule", [Hold(), Propose("range"), Allow("x"), AllowOwn("x"), Refuse("x")])
def test_guest_and_host_columns_ignore_the_agent_rule(
    monkeypatch: pytest.MonkeyPatch, rule: AgentRule
) -> None:
    columns = [c for c in ACTOR_CLASSES if c != "host_agent"]
    baseline = {(t, c): verdict(c, t) for t in COMMANDS for c in columns}
    for command_type, spec in COMMANDS.items():
        swapped = {**COMMANDS, command_type: dataclasses.replace(spec, agent=rule)}
        with monkeypatch.context() as patch:
            patch.setattr(policy_module, "COMMANDS", swapped)
            assert {(t, c): verdict(c, t) for t in COMMANDS for c in columns} == baseline


def _protected_state(cell: Cell) -> dict[str, Any]:
    project = load_project(cell.file)
    return {
        "clips": [c.model_dump_json() for c in project.clips],
        "tracks": [t.model_dump_json() for t in project.tracks],
        "mix": project.mix.model_dump_json(),
        "transcript": project.transcript_data.model_dump_json(),
        "chapters": [c.model_dump_json() for c in project.editorial.chapters],
        "feed": project.feed.model_dump_json(),
        "approved_clips": [
            (c.id, c.start, c.end, c.title_suggestion)
            for c in project.social.clip_candidates
            if c.approved
        ],
        "pending": {d.id: d.model_dump_json() for d in project.edit_decisions if not d.applied},
        "closed": {
            **{f"{c.id}": c.resolved for c in project.review.comments},
            **{f"{c.id}/{a.id}": a.done for c in project.review.comments for a in c.action_items},
        },
    }


@pytest.mark.parametrize(
    "command_type", sorted(t for t, s in COMMANDS.items() if isinstance(s.agent, Allow))
)
def test_allow_rows_change_nothing_the_host_decided(
    fresh: Callable[[], Cell], command_type: str
) -> None:
    cell = fresh()
    before = _protected_state(cell)
    assert APPROVED_CLIP in {c[0] for c in before["approved_clips"]}
    _observe(cell, command_type, None, {})
    after = _protected_state(cell)
    for name in ("pending", "closed"):
        assert {k: v for k, v in after[name].items() if k in before[name]} == before[name]
    others = {"pending", "closed"}
    assert {k: v for k, v in after.items() if k not in others} == {
        k: v for k, v in before.items() if k not in others
    }


@pytest.mark.parametrize("review", AGENT_REVIEWS)
def test_every_command_has_an_agent_rule(review: str) -> None:
    for command_type, spec in COMMANDS.items():
        assert isinstance(spec.agent, Hold | HoldIf | Propose | Allow | AllowOwn | Refuse), (
            command_type
        )
        assert (command_type, "host_agent") in policy_matrix(review)  # type: ignore[arg-type]


def test_override_carrying_payloads_are_never_agent_allowed() -> None:
    carrying = {t for t, s in COMMANDS.items() if "override_audio_checks" in s.payload.model_fields}
    assert carrying
    for command_type in carrying:
        assert isinstance(COMMANDS[command_type].agent, Hold | HoldIf | Propose | Refuse), (
            command_type
        )


def _described(template: Path, command_type: str, **extra: Any) -> str:
    payload = {**SAMPLES[command_type](load_project(template)), **extra}
    validated = dict(validate_payload(command_type, payload))
    return COMMANDS[command_type].describe(validated).text


def test_every_hold_summary_names_its_operands(template: Path) -> None:
    held = sorted(t for t, s in COMMANDS.items() if isinstance(s.agent, Hold | HoldIf))
    for command_type in held:
        text = _described(template, command_type)
        bare = generic_describer(COMMANDS[command_type].payload.__name__)({}).text
        assert "token" not in text.lower(), (command_type, text)
        assert command_type in BARE_LABEL_OK or text != bare, (command_type, text)
        if "override_audio_checks" in COMMANDS[command_type].payload.model_fields:
            overridden = _described(template, command_type, override_audio_checks=True)
            assert "override" in overridden.lower(), (command_type, overridden)


def test_the_host_person_may_do_everything_and_deciding_is_never_an_agents() -> None:
    required = policy_matrix("required")
    assert {v for (t, c), v in required.items() if c == "host_person"} == {Verdict.ALLOW}
    for command_type in ("ApproveEdits", "ApplySuggestedActions", "ApproveSocialClips"):
        assert required[(command_type, "host_agent")] is Verdict.REFUSE
    for command_type in ("UndoHistory", "RedoHistory", "RestoreHistory"):
        assert required[(command_type, "host_agent")] is Verdict.REFUSE


NO_HISTORY_STEP = frozenset(
    {
        "SetTranscriptVocabulary",
        "AddGlossaryEntry",
        "RemoveGlossaryEntry",
        "SetExpectedSpeakerCount",
        "SetActiveReviewVersion",
        "ClearReviewApproval",
        "OpenNetworkViewer",
    }
)


def test_turning_agent_review_off_frees_only_what_it_held_or_proposed() -> None:
    required, off = policy_matrix("required"), policy_matrix("off")
    explicit = {t for t, s in COMMANDS.items() if s.agent_off is not None}
    assert explicit == {
        "ApproveEdits",
        "UpdatePendingEdit",
        "UndoHistory",
        "RedoHistory",
        "RestoreAppliedEdit",
        "RenameSnapshot",
        "DeleteSnapshot",
        "EditSelectedRange",
        "UpdateSocialClip",
        "RejectSocialClips",
        "UpdateSocialClipDetails",
        "DeleteSocialClip",
        "RestoreClipBleed",
        "StampReviewGate",
        "AssignRecordTrack",
        *NO_HISTORY_STEP,
    }
    for key, verdict_required in required.items():
        if key[1] != "host_agent":
            assert off[key] is verdict_required
        elif key[0] == "EditSelectedRange":
            assert off[key] is Verdict.PROPOSE
        elif key[0] in NO_HISTORY_STEP | {"StampReviewGate", "AssignRecordTrack"}:
            assert off[key] is Verdict.ALLOW
        elif key[0] in explicit:
            assert off[key] is Verdict.ALLOW_OWN
        elif verdict_required in (Verdict.HOLD, Verdict.PROPOSE):
            assert off[key] is Verdict.ALLOW
        else:
            assert off[key] is verdict_required


def test_a_hold_never_reaches_a_guest_or_the_host_through_the_agent_rule() -> None:
    matrix = policy_matrix("required")
    held = {t for (t, c), v in matrix.items() if v is Verdict.HOLD}
    assert held == {t for t, s in COMMANDS.items() if isinstance(s.agent, Hold | HoldIf)}
    assert {c for (t, c), v in matrix.items() if v is Verdict.HOLD} == {"host_agent"}


def test_an_unknown_command_has_no_verdict() -> None:
    with pytest.raises(CodedValueError, match="unknown document command"):
        verdict("host_person", "NoSuchCommand")


def test_generated_policy_contract_is_current() -> None:
    result = subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "export_actor_policy.py"), "--check"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    contract = json.loads((ROOT / "contracts" / "actor-policy.json").read_text(encoding="utf-8"))
    assert "read as allow" in contract["agent_review_off"]
    assert set(contract["commands"]) == set(ALL_TYPES)
    names = {
        Hold: "hold",
        HoldIf: "hold_if",
        Propose: "propose",
        Allow: "allow",
        AllowOwn: "allow_own",
        Refuse: "refuse",
    }
    for command_type, entry in contract["commands"].items():
        rule = COMMANDS[command_type].agent
        assert entry["agent"] == {"rule": names[type(rule)], **dataclasses.asdict(rule)}
        expected = {c: verdict(c, command_type) for c in ACTOR_CLASSES}
        assert entry["verdicts"] == {c: v.value for c, v in expected.items()}
        off = {c: verdict(c, command_type, agent_review="off") for c in ACTOR_CLASSES}
        assert entry["verdicts_off"] == {c: v.value for c, v in off.items()}
        explicit = COMMANDS[command_type].agent_off
        assert ("agent_off" in entry) == (explicit is not None)
        if explicit is not None:
            assert entry["agent_off"] == {
                "rule": names[type(explicit)],
                **dataclasses.asdict(explicit),
            }


def test_samples_cover_every_command(template: Path) -> None:
    assert set(SAMPLES) == set(ALL_TYPES)
    project = load_project(template)
    for command_type, sample in SAMPLES.items():
        validate_payload(command_type, sample(project))


AGENT_OWN_EDIT = "agent-edit"
AGENT_OWN_COMMENT = "agent-comment"
AGENT_OWN_SOCIAL = "agent-social"
AGENT_OWN_TARGETS: dict[str, dict[str, Any]] = {
    "RejectEdits": {"ids": [AGENT_OWN_EDIT]},
    "UpdateComment": {"comment_id": AGENT_OWN_COMMENT},
    "DeleteComment": {"comment_id": AGENT_OWN_COMMENT},
}
AGENT_AUTHOR = author_of(NAMED_AGENT)
PREVIEW_ANSWERS = {"RestoreAppliedEdit"}


def _agent_cell(fresh: Callable[[], Cell], review: str = "required") -> Cell:
    from podcast_mcp.util.hashing import sha256_file

    cell = fresh()
    project = load_project(cell.file)
    project.meta.agent_review = review  # type: ignore[assignment]
    project.edit_decisions.append(
        EditDecision(
            id=AGENT_OWN_EDIT,
            track_id="c",
            start=6.0,
            end=6.5,
            reason="agent:suggest",
            author=AGENT_AUTHOR,
            queued_under="off" if review == "off" else "required",
            review_required=True,
            applied=False,
        )
    )
    project.review.comments.append(
        TimelineComment(
            id=AGENT_OWN_COMMENT,
            body="mine",
            author=AGENT_AUTHOR,
            created_at="2026-01-01T00:00:00Z",
            timeline_start=3.0,
        )
    )
    project.social.clip_candidates.append(
        SocialClipCandidate(
            id=AGENT_OWN_SOCIAL,
            track_id="a",
            start=9.0,
            end=12.0,
            author=AGENT_AUTHOR,
        )
    )
    raw_b = project.workspace_path() / "raw" / "b.wav"
    debleed_b = project.artifacts_dir() / "debleed" / "b.wav"
    debleed_b.parent.mkdir(parents=True, exist_ok=True)
    debleed_b.write_bytes(raw_b.read_bytes())
    track_b = project.track_by_id("b")
    assert track_b is not None
    track_b.debleed = TrackDebleed(
        path="artifacts/debleed/b.wav",
        source_sha256=sha256_file(raw_b),
        config_hash="0" * 16,
        regime="same_room",
        spans=[DebleedSpan(start_s=1.0, end_s=2.0, depth_db=12.0)],
        reduction_db=12.0,
    )
    project.editorial.edit_log.append(
        AppliedEditRecord(
            id="agent-debleed-b",
            operation="debleed_tracks",
            applied_at="2026-01-01T00:00:00Z",
            track_ids=["b"],
            applied_by=AGENT_AUTHOR,
            inverse=RestoreDebleed(
                tracks=[
                    DebleedBefore(
                        track_id="b",
                        prev_debleed=None,
                        applied_debleed=track_b.debleed.model_copy(deep=True),
                    )
                ]
            ),
        )
    )
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(project)
    return Cell(DocumentSyncService.open(cell.file), cell.file)


def _as_agent(cell: Cell, command_type: str, override: Mapping[str, Any]) -> None:
    cell.svc.submit(_command(cell.svc, command_type, "agent", override), actor=NAMED_AGENT)


def _journal_rows(cell: Cell) -> int:
    return len(list(cell.svc.store.commands_after(0)))


def _without_pending_items(cell: Cell) -> str:
    return load_project(cell.file).model_dump_json(
        exclude={
            "history": True,
            "document_sync": True,
            "meta": True,
            "editorial": {"edit_decisions"},
        }
    )


def _agent_outcome(cell: Cell, command_type: str, override: Mapping[str, Any]) -> str:
    try:
        _as_agent(cell, command_type, override)
    except FFmpegVersionProblem as exc:
        pytest.skip(f"needs the pinned FFmpeg: {str(exc)[:60]}")
    except CodedPermissionError as exc:
        return f"refused:{exc.code}"
    except CodedError as exc:
        return f"handler_error:{exc.code}"
    return "ran"


AGENT_CELLS = [
    pytest.param(t, review, v, id=f"{t}|{review}|{v.value}")
    for review in AGENT_REVIEWS
    for t in ALL_TYPES
    if (v := verdict("host_agent", t, agent_review=review)) is not Verdict.ALLOW_OWN
]


@pytest.mark.parametrize(("command_type", "review", "expected"), AGENT_CELLS)
def test_the_agent_column_drives_real_submits(
    fresh: Callable[[], Cell], command_type: str, review: AgentReview, expected: Verdict
) -> None:
    cell = _agent_cell(fresh, review)
    known = _pending_ids(cell)
    rows = _journal_rows(cell)
    document = _without_pending_items(cell)
    outcome = _agent_outcome(cell, command_type, {})
    added = [d for d in load_project(cell.file).edit_decisions if d.id not in known]
    effective = (
        verdict("host_agent", command_type, agent_review=review, project=load_project(cell.file))
        if isinstance(COMMANDS[command_type].agent, HoldIf)
        else expected
    )
    match effective:
        case Verdict.REFUSE:
            assert outcome == "refused:actor_not_permitted"
            assert _journal_rows(cell) == rows
            assert not added
            assert _without_pending_items(cell) == document
        case Verdict.HOLD:
            assert outcome == "ran"
            if command_type in PREVIEW_ANSWERS:
                assert not added
                return
            assert [(d.type.value, d.author) for d in added] == [("command", AGENT_AUTHOR)]
            assert added[0].command_proposal is not None
            assert added[0].command_proposal.command_type == command_type
            assert _without_pending_items(cell) == document
        case Verdict.PROPOSE:
            assert not outcome.startswith("refused"), outcome
            assert all(d.author == AGENT_AUTHOR and d.review_required for d in added), added
            assert not [d for d in added if d.applied]
        case _:
            assert not outcome.startswith("refused"), outcome
            assert not [d for d in added if d.type.value == "command"]


def _restore_bleed_target(cell: Cell) -> dict[str, Any]:
    from podcast_mcp.services.document.bleed_inspection import inspect_clip_bleed

    inspection = inspect_clip_bleed(cell.svc.ws, "moved", track_id="b")
    assert inspection.regions[0].target is not None
    return {"target": inspection.regions[0].target.model_dump(mode="json")}


AGENT_OWN_OFF_TARGETS: dict[str, dict[str, Any] | Callable[[Cell], dict[str, Any]]] = {
    "ApproveEdits": {"ids": [AGENT_OWN_EDIT]},
    "UpdatePendingEdit": {
        "id": AGENT_OWN_EDIT,
        "start": 6.1,
        "end": 6.4,
        "expected": {
            "track_id": "c",
            "type": "remove",
            "timebase": "source",
            "start": 6.0,
            "end": 6.5,
        },
    },
    "UpdateSocialClip": {"id": AGENT_OWN_SOCIAL, "start": 9.5, "end": 11.5},
    "UpdateSocialClipDetails": {"id": AGENT_OWN_SOCIAL, "title": "Agent clip"},
    "RejectSocialClips": {"ids": [AGENT_OWN_SOCIAL]},
    "DeleteSocialClip": {"id": AGENT_OWN_SOCIAL},
    "RestoreClipBleed": _restore_bleed_target,
}
OWN_STEP_TYPES = ("UndoHistory", "RedoHistory")


OWN_CELLS = [
    pytest.param(t, review, id=f"{t}|{review}")
    for review in AGENT_REVIEWS
    for t in sorted(AGENT_OWN_TARGETS | AGENT_OWN_OFF_TARGETS)
    if verdict("host_agent", t, agent_review=review) is Verdict.ALLOW_OWN
]


@pytest.mark.parametrize(("command_type", "review"), OWN_CELLS)
def test_an_agent_changes_only_its_own_item(
    fresh: Callable[[], Cell], command_type: str, review: str
) -> None:
    entry = (AGENT_OWN_TARGETS | AGENT_OWN_OFF_TARGETS)[command_type]
    cell = _agent_cell(fresh, review)
    target = entry(cell) if callable(entry) else entry
    assert _agent_outcome(cell, command_type, target) == "ran"
    other = _agent_cell(fresh, review)
    rows = _journal_rows(other)
    assert _agent_outcome(other, command_type, {}) == "refused:actor_not_permitted"
    assert _journal_rows(other) == rows


@pytest.mark.parametrize("command_type", OWN_STEP_TYPES)
def test_an_agent_moves_only_its_own_head_step_at_off(
    fresh: Callable[[], Cell], command_type: str
) -> None:
    assert verdict("host_agent", command_type) is Verdict.REFUSE
    assert verdict("host_agent", command_type, agent_review="off") is Verdict.ALLOW_OWN
    cell = _agent_cell(fresh, "off")
    head = {"expected_head_id": cell.svc.ws.project.history.head_id()}
    assert _agent_outcome(cell, command_type, head) == "refused:actor_not_permitted"
    assert _agent_outcome(cell, "SetClipGain", {}) == "ran"
    head = {"expected_head_id": cell.svc.ws.project.history.head_id()}
    if command_type == "RedoHistory":
        assert _agent_outcome(cell, "UndoHistory", head) == "ran"
        head = {"expected_head_id": cell.svc.ws.project.history.head_id()}
    assert _agent_outcome(cell, command_type, head) == "ran"


def test_every_agent_cell_is_covered_by_a_parametrized_case() -> None:
    covered = {p.values[0] for p in AGENT_CELLS} | {p.values[0] for p in OWN_CELLS}
    covered |= set(OWN_STEP_TYPES)
    assert covered == set(ALL_TYPES)
