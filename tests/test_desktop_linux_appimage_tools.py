import os
import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts/desktop/prepare_linux_appimage_tools.py"
PLUGIN = Path("linuxdeploy-plugin-appimage-x86_64/linuxdeploy-plugin-appimage.AppImage")


def _stage(
    source: Path, destination: Path, *, emulated: bool = True
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["python3", str(SCRIPT), "stage", str(source), str(destination), "1" if emulated else "0"],
        capture_output=True,
        text=True,
        check=False,
    )


def test_stages_executable_tools_without_changing_the_cached_appimage(tmp_path: Path) -> None:
    source = tmp_path / "cache"
    source_plugin = source / PLUGIN
    source_plugin.parent.mkdir(parents=True)
    image = b"\x7fELF\x02\x01\x01\x00AI\x02\0\0\0\0\0\x03\x00\x3e\x00payload"
    source_plugin.write_bytes(image)
    (source / "AppRun-x86_64").write_bytes(b"app run")
    destination = tmp_path / "staged"

    result = _stage(source, destination)

    assert result.returncode == 0, result.stderr
    assert source_plugin.read_bytes() == image
    assert (destination / PLUGIN).read_bytes() == image[:8] + b"\0\0\0" + image[11:]
    assert os.access(destination / PLUGIN, os.X_OK)
    assert (destination / "AppRun-x86_64").stat().st_mode & 0o555 == 0o555


def test_refuses_to_change_an_unexpected_plugin_header(tmp_path: Path) -> None:
    source = tmp_path / "cache"
    source_plugin = source / PLUGIN
    source_plugin.parent.mkdir(parents=True)
    image = b"\x7fELF\x02\x01\x01\x00AI\x02\0\0\0\0\0\x03\x00\xb7\x00payload"
    source_plugin.write_bytes(image)
    (source / "AppRun-x86_64").write_bytes(b"app run")
    destination = tmp_path / "staged"

    result = _stage(source, destination)

    assert result.returncode != 0
    assert "unexpected ELF header" in result.stderr
    assert source_plugin.read_bytes() == image
    assert (destination / PLUGIN).read_bytes() == image


def test_native_docker_keeps_the_appimage_header(tmp_path: Path) -> None:
    source = tmp_path / "cache"
    source_plugin = source / PLUGIN
    source_plugin.parent.mkdir(parents=True)
    image = b"\x7fELF\x02\x01\x01\x00AI\x02\0\0\0\0\0\x03\x00\x3e\x00payload"
    source_plugin.write_bytes(image)
    (source / "AppRun-x86_64").write_bytes(b"app run")
    destination = tmp_path / "staged"

    result = _stage(source, destination, emulated=False)

    assert result.returncode == 0, result.stderr
    assert (destination / PLUGIN).read_bytes() == image
    assert (destination / "AppRun-x86_64").stat().st_mode & 0o555 == 0o555


def test_normalizes_a_smoke_copy_without_changing_the_installer(tmp_path: Path) -> None:
    image = b"\x7fELF\x02\x01\x01\x00AI\x02\0\0\0\0\0\x03\x00\x3e\x00payload"
    original = tmp_path / "installer.AppImage"
    copied = tmp_path / "smoke.AppImage"
    original.write_bytes(image)
    copied.write_bytes(original.read_bytes())

    result = subprocess.run(
        ["python3", str(SCRIPT), "normalize", str(copied)],
        capture_output=True,
        text=True,
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert original.read_bytes() == image
    assert copied.read_bytes() == image[:8] + b"\0\0\0" + image[11:]


def test_native_docker_leaves_an_uncached_plugin_to_tauri(tmp_path: Path) -> None:
    source = tmp_path / "cache"
    source.mkdir()
    (source / "AppRun-x86_64").write_bytes(b"app run")
    destination = tmp_path / "staged"

    result = _stage(source, destination, emulated=False)

    assert result.returncode == 0, result.stderr
    assert not (destination / PLUGIN).exists()
    assert (destination / "AppRun-x86_64").stat().st_mode & 0o555 == 0o555


def test_emulated_plugin_download_retries_transient_network_errors(
    tmp_path: Path, monkeypatch
) -> None:
    import io
    import urllib.error
    import urllib.request

    from scripts.desktop.prepare_linux_appimage_tools import stage

    source = tmp_path / "cache"
    source.mkdir()
    (source / "AppRun-x86_64").write_bytes(b"app run")
    image = b"\x7fELF\x02\x01\x01\x00AI\x02\0\0\0\0\0\x03\x00\x3e\x00payload"
    attempts = []

    def fetch(url, *, timeout):
        attempts.append((url, timeout))
        if len(attempts) < 3:
            raise urllib.error.URLError("temporary failure")
        return io.BytesIO(image)

    monkeypatch.setattr(urllib.request, "urlopen", fetch)
    destination = tmp_path / "staged"
    stage(source, destination, emulated=True)

    assert len(attempts) == 3
    assert (destination / PLUGIN).read_bytes() == image[:8] + b"\0\0\0" + image[11:]


def test_emulated_plugin_download_reports_persistent_network_failure(
    tmp_path: Path, monkeypatch
) -> None:
    import urllib.error
    import urllib.request

    import pytest
    from scripts.desktop.prepare_linux_appimage_tools import stage

    source = tmp_path / "cache"
    source.mkdir()
    (source / "AppRun-x86_64").write_bytes(b"app run")
    attempts = []

    def fail(url, *, timeout):
        attempts.append((url, timeout))
        raise urllib.error.URLError("server unavailable")

    monkeypatch.setattr(urllib.request, "urlopen", fail)
    destination = tmp_path / "staged"
    with pytest.raises(urllib.error.URLError, match="server unavailable"):
        stage(source, destination, emulated=True)

    assert len(attempts) == 3
    assert not (destination / PLUGIN).exists()
