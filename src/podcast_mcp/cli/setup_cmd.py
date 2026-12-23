from __future__ import annotations

import logging
import sys
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager, nullcontext
from pathlib import Path

import typer

from podcast_mcp.cli.busy import _debug_enabled
from podcast_mcp.config.defaults import cache_dir, repo_root
from podcast_mcp.engines import FFmpegEngine
from podcast_mcp.services.pipeline import (
    DEFAULT_WHISPER_MODEL,
    MODELS,
    VIDEO_MODELS,
    WHISPER_MODEL_IDS,
    InstallFailure,
    ModelSpec,
    install_model,
    model_status,
    persist_whisper_model,
    resolve_whisper_model,
    unexpected_text,
    validate_whisper_model,
    video_models,
)
from podcast_mcp.util.binaries import FFmpegPairResolutionError

logger = logging.getLogger(__name__)

setup_app = typer.Typer(help="Install and verify Podcast MCP.")

_COMPONENT_IDS = tuple(spec.id for spec in (*MODELS, *VIDEO_MODELS))


@setup_app.command("setup")
def setup(
    global_skills: bool = typer.Option(
        False, "--global-skills", help="Symlink skills to ~/.agents/skills/"
    ),
    whisper_model: str | None = typer.Option(
        None,
        "--whisper-model",
        help=(
            "Persist the machine Whisper model "
            f"(default {DEFAULT_WHISPER_MODEL}; options: {', '.join(WHISPER_MODEL_IDS)})."
        ),
    ),
) -> None:
    """Check dependencies, prepare cache, optionally link global skills."""
    cache_dir()
    if whisper_model is not None:
        try:
            chosen = persist_whisper_model(whisper_model)
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(2) from exc
        except OSError as exc:
            typer.echo(f"Couldn't save the Whisper model preference: {exc}", err=True)
            raise typer.Exit(1) from exc
        typer.echo(f"Whisper model preference: {chosen}")
    try:
        ok, msg = FFmpegEngine().check_available()
    except FFmpegPairResolutionError as exc:
        ok, msg = False, str(exc)
    if ok:
        typer.echo(f"FFmpeg: {msg}")
    else:
        typer.echo(f"FFmpeg missing: {msg}", err=True)
        typer.echo(
            "Fix: install a matching FFmpeg 9.0.2 or later 9.x pair; see docs/setup.md",
            err=True,
        )

    typer.echo("Models:")
    whisper = resolve_whisper_model()
    for spec in (*MODELS, *video_models()):
        status = model_status(spec.id, whisper if spec.id == "whisper" else None)
        if status["state"] == "installed":
            typer.echo(f"  {spec.id}: ready ({spec.purpose})")
        elif status["state"] == "unsupported":
            typer.echo(f"  {spec.id}: unsupported ({spec.purpose}, {status['size']})")
            typer.echo(f"    {status['hint']}")
        else:
            word = "update needed" if status["state"] == "update_needed" else "missing"
            typer.echo(
                f"  {spec.id}: {word} ({spec.purpose}, {status['size']}). "
                f"Fix: {status['bootstrap']}"
            )
            if hint := status.get("hint"):
                typer.echo(f"    {hint}")

    typer.echo(f"Cache: {cache_dir()}")
    typer.echo(f"Python: {sys.version.split()[0]}")
    mcp_config = repo_root() / ".agents" / "mcp.json"
    if mcp_config.is_file():
        typer.echo(f"MCP config: {mcp_config}")
    else:
        typer.echo('MCP server entry: {"command": "podcast-mcp", "args": []}')

    if global_skills:
        if not _skills_root().is_dir():
            typer.echo(
                "No skills to link: skills ship with the repository checkout, not the installed package.",
                err=True,
            )
            raise typer.Exit(1)
        _link_global_skills()
        typer.echo("Linked skills to ~/.agents/skills/")


@setup_app.command("doctor")
def doctor(
    project: Path | None = typer.Option(
        None,
        "--project",
        help="Optional episode project path for per-track timebase drift QC.",
    ),
    deep: bool = typer.Option(
        False,
        "--deep",
        help="Also hash every saved segment's audio (slow on a large segment library).",
    ),
    bundle: bool = typer.Option(
        False,
        "--bundle",
        help="Write a sanitized diagnostics zip for a support request (nothing is uploaded).",
    ),
    out: Path | None = typer.Option(
        None,
        "--out",
        help="Directory for --bundle (default: ~/Downloads).",
    ),
    open_issue: bool = typer.Option(
        False,
        "--open",
        help="Open the configured support URL in a browser (CLI only; never uploads the zip).",
    ),
) -> None:
    """Health check for FFmpeg, cache, and package import."""
    from podcast_mcp.services.support import (
        DiagnosticsService,
        default_bundle_dir,
        echo_doctor_report,
        run_doctor_checks,
    )

    if bundle:
        from podcast_mcp.project.io import adopt_retired_entry_file, open_project

        ep = None
        if project is not None:
            _, ep = open_project(adopt_retired_entry_file(project))
        report = DiagnosticsService().build_bundle(
            ep,
            out_dir=out.expanduser() if out is not None else default_bundle_dir(),
        )
        typer.echo(str(report.path))
        typer.echo(report.support_url)
        if open_issue:
            import webbrowser

            webbrowser.open(report.support_url)
        return

    result = run_doctor_checks(project, deep=deep)
    echo_doctor_report(result, typer.echo, lambda m: typer.echo(m, err=True))
    if not result.passed:
        raise typer.Exit(1)
    typer.echo("All checks passed.")


