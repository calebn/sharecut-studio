from unittest.mock import MagicMock, patch

from podcast_mcp.export.audio import (
    ExportFormatSpec,
    resolve_export_formats,
    specs_from_extensions,
)
from podcast_mcp.export.presets import preset_catalogue


def test_catalogue_uses_exact_existing_recipes_and_reports_independent_availability():
    engine = MagicMock()
    engine.supports_encode.side_effect = lambda codec, _muxer: codec != "aac"
    catalogue = preset_catalogue(engine)
    deliver = {row["key"]: row for row in catalogue["deliver"]}
    bounce = {row["key"]: row for row in catalogue["bounce"]}
    assert set(deliver) == {"mp3", "wav", "flac", "m4a"}
    assert set(bounce) == {"wav", "mp3", "m4a"}
    assert engine.supports_encode.call_count == 4
    assert ExportFormatSpec.from_dict(deliver["mp3"]["spec"]) == resolve_export_formats({})[0]
    assert [
        ExportFormatSpec.from_dict(row["spec"]) for row in catalogue["bounce"]
    ] == specs_from_extensions(["wav", "mp3", "m4a"])
    assert not deliver["m4a"]["available"]
    assert not bounce["m4a"]["available"]
    assert "cannot write M4A" in deliver["m4a"]["unavailable_reason"]
    assert all(row["available"] for key, row in deliver.items() if key != "m4a")


def test_an_unavailable_listing_does_not_guess_support_or_repeat_the_probe():
    engine = MagicMock()
    engine.supports_encode.return_value = None
    catalogue = preset_catalogue(engine)
    assert engine.supports_encode.call_count == 1
    for rows in catalogue.values():
        assert all(not row["available"] for row in rows)
        assert all("Could not check" in row["unavailable_reason"] for row in rows)
    assert all(not row["available"] for row in preset_catalogue(None)["deliver"])


def test_legacy_configured_recipes_do_not_pick_up_ordinary_preset_defaults():
    raw = [
        {"ext": "opus", "codec": "libopus", "bitrate_kbps": 96},
        {"ext": "m4a", "codec": "alac"},
        {"ext": "mp3"},
        {"ext": "flac", "sample_rate": 48000, "channels": 1},
    ]
    assert resolve_export_formats({"formats": raw}) == [
        ExportFormatSpec(ext="opus", codec="libopus", bitrate_kbps=96),
        ExportFormatSpec(ext="m4a", codec="alac"),
        ExportFormatSpec(ext="mp3"),
        ExportFormatSpec(ext="flac", sample_rate=48000, channels=1),
    ]


def test_catalogue_engine_reuses_admitted_pair_and_not_a_replaced_executable(tmp_path):
    from podcast_mcp.export import presets
    from podcast_mcp.util.binaries import FFmpegPair

    path = tmp_path / "ffmpeg"
    path.write_bytes(b"first fixture")
    pair = FFmpegPair(str(path), str(tmp_path / "ffprobe"), (8, 0, 1), "explicit")
    with (
        patch.object(presets, "resolve_ffmpeg_pair", return_value=pair),
        patch.object(presets, "FFmpegEngine", side_effect=lambda **_kwargs: object()) as make,
    ):
        first = presets._current_engine()
        assert presets._current_engine() is first
        assert make.call_count == 1

        path.write_bytes(b"replacement fixture with distinct size")
        second = presets._current_engine()
        assert second is not first
        assert presets._current_engine() is second
        assert make.call_count == 2
