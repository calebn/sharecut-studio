"""The face model that Auto-frame needs: where it is offered, its check and its download (#6037)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.setup_cmd import setup_app
from podcast_mcp.engines.models import registry, video_faces
from podcast_mcp.engines.onnx_session import OnnxOverrideUnsupportedError
from podcast_mcp.services.pipeline import bootstrap as boot
from podcast_mcp.util.asset_sources import AssetSourceError, asset_entry

FACES = "video-faces"


@pytest.fixture(autouse=True)
def _isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("PODCAST_MCP_CACHE", str(tmp_path / "cache"))
    monkeypatch.delenv("PODCAST_MCP_YUNET_MODEL", raising=False)
    monkeypatch.setattr(boot, "resolve_ffmpeg_pair", lambda **_kwargs: None)


def _pin(monkeypatch: pytest.MonkeyPatch, data: bytes) -> list[list[str]]:
    """Pin ``data`` and let the download write it; returns the URLs that were asked for."""
    entry = {
        **asset_entry(FACES),
        "sha256": hashlib.sha256(data).hexdigest(),
        "size_bytes": len(data),
    }
    monkeypatch.setattr(video_faces, "asset_entry", lambda name: entry)
    asked: list[list[str]] = []

    def download(urls: list[str], dest: Path, **_kwargs: object) -> str:
        asked.append(urls)
        dest.write_bytes(data)
        return "upstream"

    monkeypatch.setattr(video_faces, "download_first_ok", download)
    return asked


@pytest.mark.parametrize("video", [False, True])
def test_only_a_host_with_video_is_offered_the_face_model(
    video: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PODCAST_VIDEO", "1" if video else "0")
    listed = [row["id"] for row in boot.component_status()["models"]]
    assert listed == [spec.id for spec in registry.MODELS] + ([FACES] if video else [])
    setup = CliRunner().invoke(setup_app, ["setup"])
    assert (f"{FACES}: missing" in setup.output) is video


def test_the_pin_is_one_commit_of_the_upstream_file() -> None:
    entry = asset_entry(FACES)
    assert "/resolve/3cc26e7f1014a5ee5d74a42acee58bafc9d0a310/" in entry["url"]
    assert registry.model_spec(FACES).size_bytes(None) == entry["size_bytes"] == 232_589


def test_it_downloads_once_and_again_when_the_file_is_not_the_pinned_one(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    asked = _pin(monkeypatch, b"yunet")
    assert registry.model_record(FACES)["state"] == "missing"
    result = boot.run_bootstrap([FACES])
    assert result["results"][FACES]["ok"] is True
    assert asked == [[asset_entry(FACES)["url"]]]
    path = video_faces.yunet_path()
    assert path.read_bytes() == b"yunet"
    assert registry.model_record(FACES, check_load=False)["state"] == "installed"

    video_faces.bootstrap_yunet()
    assert len(asked) == 1
    path.write_bytes(b"torn!!")
    record = registry.model_record(FACES, memoize=False)
    assert record["state"] == "update_needed"
    assert record["bootstrap"] == "podcast bootstrap --component video-faces --upgrade"
    video_faces.bootstrap_yunet()
    assert len(asked) == 2 and path.read_bytes() == b"yunet"
    assert registry.remove_model(FACES) == 5
    assert not path.exists()


def test_a_file_the_person_supplied_is_used_as_it_is(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = tmp_path / "mine.onnx"
    monkeypatch.setenv("PODCAST_MCP_YUNET_MODEL", str(mine))
    record = registry.model_record(FACES)
    assert record["state"] == "missing" and "PODCAST_MCP_YUNET_MODEL is missing" in record["hint"]
    mine.write_bytes(b"anything")
    registry.require_model(FACES)
    with pytest.raises(AssetSourceError, match="unset it"):
        video_faces.bootstrap_yunet(force=True)
    with pytest.raises(registry.ModelNotRemovable):
        registry.remove_model(FACES)

    monkeypatch.setattr(video_faces, "onnx_override_restriction", lambda name: f"unset {name}")
    assert registry.model_record(FACES)["state"] == "unsupported"
    with pytest.raises(OnnxOverrideUnsupportedError, match="PODCAST_MCP_YUNET_MODEL"):
        registry.require_model(FACES)


def test_a_model_that_does_not_load_names_the_override(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = tmp_path / "mine.onnx"
    mine.write_bytes(b"not onnx")
    monkeypatch.setenv("PODCAST_MCP_YUNET_MODEL", str(mine))
    monkeypatch.setattr(registry.load_probe, "failure", lambda path: "bad file.")
    record = registry.model_record(FACES)
    assert record["state"] == "unsupported"
    assert "unset PODCAST_MCP_YUNET_MODEL" in record["hint"]
    probe = registry.model_spec(FACES).probe
    assert probe is not None
    with pytest.raises(Exception, match=r"(?i)onnx|protobuf|invalid"):
        probe(None)
