from __future__ import annotations

from pathlib import Path

from mcp.server import MCPServer

from podcast_mcp.mcp.serialize import to_json
from podcast_mcp.models.actor import must_ask
from podcast_mcp.models.irreversible import Effect
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import PlayRequest, PlayService
from podcast_mcp.services.media import (
    IngestManifest,
    IngestService,
    import_folder_report_to_dict,
    restore_freed,
    suggest_alignment_for_manifest,
    suggest_result_to_dict,
    verify_result_to_dict,
)
from podcast_mcp.util.atomic_file import folder_in_use
from podcast_mcp.util.coded_error import CodedPermissionError


def _refuse_used_diag_dir(diag_dir: str | None) -> None:
    """The waveform file names are fixed, so an assistant draws only into a new or empty folder."""
    if diag_dir and must_ask(Effect.REPLACE_FILE) and folder_in_use(Path(diag_dir)):
        raise CodedPermissionError(
            f"{diag_dir} is not a new or empty folder, and an assistant draws no waveforms there: "
            "a picture could replace a file, and Undo does not bring the old one back. "
            "Nothing was changed. Name a new or empty folder, or leave diag_dir out.",
            code="actor_not_permitted",
        )


def ingest_import_folder_tool(
    audio_dir: str,
    out_manifest: str | None = None,
    speakers_override: dict[str, str] | None = None,
    dry_run: bool = False,
) -> str:
    """Scan a recorder export folder and write ingest.yaml (no copy). Videos give their sound: all of
    them where the folder has no audio file, else only those that speakers_override names.

    Refused when the manifest is already there, so call with ``dry_run`` first and check the
    speaker labels.
    """
    result = IngestService.import_recorder_folder(
        Path(audio_dir),
        out_manifest=Path(out_manifest) if out_manifest else None,
        speakers_override=speakers_override,
        dry_run=dry_run,
    )
    return to_json(import_folder_report_to_dict(result))


def ingest_suggest_alignment_tool(
    audio_dir: str,
    manifest_path: str,
    analysis_start_sec: float = 0.0,
    analysis_duration_sec: float = 90.0,
    sweep_start_min: float = 0.0,
    sweep_start_max: float = 240.0,
    sweep_step: float = 5.0,
    waveform_top_n: int = 3,
    diag_dir: str | None = None,
) -> str:
    """Propose session_start offsets for multitrack ingest before consolidate.

    It draws waveform PNGs. Leave ``diag_dir`` out to use the episode's ``artifacts/alignment``;
    a named folder has to be new or empty.
    """
    _refuse_used_diag_dir(diag_dir)
    manifest = IngestManifest.load(Path(manifest_path))
    result = suggest_alignment_for_manifest(
        manifest,
        Path(audio_dir),
        analysis_start_sec=analysis_start_sec,
        analysis_duration_sec=analysis_duration_sec,
        sweep_start_min=sweep_start_min,
        sweep_start_max=sweep_start_max,
        sweep_step=sweep_step,
        waveform_top_n=waveform_top_n,
        diag_dir=Path(diag_dir) if diag_dir else None,
    )
    return to_json(suggest_result_to_dict(result))


def ingest_verify_alignment_tool(
    project_path: str,
    window_start_sec: float = 0.0,
    window_end_sec: float = 90.0,
    write_waveforms: bool = True,
    diag_dir: str | None = None,
) -> str:
    """Audit consolidated dialogue tracks with VAD overlap on a timeline window.

    Leave ``diag_dir`` out to draw the waveforms in ``artifacts/alignment``; a named folder has
    to be new or empty.
    """
    if write_waveforms:
        _refuse_used_diag_dir(diag_dir)
    ws = ProjectWorkspace.open(project_path)
    result = IngestService(ws).verify_alignment(
        window_start_sec=window_start_sec,
        window_end_sec=window_end_sec,
        write_waveforms=write_waveforms,
        diag_dir=Path(diag_dir) if diag_dir else None,
    )
    return to_json(verify_result_to_dict(result))


def play_compare_tool(
    project_path: str,
    start_sec: float = 0.0,
    end_sec: float = 90.0,
    dry_run: bool = True,
    rerender: bool = False,
) -> str:
    """Play each dialogue track then premix for the same timeline range."""
    ws = ProjectWorkspace.open(project_path)
    restore_freed(ws)
    result = PlayService(ws).play(
        PlayRequest(
            source="premix",
            start_sec=start_sec,
            end_sec=end_sec,
            compare=True,
            rerender=rerender,
        ),
        dry_run=dry_run,
    )
    payload = {
        "source": result.source_label,
        "start_sec": result.start_sec,
        "end_sec": result.end_sec,
        "tier": result.tier,
        "compare_segments": result.compare_segments or [],
    }
    return to_json(payload)


def register(mcp: MCPServer) -> None:
    """Register ingest tools on the MCP server."""
    mcp.tool()(ingest_import_folder_tool)
    mcp.tool()(ingest_suggest_alignment_tool)
    mcp.tool()(ingest_verify_alignment_tool)
    mcp.tool()(play_compare_tool)
