"""Tests for vendor-folder camera discovery service (VID-06 Slice 9, #6401)."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import pytest

from podcast_mcp.models import EpisodeProject, Track, save_project
from podcast_mcp.models.timeline import TrackRole
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.media import _video_ingest_folder as folder_svc
from podcast_mcp.services.media import plan_vendor_video_folder
from podcast_mcp.util.coded_error import CodedValueError


def _make_workspace(workspace: Path, tracks: list[Track] | None = None) -> ProjectWorkspace:
    workspace.mkdir(parents=True, exist_ok=True)
    proj = EpisodeProject.create("Discovery Ep", str(workspace))
    proj.timeline.tracks = (
        tracks
        if tracks is not None
        else [
            Track(id="trk_alice", label="Host", role=TrackRole.DIALOGUE, speaker="Alice Smith"),
            Track(id="trk_bob", label="Bob", role=TrackRole.DIALOGUE, speaker=None),
            Track(id="trk_intro", label="Alice Smith", role=TrackRole.INTRO),
            Track(id="trk_music", label="Bob", role=TrackRole.MUSIC),
        ]
    )
    proj_path = save_project(proj)
    with write_grant(WriteGrantKind.DISPATCHER):
        return ProjectWorkspace.open(proj_path)


def test_discover_vendor_folder_pairs_chapters_tracks_and_vendors(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ep_riverside"
    ws = _make_workspace(ws_dir)
    folder = ws_dir / "imports" / "riverside_export"
    folder.mkdir(parents=True, exist_ok=True)

    # Dialogue match via speaker ("Alice Smith") + multiple clips for same speaker
    (folder / "Alice_Smith_Riverside_2026-04-01_raw-video.mp4").write_bytes(b"v1")
    (folder / "Alice_Smith_Riverside_2026-04-02_raw-video.mp4").write_bytes(b"v2")
    (folder / "Alice_Smith_Riverside_2026-04-01_raw-audio.wav").write_bytes(b"a1")
    # Multi-chapter suffix grouping ("Panel Part")
    (folder / "Panel_part_1.mov").write_bytes(b"c1")
    (folder / "Panel_part_2.mov").write_bytes(b"c2")
    # Dialogue fallback match via label ("Bob")
    (folder / "Bob_Riverside.mp4").write_bytes(b"bv1")
    # Unmatched note + hidden dotfile (skipped)
    (folder / "notes.txt").write_text("notes", encoding="utf-8")
    (folder / ".DS_Store").write_bytes(b"junk")

    result = plan_vendor_video_folder(ws, "imports/riverside_export")
    assert result.vendor == "riverside"
    assert result.folder == "imports/riverside_export"
    assert result.scanned_files == 7
    assert result.truncated is False
    assert result.unmatched_paths == ("imports/riverside_export/notes.txt",)

    by_name = {p.speaker_label: p for p in result.people}
    assert set(by_name) == {"Alice Smith", "Bob", "Panel Part"}

    alice = by_name["Alice Smith"]
    assert alice.suggested_track_id == "trk_alice"
    assert alice.audio_paths == (
        "imports/riverside_export/Alice_Smith_Riverside_2026-04-01_raw-audio.wav",
    )
    assert len(alice.video_paths) == 2

    panel = by_name["Panel Part"]
    assert panel.suggested_track_id is None
    assert len(panel.chapter_groups) == 1
    assert panel.chapter_groups[0].camera_family == "chapter_suffix"
    assert panel.chapter_groups[0].file_paths == (
        "imports/riverside_export/Panel_part_1.mov",
        "imports/riverside_export/Panel_part_2.mov",
    )

    bob = by_name["Bob"]
    assert bob.suggested_track_id == "trk_bob"
    assert bob.chapter_groups[0].camera_family == "single"

    # Generic / Zoom + GoPro chapter grouping in depth-1 subfolder; intro/outro skipped
    zoom_dir = ws_dir / "imports" / "Zoom_Take"
    cam_sub = zoom_dir / "Alice"
    cam_sub.mkdir(parents=True, exist_ok=True)
    (cam_sub / "Alice Smith_part_1.mov").write_bytes(b"z1")
    (cam_sub / "GH010042.MP4").write_bytes(b"g1")
    (cam_sub / "GH020042.MP4").write_bytes(b"g2")
    (zoom_dir / "Intro.wav").write_bytes(b"intro")
    zoom_res = plan_vendor_video_folder(ws, zoom_dir)
    assert zoom_res.vendor == "zoom"
    assert zoom_res.folder == "imports/Zoom_Take"
    as_dict = zoom_res.to_dict()
    assert isinstance(as_dict["people"], list)
    assert str(ws_dir) not in repr(as_dict)


def test_a_name_that_is_shortened_in_the_scan_finds_its_track(tmp_path: Path) -> None:
    title = "The Weekly Show About Gardens And Other Quiet Things Episode One Hundred And Twenty By"
    ws = _make_workspace(
        tmp_path / "ep",
        tracks=[
            Track(id="ava", label="Host", role=TrackRole.DIALOGUE, speaker=f"{title} Ava"),
            Track(id="ben", label=f" {title.upper()} BEN", role=TrackRole.DIALOGUE),
            Track(id="jose", label="Jose\u0301", role=TrackRole.DIALOGUE),
        ],
    )
    folder = tmp_path / "ep" / "clips"
    folder.mkdir()
    for name in (f"{title} Ava", f"{title} Ben", "Jos\u00e9"):
        (folder / f"{name}.mp4").write_bytes(name.encode())
    found = plan_vendor_video_folder(ws, "clips")
    assert {person.suggested_track_id for person in found.people} == {"ava", "ben", "jose"}
    ws.project.timeline.tracks[0].role = TrackRole.MUSIC  # nobody's, and it has the name
    refused = {p.new_person_refusal for p in plan_vendor_video_folder(ws, "clips").people}
    assert refused == {folder_svc._SHOW_HAS_NAME, None}


def test_discover_folder_skips_ambiguous_and_non_dialogue_tracks(tmp_path: Path) -> None:
    ws_dir = tmp_path / "ep_ambig"
    ws = _make_workspace(
        ws_dir,
        tracks=[
            Track(id="d1", label="Host A", role=TrackRole.DIALOGUE, speaker="Dana"),
            Track(id="d2", label="Host B", role=TrackRole.DIALOGUE, speaker="Dana"),
            Track(id="intro_only", label="Intro", role=TrackRole.INTRO, speaker="Intro"),
            Track(id="outro_only", label="Outro", role=TrackRole.OUTRO, speaker="Outro"),
        ],
    )
    folder = ws_dir / "clips"
    folder.mkdir()
    (folder / "Dana.mp4").write_bytes(b"d")
    (folder / "Intro.mp4").write_bytes(b"i")
    (folder / "Outro.mp4").write_bytes(b"o")

    res = plan_vendor_video_folder(ws, "clips")
    by_name = {p.speaker_label: p for p in res.people}
    assert by_name["Dana"].suggested_track_id is None
    assert by_name["Intro"].suggested_track_id is None
    assert by_name["Outro"].suggested_track_id is None


def test_discover_folder_refuses_escape_symlinks_depth_and_truncates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws_dir = tmp_path / "ep_sec"
    ws = _make_workspace(ws_dir)
    inside = ws_dir / "imports"
    inside.mkdir(parents=True)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "Alice_secret.mp4").write_bytes(b"secret")

    # Non-directory & missing & hostile paths fail closed cleanly with zero path leak
    sample_file = inside / "note.txt"
    sample_file.write_text("hi", encoding="utf-8")
    bad_obj: Any = 123
    for bad in (
        "",
        "   ",
        "../outside",
        "imports/\x00bad",
        str(outside),
        "imports/missing",
        sample_file,
        bad_obj,
    ):
        with pytest.raises(CodedValueError) as exc:
            plan_vendor_video_folder(ws, bad)
        assert exc.value.code == "invalid_arguments"
        assert str(tmp_path) not in str(exc.value)

    # Symlink directory & symlink child file are refused / skipped cleanly
    try:
        os.symlink(outside, ws_dir / "sym_dir")
        os.symlink(outside / "Alice_secret.mp4", inside / "Alice_sym.mp4")
    except OSError:
        pytest.skip("Symbolic links unsupported in this environment")

    with pytest.raises(CodedValueError) as sym_exc:
        plan_vendor_video_folder(ws, "sym_dir")
    assert sym_exc.value.code == "invalid_arguments"

    # Depth limit > 2 is ignored and symlinked media inside dir is skipped
    deep = inside / "a" / "b" / "c"
    deep.mkdir(parents=True)
    (deep / "DeepSpeaker.mp4").write_bytes(b"deep")
    (inside / "Alice.mp4").write_bytes(b"ok")
    depth_res = plan_vendor_video_folder(ws, ".")
    assert depth_res.folder == "."
    assert {p.speaker_label for p in depth_res.people} == {"Alice"}

    # File cap sets truncated=True cleanly
    monkeypatch.setattr(folder_svc, "_MAX_SCANNED_FILES", 2)
    cap_dir = ws_dir / "capped"
    cap_dir.mkdir()
    for idx in range(4):
        (cap_dir / f"Speaker_{idx}.mp4").write_bytes(b"v")
    cap_res = plan_vendor_video_folder(ws, "capped")
    assert cap_res.scanned_files == 2
    assert cap_res.truncated is True


def test_a_host_at_this_computer_scans_a_folder_anywhere(tmp_path: Path) -> None:
    ws = _make_workspace(tmp_path / "ep")
    export = tmp_path / "Downloads" / "zoom"
    export.mkdir(parents=True)
    (export / "Alice.mp4").write_bytes(b"v")

    result = plan_vendor_video_folder(ws, export, anywhere=True)

    assert result.folder == str(export.resolve())
    assert result.people[0].video_paths == (str((export / "Alice.mp4").resolve()),)
    # What is typed from the project folder still stays in it.
    for bad in ("../Downloads/zoom", export / "gone", export / "Alice.mp4"):
        with pytest.raises(CodedValueError):
            plan_vendor_video_folder(ws, bad, anywhere=True)


def test_a_folder_nobody_may_list_does_not_stop_the_scan_of_a_card(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_workspace(tmp_path / "ep")
    card = tmp_path / "card"
    (card / "DCIM").mkdir(parents=True)
    (card / "DCIM" / "Alice.mp4").write_bytes(b"v")
    (card / "System Volume Information").mkdir()
    denied = {"System Volume Information"}
    listed = Path.iterdir

    def _iterdir(self: Path) -> Any:
        if self.name in denied:
            raise PermissionError(13, "Access is denied", str(self))
        return listed(self)

    monkeypatch.setattr(Path, "iterdir", _iterdir)
    assert plan_vendor_video_folder(ws, card, anywhere=True).people[0].speaker_label == "Alice"
    assert plan_vendor_video_folder(ws, card, anywhere=True).people[0].chapter_groups[
        0
    ].file_sizes == (1,)
    # One that may be listed and not entered.
    inside = Path.is_file

    def _is_file(self: Path) -> bool:
        if self.parent.name == "locked":
            raise PermissionError(13, "Access is denied", str(self))
        return inside(self)

    (card / "locked").mkdir()
    (card / "locked" / "Bob.mp4").write_bytes(b"v")
    monkeypatch.setattr(Path, "is_file", _is_file)
    assert plan_vendor_video_folder(ws, card, anywhere=True).scanned_files == 1
    denied.add("card")
    with pytest.raises(CodedValueError, match="can't read this folder"):
        plan_vendor_video_folder(ws, card, anywhere=True)


def test_a_typed_home_folder_is_scanned(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    ws = _make_workspace(tmp_path / "ep")
    (tmp_path / "zoom").mkdir()
    (tmp_path / "zoom" / "Alice.mp4").write_bytes(b"v")
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    assert plan_vendor_video_folder(ws, "~/zoom", anywhere=True).scanned_files == 1
    with pytest.raises(CodedValueError):
        plan_vendor_video_folder(ws, "~/zoom")


CARDS = {
    "sony": (
        ["PRIVATE/M4ROOT/CLIP/C0001.MP4", "PRIVATE/M4ROOT/CLIP/C0002.MP4"],
        ["PRIVATE/M4ROOT/SUB/C0001S03.MP4", "PRIVATE/M4ROOT/CLIP/C0001M01.XML"],
    ),
    "gopro": (
        ["DCIM/100GOPRO/GX010001.MP4", "DCIM/100GOPRO/GX020001.MP4"],
        ["DCIM/100GOPRO/GX010001.THM", "MISC/version.txt"],
    ),
    "canon": (
        ["DCIM/100CANON/MVI_0001.MP4", "DCIM/101CANON/MVI_0002.MP4"],
        ["DCIM/100CANON/IMG_0003.JPG"],
    ),
    "dji": (["DCIM/DJI_001/DJI_20250101120000_0001_D.MP4", "DCIM/DJI_001/DJI_0002.MP4"], []),
    "insta360": (
        ["DCIM/Camera01/VID_20250101_120000_00_001.mp4", "Card 1/VID_20250101_120500_00_002.mp4"],
        ["DCIM/Camera01/LRV_20250101_120000_01_001.mp4"],
    ),
    "sony-mp4": (["MP_ROOT/100ANV01/MAH00001.MP4", "MP_ROOT/100ANV01/MAH00002.MP4"], []),
    "cinema": (
        ["CONTENTS/CLIPS001/A001C001_250101AB_CANON.MP4", "B001_01011200_C001.mov"],
        ["Proxy/B001_01011200_C001.mp4"],
    ),
    "android": (["20250101_120000.mp4", "PXL_20250101_120000123.mp4"], []),
}


@pytest.mark.parametrize("camera", CARDS)
def test_the_clips_of_a_camera_card_are_those_of_the_person_its_folder_names(
    tmp_path: Path, camera: str
) -> None:
    ws = _make_workspace(tmp_path / "ep")
    clips, others = CARDS[camera]
    for name in ("Bob", "Alice Smith"):
        for file in (*clips, *others):
            path = tmp_path / "cards" / name / file
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"v")

    everyone = plan_vendor_video_folder(ws, tmp_path / "cards", anywhere=True)
    assert [(p.speaker_label, p.suggested_track_id) for p in everyone.people] == [
        ("Alice Smith", "trk_alice"),
        ("Bob", "trk_bob"),
    ]
    for person in everyone.people:
        root = (tmp_path / "cards" / person.speaker_label).resolve()
        found = {Path(path).relative_to(root).as_posix() for path in person.video_paths}
        assert found == set(clips)

    (tmp_path / "cards" / "Bob").rename(tmp_path / "DCIM")
    (one,) = plan_vendor_video_folder(ws, tmp_path / "DCIM", anywhere=True).people
    assert (one.speaker_label, len(one.video_paths)) == ("Camera", 2)


@pytest.mark.parametrize(
    ("file", "person"),
    [
        ("IMG_1234_Alex.mov", "Alex"),
        ("VID_20250101_120000_Alex.mp4", "Alex"),
        ("DJI_0001_Alex.mp4", "Alex"),
        ("C0001_Host1.MP4", "Host1"),
        ("IMG_1234_O'Neil.MOV", "O'Neil"),
        ("A001C001_250101_R1AB.mov", "Episode"),
        ("001_Alex/C0001.MP4", "Alex"),
        ("100Alice/C0001.MP4", "100Alice"),
        ("Alex/Card A/C0001.MP4", "Alex"),
        ("Alex/Sony A7/C0001.MP4", "Alex"),
        ("Alex iPhone 15 Pro/IMG_1234.MOV", "Alex"),
        ("101_Emma/C0001 (1).MP4", "Emma"),
        ("Dr. Alex Smith/20250101_C0001.MP4", "Dr Alex Smith"),
        ("PXL_20250101_120000123.TS.mp4", "Episode"),
    ],
)
def test_a_name_that_someone_added_says_whose_clip_it_is(
    tmp_path: Path, file: str, person: str
) -> None:
    ws = _make_workspace(tmp_path / "ep")
    path = tmp_path / "Episode 12" / file
    path.parent.mkdir(parents=True)
    path.write_bytes(b"v")
    found = plan_vendor_video_folder(ws, tmp_path / "Episode 12", anywhere=True)
    assert [p.speaker_label for p in found.people] == [person]


def test_the_photos_of_a_card_do_not_hide_its_videos(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ws = _make_workspace(tmp_path / "ep")
    monkeypatch.setattr(folder_svc, "_MAX_SCANNED_FILES", 2)
    card = tmp_path / "card" / "DCIM" / "100CANON"
    card.mkdir(parents=True)
    for number in range(30):
        (card / f"IMG_{number:04}.JPG").write_bytes(b"p")
    (card / "MVI_0030.MP4").write_bytes(b"v")

    found = plan_vendor_video_folder(ws, tmp_path / "card", anywhere=True)

    assert not found.truncated
    assert len(found.people[0].video_paths) == 1