@contextmanager
def _cause_stays_in_the_log() -> Iterator[None]:
    """Keep a logged failure cause off the terminal.

    The CLI configures no logging, so Python's last-resort handler would print each logged
    cause with its traceback under the plain ``[fail]`` line. ``PODCAST_DEBUG=1`` keeps that.
    """
    if _debug_enabled():
        yield
        return
    package = logging.getLogger("podcast_mcp")
    quiet = logging.NullHandler()
    package.addHandler(quiet)
    try:
        yield
    finally:
        package.removeHandler(quiet)


def install_and_report(
    spec: ModelSpec,
    *,
    whisper_model: str,
    upgrade: bool = False,
    persist_preference: bool = True,
    lines: Callable[[], AbstractContextManager[None]] = nullcontext,
) -> bool:
    """Install one model and print its ``[get]`` / ``[ok]`` / ``[fail]`` lines; False on failure.

    ``lines`` wraps each printed line, so a caller with a live bar can stop it first.
    """
    variant = whisper_model if spec.id == "whisper" else None
    if not sys.stderr.isatty():
        state = model_status(spec.id, variant)["state"]
        if state != "unsupported" and (upgrade or state != "installed"):
            typer.echo(f"[get] {spec.id} ({spec.size})")
    with _cause_stays_in_the_log():
        try:
            result = install_model(
                spec,
                whisper_model=whisper_model,
                force=upgrade,
                persist_preference=persist_preference,
            )
        except InstallFailure as failure:
            with lines():
                typer.echo(f"[fail] {spec.id}: {failure.plain}", err=True)
            return False
        except Exception:
            logger.exception("bootstrap of %s failed", spec.id)
            with lines():
                typer.echo(f"[fail] {spec.id}: {unexpected_text(spec.label)}", err=True)
            return False
    verb = "[skip]" if result.get("skipped") else "[ok]"
    detail = str(result.get("path") or result.get("reason", ""))
    if model := result.get("model"):
        detail = f"{detail} ({model})"
    with lines():
        if result.get("notice"):
            typer.echo(f"[note] {result['notice']}", err=True)
        if result.get("loads") is False:
            typer.echo(
                f"[warn] {spec.id} downloaded but cannot be loaded here: {result['load_error']}",
                err=True,
            )
        else:
            typer.echo(f"{verb} {spec.id}: {detail}")
        if result.get("persist_error"):
            typer.echo(
                f"[warn] could not persist Whisper preference: {result['persist_error']}",
                err=True,
            )
    return True


@setup_app.command("bootstrap")
def bootstrap(
    component: str | None = typer.Option(
        None,
        "--component",
        help=(f"Which model to install: {', '.join(_COMPONENT_IDS)}. Default: every model."),
    ),
    whisper_model: str = typer.Option(
        DEFAULT_WHISPER_MODEL,
        "--whisper-model",
        help=(
            "Whisper model size to pre-cache and persist "
            f"(default {DEFAULT_WHISPER_MODEL}; options: {', '.join(WHISPER_MODEL_IDS)})."
        ),
    ),
    upgrade: bool = typer.Option(False, "--upgrade", help="Re-download even if already cached."),
) -> None:
    """Download model assets on demand.

    Nothing downloads on its own: models are fetched only when you run this, or press Get in
    Studio (Get ready on Home, or a model's Get row). `podcast doctor` shows the cache path.
    A bare run installs every model (Whisper, RNNoise, the word aligner and the speaker
    model, and the face model where video is on); name one (`--component whisper`) to top up
    just that piece. Safe to re-run; already-cached assets are skipped unless `--upgrade`.
    """
    if component is not None and component not in _COMPONENT_IDS:
        typer.echo(
            f"Unknown component {component!r}; choose from: {', '.join(_COMPONENT_IDS)}",
            err=True,
        )
        raise typer.Exit(2)

    wanted = (*MODELS, *video_models())
    if component is not None:
        wanted = tuple(spec for spec in (*MODELS, *VIDEO_MODELS) if spec.id == component)
    if any(spec.id == "whisper" for spec in wanted):
        try:
            whisper_model = validate_whisper_model(whisper_model)
        except ValueError as exc:
            typer.echo(str(exc), err=True)
            raise typer.Exit(2) from exc
    ok = True
    for spec in wanted:
        ok = install_and_report(spec, whisper_model=whisper_model, upgrade=upgrade) and ok

    if not ok:
        raise typer.Exit(1)
    typer.echo("Bootstrap complete.")


def _skills_root() -> Path:
    return repo_root() / ".agents" / "skills"


def _link_global_skills() -> None:
    src_root = _skills_root()
    dest_root = Path.home() / ".agents" / "skills"
    dest_root.mkdir(parents=True, exist_ok=True)
    for skill_dir in src_root.iterdir():
        if not skill_dir.is_dir():
            continue
        dest = dest_root / skill_dir.name
        if dest.exists() or dest.is_symlink():
            dest.unlink()
        dest.symlink_to(skill_dir.resolve())
