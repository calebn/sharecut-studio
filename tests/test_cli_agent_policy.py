from __future__ import annotations

import hashlib
import json
import re
import shlex
import shutil
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import typer
from tests.test_video_export_entry_points import episode as episode
from tests.test_video_export_entry_points import show as show
from tests.test_video_picture_commands import _episode as captioned_episode
from typer.testing import CliRunner

from fixtures.command_samples import SAMPLES, build_fixture_project
from podcast_mcp.cli import agent_policy
from podcast_mcp.cli import video as video_cli
from podcast_mcp.cli.actor_boundary import AGENT_MARKERS, resolve_cli_actor
from podcast_mcp.cli.handoff import takes_path
from podcast_mcp.cli.main import app
from podcast_mcp.cli.progress import install_cli_progress
from podcast_mcp.feed.show_store import ShowStore, default_directory
from podcast_mcp.mcp.server import mcp as mcp_server
from podcast_mcp.mcp.tools import episode as episode_tools
from podcast_mcp.mcp.tools import ingest as mcp_tools
from podcast_mcp.models import load_project, save_project
from podcast_mcp.models.actor import HostAgent, HostPerson, acting_as
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document_sync import DocumentSyncService
from podcast_mcp.util.coded_error import CodedPermissionError

pytestmark = pytest.mark.agent_review_required

RUN = CliRunner()


def _leaves(command: Any, path: tuple[str, ...] = ()) -> dict[str, Any]:
    if not hasattr(command, "commands"):
        return {".".join(path): command}
    found = {".".join(path): command} if path and command.invoke_without_command else {}
    for name, sub in command.commands.items():
        found |= _leaves(sub, (*path, name))
    return found


LEAVES = _leaves(typer.main.get_command(app))
APPLY = (
    "storage.clear-other-previews",
    "storage.collect",
    "storage.release-local",
    "storage.set-mode",
)
WRITING: dict[str, list[str]] = {
    **{op: ["--apply"] for op in APPLY},
}
FEED = {"feed.set": ["channel.title", "x"], "feed.unset": ["channel.title"]}
GATED_ARGS: dict[str, str] = {
    "apply-edits": "",
    "propose-edits": "",
    "redo": "",
    "undo": "",
    "clips.approve": "--ids social-1",
    "clips.propose": "",
    "comment.add": "--body x --author host --start 1",
    "comment.add-action": "--id seed-comment --text t",
    "comment.delete": "--id seed-comment",
    "comment.done": "--id seed-comment --action-id seed-action --by host",
    "comment.reply": "--id seed-comment --body r --author host",
    "comment.resolve": "--id seed-comment --by host",
    "comment.update": "--id seed-comment --body z",
    "doc.submit": 'RenameProject --payload \'{"name":"N"}\'',
    "edit.add-chapter": "--at-time 5 --title N",
    "edit.apply-suggested": "",
    "edit.approve": "--ids other-edit",
    "edit.crossfade-joins": "--track a",
    "edit.cut-range": "--track c --start 5 --end 5.5",
    "edit.cut-text": "--query welcome",
    "edit.cut-utterance": "--index 0",
    "edit.delete-clips": "--ids touch",
    "edit.duck": "",
    "edit.fade-joins": "--track a",
    "edit.insert-gap": "--at 6",
    "edit.move": "--from-start 0 --from-end 1 --to 6",
    "edit.move-clips": "--clips-json {clips}",
    "edit.paste-segment": "--at 6 --clipboard {clipboard}",
    "edit.propose-range-cut": "--start 11 --end 12",
    "edit.reconcile-transcript": "--apply",
    "edit.reject": "--ids other-edit",
    "edit.remove-chapter": "--title Intro",
    "edit.restore-clip-bleed": "--target {target}",
    "edit.restore-edit": "--id missing",
    "edit.ripple-delete": "--start 6 --end 7",
    "edit.roll-join": "--left first --right touch --delta-sec 0.1",
    "edit.set-clip-auto-reduction": "--clip first --enabled",
    "edit.set-clip-fade": "--clip first --fade-in-ms 5",
    "edit.set-clip-join": "--left first --right touch --mode cut",
    "edit.shorten-gaps": "",
    "edit.strip-silence": "--track a",
    "edit.suppress-bleed": "",
    "edit.suppress-low-audibility": "",
    "edit.trim-clip": "--clip other --edge out --source-sec 15",
    "edit.update-chapter": "--title Intro --new-title X",
    "episode.reorder-track": "--id c --index 0",
    "episode.set-agent-review": "--mode off",
    "episode.set-join-fade-limit": "--ms 30",
    "episode.set-room-tone-extract": "--mode off",
    "episode.set-track-mute": "--id a",
    "episode.set-track-volume": "--id a --db -3",
    "history.restore": "--snapshot matrix",
    "history.snapshot.delete": "--snapshot matrix",
    "history.snapshot.rename": "--snapshot matrix --name n",
    "history.snapshot.save": "--name q",
    "history.snapshot.undelete": "--id matrix",
    "review.accept-session-suggestion": "--id missing",
    "review.select-session-take": "--id missing --take 0",
    "review.skip-session-suggestion": "--id missing",
    "segment.insert": "{segment} --at end",
    "segment.update": "first --version 2 --apply --expected-revision x",
    "speaker.label": "--track a --start 0 --end 1 --apply",
    "track.room-tone.clear": "--track a",
    "track.room-tone.extract": "--track a",
    "track.room-tone.keep": "--session s --participant p",
    "track.room-tone.replace": "--session s --participant p --track a",
    "transcript.cleanup-batch": "--track a --corrections-json {corrections}",
    "transcript.correct": "--track a --word-index 0 --text Hello",
    "transcript.correct-phrase": "--track a --start-word-index 0 --end-word-index 1 --text Hi",
    "transcript.find-replace": "--search hello --replace hi",
    "transcript.glossary.apply": "",
    "transcript.precorrect": "--apply",
    "transcript.set-word-timing": "--track a --word-index 0 --start 0 --end 0.3",
    "transcript.suppress-word": "--track a --word-index 0",
    "video.camera.rename": "camA Wide",
    "video.captions": "--on",
    "video.colors": "--text '#112233'",
    "video.font": "nunito",
    "video.framing.auto": "--shot s --aspect 9:16",
    "video.framing.camera": "camA --aspect 9:16 --zoom 1.5",
    "video.framing.shot": "s --aspect 9:16 --zoom 1.5",
    "video.outputs": "16:9=25",
    "video.overlay.add": "lower_third a --start 1 --end 3",
    "video.overlay.fit": "ov-1 --whole",
    "video.overlay.sound": "ov-1 --on",
    "video.overlay.move": "ov-1 --start 1",
    "video.overlay.remove": "ov-1",
    "video.overlay.text": "ov-1 --name N",
    "video.overlay.trim": "ov-1 --end 2",
    "video.overlay.update": "ov-1 --ref b",
    "video.program.angle": "s camA",
    "video.program.follow": "camA a",
    "video.program.mode": "manual",
    "video.program.params": "--recut-window 10",
    "video.program.pin": "camA --start 1 --end 2",
    "video.program.review": "",
    "video.program.unpin": "--shot s",
    "video.program.wide": "camA",
}
POSITIONAL_PROJECT = {"segment.insert", "segment.update"}


