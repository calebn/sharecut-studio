from __future__ import annotations

import typer

from podcast_mcp.cli import (
    align_cmd,
    bleed,
    clips,
    comment,
    config_cmd,
    deliver,
    doc,
    edit,
    episode,
    feed,
    fixture,
    gui,
    history,
    ingest,
    kit,
    pipeline,
    play,
    record,
    relay,
    review,
    segment,
    session_cmd,
    speaker,
    storage,
    track,
    transcript_cmd,
    tunnel,
    video,
)
from podcast_mcp.cli import (
    context as cli_context,
)
from podcast_mcp.cli.actor_boundary import cli_actor_scope
from podcast_mcp.cli.busy import BusyErrorGroup
from podcast_mcp.cli.handoff import running_for_caller
from podcast_mcp.cli.progress import install_cli_progress
from podcast_mcp.cli.setup_cmd import bootstrap, doctor, setup
from podcast_mcp.extensions.loader import apply_cli_extensions

app = typer.Typer(
    name="podcast",
    help="Podcast MCP - multitrack podcast production from the CLI.",
    no_args_is_help=True,
    cls=BusyErrorGroup,
)


@app.callback()
def main_callback(
    ctx: typer.Context,
    progress: bool = typer.Option(
        True,
        "--progress/--no-progress",
        help="Show progress indicators on stderr (default: on when stderr is a TTY).",
    ),
    json_progress: bool = typer.Option(
        False,
        "--json-progress",
        help="Emit structured progress events as JSON lines on stderr.",
    ),
    no_input: bool = typer.Option(
        False,
        "--no-input",
        help="Never prompt: a missing model prints its install command instead of offering the download.",
    ),
) -> None:
    # The reporter may hold the caller's stderr (--json-progress), so it ends with the command.
    ctx.with_resource(cli_actor_scope(handed_off=running_for_caller()))
    ctx.with_resource(
        cli_context.cli_session(progress=progress, json_progress=json_progress, no_input=no_input)
    )


app.command("setup")(setup)
app.command("doctor")(doctor)
app.command("bootstrap")(bootstrap)

app.add_typer(episode.episode_app, name="episode")
app.add_typer(pipeline.pipeline_app, name="pipeline")
app.add_typer(history.history_app, name="history")
app.add_typer(edit.edit_app, name="edit")
app.add_typer(transcript_cmd.transcript_app, name="transcript")
app.add_typer(speaker.speaker_app, name="speaker")
app.add_typer(clips.clips_app, name="clips")
app.add_typer(comment.comment_app, name="comment")
app.add_typer(doc.doc_app, name="doc")
app.add_typer(deliver.deliver_app, name="deliver")
app.add_typer(feed.feed_app, name="feed")
app.add_typer(review.review_app, name="review")
app.add_typer(segment.segment_app, name="segment")
app.add_typer(track.track_app, name="track")
app.add_typer(kit.kit_app, name="kit")
app.add_typer(storage.storage_app, name="storage")
app.add_typer(ingest.ingest_app, name="ingest")
app.add_typer(align_cmd.align_app, name="align")
app.add_typer(bleed.bleed_app, name="bleed")
app.add_typer(play.play_app, name="play")
app.add_typer(session_cmd.session_app, name="session")
app.add_typer(record.record_app, name="record")
app.add_typer(fixture.fixture_app, name="fixture")
app.add_typer(config_cmd.config_app, name="config")
app.add_typer(relay.relay_app, name="relay")
app.add_typer(video.video_app, name="video")

app.command("transcribe")(episode.transcribe_cmd)
app.command("propose-edits")(edit.propose_edits_cmd)
app.command("apply-edits")(edit.apply_edits_cmd)
app.command("edit-context")(edit.edit_context_cmd)
app.command("export-transcript")(episode.export_transcript_cmd)
app.command("render-preview")(pipeline.render_preview_cmd)
app.command("undo")(history.undo_cmd)
app.command("redo")(history.redo_cmd)
app.command("history-status")(history.history_status_cmd)
app.command("info")(episode.info_cmd)
app.add_typer(gui.gui_app, name="gui")
app.command("tunnel")(tunnel.tunnel_cmd)

apply_cli_extensions(app)
# After all commands (including extension registrars) so every callback is wrapped.
install_cli_progress(app)

if __name__ == "__main__":
    app()