@pytest.fixture(scope="module")
def built(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return build_fixture_project(tmp_path_factory.mktemp("built") / "episode")


@pytest.fixture
def project(built: Path, tmp_path: Path) -> Path:
    return shutil.copytree(built.parent, tmp_path / "episode") / built.name


@pytest.fixture
def agent(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CLAUDECODE", "1")


def _files(root: Path) -> dict[str, str]:
    return {
        str(p.relative_to(root)): hashlib.sha256(p.read_bytes()).hexdigest()
        for p in root.rglob("*")
        if p.is_file()
        and not p.name.endswith((".lock", "-wal", "-shm"))
        and p.parent.name != "room_tone_pools"
    }


def _waiting_argv(op: str, project: Path) -> list[str]:
    given = WRITING.get(op, [])
    argv = op.split(".") + FEED.get(op, [])
    for param in LEAVES[op].params:
        if param.param_type_name == "option":
            if "--project" in param.opts:
                argv += ["--project", str(project)]
            elif param.required and not set(param.opts) & set(given):
                argv += [param.opts[0], "1"]
        elif param.name == "project":
            argv.append(str(project))
        elif param.required and op not in FEED:
            argv.append(str(project) if takes_path(param) else "x")
    return argv + given


def test_every_command_is_classified_once() -> None:
    tables = [
        agent_policy.READS,
        agent_policy.GATED,
        agent_policy.SUBMITS_WHEN_HELD,
        agent_policy.OPEN,
        frozenset(agent_policy.EXPORTS),
        frozenset(agent_policy.WAITS),
    ]
    assert frozenset().union(*tables) == set(LEAVES)
    assert sum(map(len, tables)) == len(LEAVES)
    assert set(GATED_ARGS) == agent_policy.GATED


def test_every_named_tool_is_registered() -> None:
    tools = {tool.name for tool in mcp_server._tool_manager.list_tools()}
    named = {row.tool for row in agent_policy.WAITS.values() if row.tool}
    assert named | set(agent_policy.EXPORTS.values()) <= tools


@pytest.mark.parametrize("op", sorted(agent_policy.WAITS))
@pytest.mark.usefixtures("agent")
def test_a_waiting_command_is_refused_and_writes_nothing(op: str, project: Path) -> None:
    before = _files(project.parent)
    result = RUN.invoke(app, _waiting_argv(op, project))
    assert result.exit_code == 1, result.output
    assert "actor_not_permitted" in result.output and "agent:claude-code" in result.output
    assert "PODCAST_ACTOR" not in result.output
    assert _files(project.parent) == before


@pytest.mark.usefixtures("agent")
def test_an_extension_command_runs_for_an_agent() -> None:
    extended, group = typer.Typer(), typer.Typer()
    extended.add_typer(group, name="acme")

    @group.command("stats")
    def stats(out: Path = typer.Option(...)) -> None:
        typer.echo("counted")

    install_cli_progress(extended)
    with acting_as(resolve_cli_actor()):
        ran = RUN.invoke(extended, ["acme", "stats", "--out", __file__])
    assert ran.exit_code == 0 and "counted" in ran.output, ran.output


class _Submitted(BaseException):
    """Not an Exception, so no command can catch it."""


@pytest.mark.parametrize("op", sorted(GATED_ARGS))
def test_a_gated_command_writes_only_by_submitting(
    op: str, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    copied = RUN.invoke(
        app, ["edit", "copy-segment", "--project", str(project), "--start", "0", "--end", "1"]
    )
    segment = ""
    if op == "segment.insert":
        saved = RUN.invoke(
            app,
            [
                "segment",
                "save",
                "--project",
                str(project),
                "--name",
                "seg",
                "--kind",
                "intro",
                "--range",
                "0:00-0:02",
            ],
        )
        assert saved.exit_code == 0, saved.output
        segment = saved.output.split()[1]
    target = SAMPLES["RestoreClipBleed"](load_project(project))["target"]
    files = {"clipboard": copied.stdout, "target": json.dumps(target)}
    for name, text in files.items():
        (tmp_path / name).write_text(text, encoding="utf-8")
    values = {
        "{clipboard}": str(tmp_path / "clipboard"),
        "{segment}": segment,
        "{target}": str(tmp_path / "target"),
        "{clips}": json.dumps([{"clip_id": "moved", "timeline_start": 12.0, "track_id": "b"}]),
        "{corrections}": json.dumps({"words": [{"word_index": 0, "text": "Hello"}]}),
    }
    found = SimpleNamespace(cx=0.5, cy=0.5, zoom=1.5, to_dict=dict)
    framing = {"shot_id": "s", "framing": {"aspect": "9:16", "zoom": 1.5}}
    monkeypatch.setattr(
        video_cli,
        "find_auto_framing",
        lambda *_a, **_k: SimpleNamespace(found=found, payload=framing),
    )

    def stop(*_args: Any, **_kwargs: Any) -> None:
        raise _Submitted

    monkeypatch.setattr(DocumentSyncService, "submit", stop)
    monkeypatch.setenv("CLAUDECODE", "1")
    where = [str(project)] if op in POSITIONAL_PROJECT else ["--project", str(project)]
    given = [values.get(token, token) for token in shlex.split(GATED_ARGS[op])]
    before = _files(project.parent)
    with pytest.raises(_Submitted):
        result = RUN.invoke(
            app, [*op.split("."), *(where + given if op in POSITIONAL_PROJECT else given + where)]
        )
        pytest.fail(result.output)
    assert _files(project.parent) == before


@pytest.mark.usefixtures("agent")
def test_an_agent_exports_new_files_and_is_refused_a_taken_name(project: Path) -> None:
    export = ["transcript", "export", "--project", str(project), "--format", "md"]
    assert RUN.invoke(app, export).exit_code == 0
    before = _files(project.parent)
    again = RUN.invoke(app, export)
    assert again.exit_code == 1 and "export_transcript" in again.output, again.output
    assert _files(project.parent) == before
    assert RUN.invoke(app, [*export, "--dry-run"]).exit_code == 0


@pytest.mark.parametrize("name", AGENT_MARKERS)
def test_a_marker_names_the_agent_and_podcast_actor_wins(
    name: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    for blank in ("", " ", "0", "false"):
        monkeypatch.setenv(name, blank)
        assert resolve_cli_actor() == HostPerson("cli", "cli")
    monkeypatch.setenv(name, "Some_Agent")
    assert resolve_cli_actor() == HostAgent(AGENT_MARKERS[name] or "some_agent", "cli")
    monkeypatch.setenv("PODCAST_ACTOR", "host")
    assert resolve_cli_actor() == HostPerson("cli", "cli")
    monkeypatch.setenv("PODCAST_ACTOR", "agent:x")
    assert resolve_cli_actor() == HostAgent("x", "cli")


@pytest.mark.usefixtures("agent")
def test_off_runs_a_waiting_command_but_never_the_setting(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    off = ["episode", "set-agent-review", "--project", str(project), "--mode", "off"]
    add = ["episode", "add-track", "--project", str(project), "--id", "extra"]
    add += ["--file", str(project.parent / "raw" / "a.wav")]
    assert RUN.invoke(app, off).exit_code == 1
    refused = RUN.invoke(app, add)
    assert refused.exit_code == 1
    assert "actor_not_permitted" in refused.output
    monkeypatch.setenv("PODCAST_ACTOR", "host")
    assert RUN.invoke(app, off).exit_code == 0
    monkeypatch.delenv("PODCAST_ACTOR")
    added = RUN.invoke(app, add)
    assert added.exit_code == 0, added.output
    assert RUN.invoke(app, [*off[:-1], "required"]).exit_code == 1


@pytest.mark.parametrize("mode", ["off", "required"])
@pytest.mark.usefixtures("agent")
def test_a_join_label_is_the_hosts_at_either_setting(
    mode: str, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    labels = project.parent / "artifacts" / "join_labels.jsonl"
    switch = ["episode", "set-agent-review", "--project", str(project), "--mode", mode]
    label = ["edit", "join-label", "--project", str(project), "--join", "3"]
    label += ["--verdict", "pass", "--track", "a"]
    monkeypatch.setenv("PODCAST_ACTOR", "host")
    assert RUN.invoke(app, switch).exit_code == 0
    monkeypatch.delenv("PODCAST_ACTOR")

    refused = RUN.invoke(app, label)
    assert refused.exit_code == 1
    assert "actor_not_permitted" in refused.output
    assert not labels.exists()

    monkeypatch.setenv("PODCAST_ACTOR", "host")
    assert RUN.invoke(app, label).exit_code == 0
    assert json.loads(labels.read_text("utf-8"))["source"] == "human"


@pytest.mark.usefixtures("agent")
def test_an_agent_shares_and_opens_a_room(project: Path) -> None:
    for kind in ("review", "record"):
        shared = RUN.invoke(app, ["review", "share", "--project", str(project), "--kind", kind])
        assert "actor_not_permitted" not in shared.output, shared.output
    started = RUN.invoke(app, ["record", "start", "--project", str(project)])
    assert "actor_not_permitted" not in started.output


@pytest.mark.parametrize(
    "argv",
    [
        "speaker attribute --project {p}",
        "speaker gate-track --project {p}",
        "storage clear-other-previews {p}",
        "storage collect {p}",
        "storage release-local {p}",
        "storage set-mode {p} local",
        "storage sync {p} --verify-only",
        "storage restore-local {p} --verify-only",
        "relay bucket-setup --dry-run",
        "feed set --project {p} item.intro Hi",
        "feed unset --project {p} item.intro",
        "review publish-version --project {p} --label v2 --no-activate",
    ],
)
@pytest.mark.usefixtures("agent")
def test_arguments_that_write_nothing_that_waits_are_not_refused(argv: str, project: Path) -> None:
    result = RUN.invoke(app, argv.format(p=project).split())
    assert "actor_not_permitted" not in result.output, result.output


@pytest.mark.parametrize("mode", ["required", "off"])
def test_an_agent_links_no_new_show(
    mode: str, project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    review = ["episode", "set-agent-review", "--project", str(project), "--mode", mode]
    assert RUN.invoke(app, review).exit_code == 0
    monkeypatch.setenv("CLAUDECODE", "1")
    result = RUN.invoke(app, ["feed", "set", "--project", str(project), "show", "New Show"])
    assert result.exit_code == 1 and "actor_not_permitted" in result.output


@pytest.mark.parametrize("mode", ["required", "off"])
def test_an_agent_keeps_the_hosts_copy_proposals(
    mode: str, project: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    review = ["episode", "set-agent-review", "--project", str(project), "--mode", mode]
    assert RUN.invoke(app, review).exit_code == 0
    copy = ["feed", "copy", "propose", "--project", str(project), "--no-callouts"]
    copy += ["--replace-pending", "--from-file", str(tmp_path / "copy.json")]
    for at, text in ((1, "from the host"), (5, "from the agent")):
        rows = {"show_notes": [{"at_sec": at, "text": text, "kind": "bullet"}]}
        (tmp_path / "copy.json").write_text(json.dumps(rows), encoding="utf-8")
        proposed = RUN.invoke(app, copy)
        assert proposed.exit_code == 0, proposed.output
        monkeypatch.setenv("CLAUDECODE", "1")
    listed = RUN.invoke(app, ["feed", "copy", "list", "--project", str(project), "--no-callouts"])
    notes = json.loads(listed.stdout)["show_notes"]
    assert {(n["text"], n["author"]) for n in notes} == {
        ("from the host", "person"),
        ("from the agent", "agent"),
    }


def _refused(argv: list[str]) -> str:
    result = RUN.invoke(app, argv)
    assert result.exit_code == 1 and "actor_not_permitted" in result.output, result.output
    return result.output


@pytest.mark.usefixtures("agent")
def test_an_agent_passes_no_extra_args_to_an_export(project: Path, tmp_path: Path) -> None:
    named = tmp_path / "written-by-ffmpeg.wav"
    formats = json.dumps([{"extension": "wav", "codec": "pcm_s16le", "extra_args": [str(named)]}])
    before = _files(project.parent)
    result = RUN.invoke(
        app, ["pipeline", "export-audio", "--project", str(project), "--formats", formats]
    )
    assert result.exit_code == 1 and "extra_args" in result.output, result.output
    assert not named.exists()
    assert _files(project.parent) == before


@pytest.mark.usefixtures("agent")
def test_an_agent_does_not_overwrite_a_part(project: Path) -> None:
    export = ["pipeline", "export-audio", "--project", str(project)]
    export += ["--start", "0", "--end", "2", "--name", "intro"]
    first = RUN.invoke(app, export)
    assert first.exit_code == 0, first.output
    before = _files(project.parent)
    assert "export_audio_tool" in _refused([*export, "--overwrite"])
    assert _files(project.parent) == before


@pytest.mark.usefixtures("agent")
def test_an_agent_does_not_replace_a_video(show: ProjectWorkspace) -> None:
    export = ["video", "export", "--project", str(show.path)]
    first = RUN.invoke(app, export)
    assert first.exit_code == 0, first.output
    before = _files(show.path.parent)
    assert "export_video_tool" in _refused(export)
    assert _files(show.path.parent) == before


@pytest.mark.usefixtures("agent")
def test_an_agent_is_held_when_it_links_an_existing_show(project: Path) -> None:
    made = ShowStore(default_directory()).create("The Long River")
    result = RUN.invoke(app, ["feed", "set", "--project", str(project), "show", made.id])
    assert result.exit_code == 0, result.output
    assert "Held for host review" in result.output, result.output
    assert load_project(project).feed.show_id is None


@pytest.mark.usefixtures("agent")
def test_an_agent_publishes_no_version_a_link_would_play(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    publish = ["review", "publish-version", "--project", str(project), "--no-activate"]
    monkeypatch.setenv("PODCAST_ACTOR", "host")
    mixed = RUN.invoke(app, ["render-preview", "--project", str(project)])
    assert mixed.exit_code == 0, mixed.output
    made = RUN.invoke(
        app, ["review", "publish-version", "--project", str(project), "--label", "v1"]
    )
    assert made.exit_code == 0, made.output
    monkeypatch.delenv("PODCAST_ACTOR")
    loaded = load_project(project)
    loaded.review.active_version_id = None
    with write_grant(WriteGrantKind.DISPATCHER):
        save_project(loaded)
    before = _files(project.parent)
    _refused([*publish, "--label", "v2"])
    assert _files(project.parent) == before


# 3.13 prints the class as pathlib._local.Path.
PATH_TYPE = re.compile(r"pathlib\.(_local\.)?Path\b")


def _path_params() -> set[tuple[str, str]]:
    return {
        (op, param.name)
        for op, command in LEAVES.items()
        if op in agent_policy.RUNS or op in agent_policy.EXPORTS or op in agent_policy.WAITS
        for param in command.params
        if param.name != "project"
        and (takes_path(param) or PATH_TYPE.search(str(param.type_descriptor.annotation)))
    }


def test_every_path_a_command_takes_is_classified() -> None:
    listed = {(op, name) for op, uses in agent_policy.PATHS.items() for name in uses}
    assert listed == _path_params()


def test_a_parameter_named_for_an_output_is_a_classified_path() -> None:
    named = {
        (op, param.name)
        for op, command in LEAVES.items()
        if op in agent_policy.RUNS or op in agent_policy.EXPORTS
        for param in command.params
        if not getattr(param, "is_flag", False)
        and (
            param.name in {"out", "output", "dest", "dir", "file"}
            or param.name.endswith(("_out", "_dir", "_file", "_path"))
        )
    }
    format_options = {("video.captions", "file")}
    assert named - format_options <= _path_params()


@pytest.fixture
def recordings(project: Path, tmp_path: Path) -> Path:
    folder = shutil.copytree(project.parent / "raw", tmp_path / "drop")
    manifest = "speakers:\n  - name: A\n    sources: [a.wav]\n  - name: B\n    sources: [b.wav]\n"
    (tmp_path / "ingest.yaml").write_text(manifest, encoding="utf-8")
    return folder


def _saved_library(project: Path) -> dict[str, str]:
    save = ["segment", "save", "--project", str(project), "--name", "seg", "--kind", "intro"]
    saved = RUN.invoke(app, [*save, "--range", "0:00-0:02"])
    assert saved.exit_code == 0, saved.output
    segment = saved.output.split()[1]
    kit = RUN.invoke(app, ["kit", "save", "k", "--segment", segment])
    assert kit.exit_code == 0, kit.output
    return {"segment": segment, "kit": kit.output.split()[2]}


def _ingest(tmp_path: Path) -> str:
    return f"--audio-dir {tmp_path / 'drop'} --manifest {tmp_path / 'ingest.yaml'}"


OUTPUTS = {
    "segment.export": "segment export {segment} --out {out}",
    "kit.export": "kit export {kit} --out {out}",
    "ingest.import": "ingest import {drop} --out {out}",
    "ingest.report": "ingest report {ingest} --analysis-duration 2 --analysis-start 0 --out {out}",
    "ingest.suggest": "ingest suggest {ingest} --analysis-duration 2 --sweep-max 0 "
    "--no-waveforms --out {out}",
    "ingest.verify": "ingest verify --project {project} --window 0:5 --no-waveforms --out {out}",
}


def _output_argv(op: str, project: Path, tmp_path: Path, out: Path | str) -> list[str]:
    ids = _saved_library(project) if op in ("segment.export", "kit.export") else {}
    text = OUTPUTS[op].format(
        out=out, project=project, drop=tmp_path / "drop", ingest=_ingest(tmp_path), **ids
    )
    return text.split()


@pytest.mark.parametrize("target", ["the project", "a link to it", "a path through no folder"])
@pytest.mark.parametrize("op", sorted(OUTPUTS))
def test_an_agent_replaces_no_file_with_an_output(
    op: str,
    target: str,
    project: Path,
    recordings: Path,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    out = project
    if target == "a link to it":
        out = tmp_path / "link"
        out.symlink_to(project)
    elif target == "a path through no folder":
        out = project.parent / "missing" / ".." / project.name
    argv = _output_argv(op, project, tmp_path, out)
    before = _files(project.parent)
    monkeypatch.setenv("CLAUDECODE", "1")
    _refused(argv)
    assert _files(project.parent) == before


@pytest.mark.parametrize("op", sorted(OUTPUTS))
def test_an_agent_writes_a_new_output(
    op: str, project: Path, recordings: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    out = tmp_path / "new-output"
    argv = _output_argv(op, project, tmp_path, out)
    monkeypatch.setenv("CLAUDECODE", "1")
    result = RUN.invoke(app, argv)
    assert result.exit_code == 0, result.output
    assert out.is_file()


@pytest.mark.usefixtures("agent")
def test_an_agent_replaces_no_manifest_named_by_default(recordings: Path) -> None:
    manifest = recordings / "ingest.yaml"
    manifest.write_text("kept\n", encoding="utf-8")
    _refused(["ingest", "import", str(recordings)])
    assert manifest.read_text(encoding="utf-8") == "kept\n"
    assert RUN.invoke(app, ["ingest", "import", str(recordings), "--dry-run"]).exit_code == 0


def test_an_assistant_tool_replaces_no_manifest(recordings: Path, tmp_path: Path) -> None:
    taken = tmp_path / "ingest.yaml"
    before = taken.read_bytes()
    with acting_as(HostAgent("claude-code", "mcp")), pytest.raises(CodedPermissionError):
        mcp_tools.ingest_import_folder_tool(str(recordings), out_manifest=str(taken))
    assert taken.read_bytes() == before


def _draw(tool: str, project: Path, recordings: Path, **extra: Any) -> str:
    if tool == "verify":
        return mcp_tools.ingest_verify_alignment_tool(str(project), window_end_sec=5, **extra)
    manifest = recordings.parent / "ingest.yaml"
    return mcp_tools.ingest_suggest_alignment_tool(
        str(recordings), str(manifest), analysis_duration_sec=2, sweep_start_max=0, **extra
    )


@pytest.mark.unscoped_ok
@pytest.mark.parametrize("review", ["off", "required"])
@pytest.mark.parametrize("tool", ["suggest", "verify"])
def test_an_assistant_tool_draws_waveforms_over_no_file(
    tool: str, review: str, project: Path, recordings: Path, tmp_path: Path
) -> None:
    ws = ProjectWorkspace.open(project)
    ws.project.meta.agent_review = review
    ws.save()
    drawn = tmp_path / "drawn"
    _draw(tool, project, recordings, diag_dir=str(drawn))
    pictures = list(drawn.rglob("*.png"))
    for picture in pictures:
        picture.write_bytes(b"kept")
    before = _files(drawn)

    with acting_as(HostAgent("claude-code", "mcp")):
        with pytest.raises(CodedPermissionError):
            _draw(tool, project, recordings, diag_dir=str(drawn))
        assert _files(drawn) == before
        (tmp_path / "empty").mkdir()
        for free in ("new", "empty"):
            _draw(tool, project, recordings, diag_dir=str(tmp_path / free))
            assert list((tmp_path / free).rglob("*.png"))
        _draw(tool, project, recordings)
        _draw(tool, project, recordings)

    _draw(tool, project, recordings, diag_dir=str(drawn))
    assert all(picture.read_bytes() != b"kept" for picture in pictures)


def test_an_assistant_check_that_draws_nothing_may_name_a_used_folder(
    project: Path, recordings: Path, tmp_path: Path
) -> None:
    drawn = tmp_path / "drawn"
    drawn.mkdir()
    (drawn / "A.png").write_bytes(b"kept")
    with acting_as(HostAgent("claude-code", "mcp")):
        _draw("verify", project, recordings, diag_dir=str(drawn), write_waveforms=False)
    assert (drawn / "A.png").read_bytes() == b"kept"


@pytest.mark.parametrize("left", ["history/index.json", "artifacts/session/document.db"])
@pytest.mark.unscoped_ok
def test_an_assistant_tool_starts_no_episode_over_the_files_of_another(
    left: str, tmp_path: Path
) -> None:
    kept = tmp_path / "show" / left
    kept.parent.mkdir(parents=True)
    kept.write_bytes(b"kept")
    with acting_as(HostAgent("claude-code", "mcp")), pytest.raises(CodedPermissionError):
        episode_tools.episode_create(str(tmp_path / "show"))
    assert kept.read_bytes() == b"kept"
    assert not (tmp_path / "show" / "episode.sharecut").exists()


@pytest.mark.parametrize(
    "argv",
    [
        "ingest suggest {ingest} --analysis-duration 2 --sweep-max 0 --diag-dir {taken}",
        "ingest verify --project {project} --window 0:5 --diag-dir {taken}",
    ],
)
def test_an_agent_draws_waveforms_into_no_folder_with_files(
    argv: str, project: Path, recordings: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    taken = tmp_path / "drawn"
    taken.mkdir()
    (taken / "A.png").write_bytes(b"kept")
    monkeypatch.setenv("CLAUDECODE", "1")
    _refused(argv.format(ingest=_ingest(tmp_path), project=project, taken=taken).split())
    assert _files(taken) == {"A.png": hashlib.sha256(b"kept").hexdigest()}


@pytest.mark.parametrize("left", ["history/index.json", "artifacts/session/document.db"])
@pytest.mark.unscoped_ok
@pytest.mark.usefixtures("agent")
def test_an_agent_starts_no_episode_over_the_files_of_another(left: str, tmp_path: Path) -> None:
    kept = tmp_path / "show" / left
    kept.parent.mkdir(parents=True)
    kept.write_bytes(b"kept")
    _refused(["episode", "init", "--dir", str(tmp_path / "show")])
    assert kept.read_bytes() == b"kept"
    made = RUN.invoke(app, ["episode", "init", "--dir", str(tmp_path / "new")])
    assert made.exit_code == 0, made.output


def test_off_still_keeps_an_output_from_an_agent(
    project: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    off = ["episode", "set-agent-review", "--project", str(project), "--mode", "off"]
    assert RUN.invoke(app, off).exit_code == 0
    out = project.parent / "report.json"
    out.write_text("old", encoding="utf-8")
    monkeypatch.setenv("CLAUDECODE", "1")
    verify = ["ingest", "verify", "--project", str(project), "--window", "0:5"]
    result = RUN.invoke(app, [*verify, "--no-waveforms", "--out", str(out)])
    assert result.exit_code != 0
    assert out.read_text(encoding="utf-8") == "old"


@pytest.mark.usefixtures("agent")
def test_an_agent_replaces_no_caption_file(tmp_path: Path) -> None:
    project = captioned_episode(tmp_path)
    captions = ["video", "captions", "--project", str(project), "--file", "srt"]
    first = RUN.invoke(app, captions)
    assert first.exit_code == 0, first.output
    before = _files(project.parent)
    _refused(captions)
    assert _files(project.parent) == before


@pytest.mark.usefixtures("agent")
def test_a_title_only_update_names_the_flag_and_offers_no_terms(project: Path) -> None:
    where = ["transcript", "context", "set", "--project", str(project)]
    title = _refused([*where, "--show-title", "New"])
    assert "--show-title" in title
    assert "show_title" not in title and "Leave that out" not in title
    both = _refused([*where, "--show-title", "New", "--term", "Zed"])
    assert "--show-title" in both and "Leave that out" in both


@pytest.mark.parametrize(
    ("text", "flags"),
    [
        (None, ["--show-title", "New"]),
        (None, ["--show-title", "New", "--term", "Zed"]),
        ("filler_tokens: [umm]\nterms: [Zed]\n", []),
    ],
)
@pytest.mark.usefixtures("agent")
def test_a_context_update_beyond_the_vocabulary_is_refused_whole(
    text: str | None, flags: list[str], project: Path, tmp_path: Path
) -> None:
    given = list(flags)
    if text is not None:
        (tmp_path / "context.yaml").write_text(text, encoding="utf-8")
        given += ["--file", str(tmp_path / "context.yaml")]
    before = _files(project.parent)
    _refused(["transcript", "context", "set", "--project", str(project), *given])
    assert _files(project.parent) == before


@pytest.mark.unscoped_ok
@pytest.mark.parametrize("review", ["required", "off"])
@pytest.mark.parametrize("count", [0, 65])
def test_a_speaker_count_out_of_range_is_refused_at_either_review_setting(
    project: Path, monkeypatch: pytest.MonkeyPatch, count: int, review: str
) -> None:
    ws = ProjectWorkspace.open(project)
    ws.project.meta.agent_review = review
    ws.save()
    monkeypatch.setenv("CLAUDECODE", "1")
    before = _files(project.parent)
    argv = ["speaker", "set-speaker-count", "--speakers", str(count)]
    ran = RUN.invoke(app, [*argv, "--project", str(project)])
    assert ran.exit_code == 2 and "must be 1 to 64" in ran.output
    assert _files(project.parent) == before


@pytest.mark.usefixtures("agent")
def test_a_lane_move_out_of_range_is_refused_in_plain_words(project: Path) -> None:
    args = "speaker move-lane-span --from-lane a --to-lane b --start -1 --end 2"
    ran = RUN.invoke(app, [*args.split(), "--project", str(project)])
    assert ran.exit_code == 2 and "must be 0 or more" in ran.output
    assert not [e for e in load_project(project).edit_decisions if e.command_proposal]


@pytest.mark.usefixtures("agent")
def test_the_shown_context_with_one_more_term_waits(project: Path, tmp_path: Path) -> None:
    where = ["--project", str(project)]
    shown = json.loads(RUN.invoke(app, ["transcript", "context", "show", *where]).stdout)
    context = tmp_path / "context.yaml"
    update = ["transcript", "context", "set", *where, "--file", str(context)]
    context.write_text(json.dumps(shown), encoding="utf-8")
    before = _files(project.parent)
    same = RUN.invoke(app, update)
    assert same.exit_code == 0 and json.loads(same.stdout)["terms"] == [], same.output
    assert _files(project.parent) == before
    context.write_text(json.dumps({**shown, "terms": ["Zed"]}), encoding="utf-8")
    assert RUN.invoke(app, update).stdout.startswith("Held for host review: ")


@pytest.mark.usefixtures("agent")
def test_a_check_of_an_older_transcript_is_refused_and_queues_nothing(project: Path) -> None:
    before = _files(project.parent)
    argv = ["transcript", "refine-done", "--project", str(project)]
    ran = RUN.invoke(app, [*argv, "--expected-fingerprint", "older"])
    assert ran.exit_code == 1 and "transcript_changed" in ran.stderr
    assert _files(project.parent) == before
