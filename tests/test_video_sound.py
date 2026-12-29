"""The sound of a video file as an audio file that starts where the video starts (#6033)."""

from __future__ import annotations

import errno
import json
import subprocess
import sys
import wave
from pathlib import Path
from typing import Any

import numpy as np
import pytest
from typer.testing import CliRunner

from podcast_mcp.cli.main import app
from podcast_mcp.engines.ffmpeg import FFmpegEngine, runtime
from podcast_mcp.engines.ffmpeg.probe import _AudioExtentTimedOut
from podcast_mcp.engines.video_probe_parser import AudioStreamInfo, parse_audio_streams
from podcast_mcp.engines.video_sound import VideoSound, video_sound
from podcast_mcp.models import EpisodeProject, save_project
from podcast_mcp.project.store import WriteGrantKind, write_grant
from podcast_mcp.services.app import ProjectWorkspace
from podcast_mcp.services.document import EpisodeService
from podcast_mcp.services.media import _camera_files, video_sound_file
from podcast_mcp.util.coded_error import CodedValueError
from podcast_mcp.util.progress import CancelledProgress, NullProgress, bind_progress
from podcast_mcp.util.write_failure import ProjectWriteFailedError

BEEP_SEC = 1.0


def beep(seconds: float, rate: int = 48_000, channels: int = 1, at: float = BEEP_SEC) -> np.ndarray:
    """Quiet noise with a beep that starts at once, loud on its first sample."""
    noise = np.random.default_rng(5).normal(0.0, 0.002, (round(seconds * rate), channels))
    first, clock = round(at * rate), np.arange(round(0.1 * rate)) / rate
    noise[first : first + clock.size] += 0.6 * np.cos(2 * np.pi * 1000.0 * clock)[:, None]
    return noise


def write_wav(path: Path, sound: np.ndarray, rate: int) -> Path:
    with wave.open(str(path), "wb") as out:
        out.setnchannels(sound.shape[1])
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(np.rint(sound * 32767).astype("<i2").tobytes())
    return path


def video_with(
    path: Path,
    *sounds: np.ndarray,
    rate: int = 48_000,
    codec: str = "aac",
    late: float = 0.0,
    picture_late: float = 0.0,
    flash_at: float = BEEP_SEC,
    extra: tuple[str, ...] = (),
) -> Path:
    """A small video whose picture flashes at *flash_at* on the clock of the file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    flash = f"drawbox=c=white:t=fill:enable='between(t,{flash_at - 0.001},{flash_at + 0.099})'"
    argv = ["ffmpeg", "-v", "error", "-y", "-itsoffset", str(picture_late), "-f", "lavfi"]
    argv += ["-i", "color=black:s=64x48:r=25:d=4"]
    maps = ["-map", "0:v"]
    for n, sound in enumerate(sounds, 1):
        wav = write_wav(path.with_name(f"{path.stem}-{n}.wav"), sound, rate)
        argv += ["-itsoffset", str(late), "-i", str(wav)]
        maps += ["-map", f"{n}:a"]
    if path.suffix == ".mp4":  # that FFmpeg writes ProRes into only as the file's twin
        extra = (*extra, "-f", "mov")
    argv += [*maps, "-vf", flash, "-c:v", "prores_ks", "-c:a", codec, *extra, str(path)]
    subprocess.run(argv, check=True)
    for n in range(1, len(sounds) + 1):
        path.with_name(f"{path.stem}-{n}.wav").unlink()
    return path


def cut_in_half(path: Path) -> bytes:
    """What is there of a file whose copy broke off."""
    whole = path.read_bytes()
    return whole[: len(whole) // 2]


def samples(path: Path, stream: int = 0) -> np.ndarray:
    info = FFmpegEngine().probe(path)
    argv = ["ffmpeg", "-v", "error", "-i", str(path), "-map", f"0:a:{stream}", "-f", "f32le", "-"]
    raw = subprocess.run(argv, check=True, capture_output=True).stdout
    return np.frombuffer(raw, "<f4").reshape(-1, info.channels)


def beep_at(sound: np.ndarray, rate: int) -> float:
    return float(np.argmax(np.max(np.abs(sound), axis=1) > 0.2)) / rate


@pytest.fixture
def ws(tmp_path: Path) -> ProjectWorkspace:
    return ProjectWorkspace.open(save_project(EpisodeProject.create("Ep", str(tmp_path / "ep"))))


def _track_file(ws: ProjectWorkspace, track_id: str = "ava") -> Path:
    track = ProjectWorkspace.open(ws.path).project.track_by_id(track_id)
    assert track is not None and track.media is not None
    return ws.path.parent / track.media.path


@pytest.mark.parametrize(
    ("name", "codec", "rate", "within_sec"),
    [
        ("Ava.mov", "pcm_s16le", 44_100, 0.0),
        ("Ava.mov", "pcm_s16le", 48_000, 0.0),
        # An MP4 keeps where a track starts in milliseconds.
        ("Ava.mp4", "aac", 44_100, 0.0011),
        ("Ava.mp4", "aac", 48_000, 0.0011),
        ("Ava.mkv", "flac", 48_000, 0.0),
        ("Ava.mkv", "aac", 48_000, 0.0011),  # so does this one with every stretch
    ],
)
@pytest.mark.parametrize(("late", "picture_late"), [(0.0, 0.0), (0.7, 0.0), (0.0, 0.52)])
def test_the_sound_keeps_its_place_against_the_picture(
    ws: ProjectWorkspace,
    tmp_path: Path,
    name: str,
    codec: str,
    rate: int,
    within_sec: float,
    late: float,
    picture_late: float,
) -> None:
    video = video_with(
        tmp_path / name,
        beep(3.0, rate, 2),
        rate=rate,
        codec=codec,
        late=late,
        picture_late=picture_late,
    )
    EpisodeService(ws).add_track("ava", str(video))
    made = _track_file(ws)
    assert made.parent == ws.path.parent / "raw" and made.name == "Ava.wav"
    info = FFmpegEngine().probe(made)
    assert (info.sample_rate, info.channels) == (rate, 2)
    start = float(FFmpegEngine().probe_video_json(video)["format"]["start_time"])
    found = beep_at(samples(made), rate) + start
    assert found == pytest.approx(BEEP_SEC + late, abs=within_sec + 0.5 / rate)


@pytest.mark.parametrize(
    ("codec", "kept"), [("pcm_s16le", "s16"), ("pcm_s24le", "s32"), ("pcm_f32le", "flt")]
)
def test_no_sample_changes(ws: ProjectWorkspace, tmp_path: Path, codec: str, kept: str) -> None:
    video = video_with(tmp_path / "Ava.mov", beep(3.0, 44_100), rate=44_100, codec=codec)
    EpisodeService(ws).add_track("ava", str(video))
    made = _track_file(ws)
    assert FFmpegEngine().probe(made).sample_fmt == kept
    assert np.array_equal(samples(made), samples(video))


def test_a_hole_in_the_sound_is_silence_and_what_follows_stays_in_step(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    # The clock of the sound jumps by half a second before the beep, as after lost packets.
    video = video_with(
        tmp_path / "Ava.mkv",
        beep(3.0),
        codec="flac",
        extra=("-af", "asetpts=PTS+gt(T\\,0.5)*0.5/TB"),
    )
    EpisodeService(ws).add_track("ava", str(video))
    sound = samples(_track_file(ws))
    assert sound.shape[0] == pytest.approx(3.5 * 48_000, abs=100)
    assert beep_at(sound, 48_000) == pytest.approx(BEEP_SEC + 0.5, abs=0.001)


def test_surround_sound_becomes_stereo(ws: ProjectWorkspace, tmp_path: Path) -> None:
    video = video_with(tmp_path / "Ava.mp4", beep(2.0, channels=6))
    EpisodeService(ws).add_track("ava", str(video))
    sound = samples(_track_file(ws))
    assert sound.shape[1] == 2
    assert beep_at(sound, 48_000) == pytest.approx(BEEP_SEC, abs=0.001)


def test_the_main_sound_track_is_taken_and_named(ws: ProjectWorkspace, tmp_path: Path) -> None:
    marks = ("-disposition:a:0", "0", "-disposition:a:1", "default")
    video = video_with(
        tmp_path / "Ava.mkv", beep(2.0, at=0.5), beep(2.0), codec="flac", extra=marks
    )
    said = EpisodeService(ws).add_track("ava", str(video))
    assert said == "Added track ava. Ava.mkv has 2 sound tracks, and ShareCut uses number 2."
    assert beep_at(samples(_track_file(ws)), 48_000) == pytest.approx(BEEP_SEC, abs=0.001)


def _stream(**given: Any) -> AudioStreamInfo:
    values: dict[str, Any] = {
        "stream_index": 1,
        "codec_name": "aac",
        "sample_rate": 48_000,
        "channels": 2,
        "channel_layout": None,
        "duration_sec": None,
        "start_time_sec": None,
    }
    return AudioStreamInfo(**{**values, **given})


def test_a_sound_track_that_ffmpeg_cannot_read_is_passed_over() -> None:
    # The spatial sound of an iPhone: FFprobe names no codec for it.
    apac = {"codec_type": "audio", "channels": 4, "disposition": {"default": 1}}
    aac = {"codec_type": "audio", "codec_name": "aac", "channels": 2, "sample_rate": "48000"}
    found = video_sound(parse_audio_streams({"streams": [{"codec_type": "video"}, apac, aac]}))
    assert found == VideoSound(1, 1, "aac", 48_000, 2)
    assert video_sound(parse_audio_streams({"streams": [apac]})) is None


@pytest.mark.parametrize(
    ("given", "bytes_per_frame"),
    [
        ({"channels": 1}, 3),
        ({"channels": 6, "channel_layout": "5.1"}, 2 * 3),
        ({"channels": 6}, 3),
        ({"codec_name": "pcm_s16be"}, 2 * 2),
        ({"codec_name": "pcm_f32le", "channels": 1}, 4),
    ],
)
def test_what_a_wav_takes_on_the_disk(given: dict[str, Any], bytes_per_frame: int) -> None:
    sound = video_sound([_stream(**given)])
    assert sound is not None and sound.wav_bytes(10.0) == 10 * 48_000 * bytes_per_frame


def test_a_video_without_sound_is_refused(ws: ProjectWorkspace, tmp_path: Path) -> None:
    video = video_with(tmp_path / "Wide.mp4")
    with pytest.raises(CodedValueError, match=r"^Wide\.mp4 has no sound\.$"):
        EpisodeService(ws).add_track("wide", str(video))
    assert list((ws.path.parent / "raw").rglob("*")) == []


def test_a_video_in_the_project_folder_is_no_audio_file_either(ws: ProjectWorkspace) -> None:
    video = video_with(ws.path.parent / "raw" / "video" / "Ava.mp4", beep(2.0))
    EpisodeService(ws).add_track("ava", str(video))
    assert _track_file(ws).name == "Ava.wav"
    EpisodeService(ws).set_track_media("ava", str(video))
    assert _track_file(ws).name == "Ava_2.wav"


def test_a_command_never_takes_the_sound_out_while_it_holds_the_project(
    ws: ProjectWorkspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    video_with(ws.path.parent / "raw" / "video" / "Ava.mp4", beep(2.0))
    with write_grant(WriteGrantKind.DISPATCHER):
        EpisodeService(ws).add_empty_track("ava")

    def never(*_args: Any) -> bytes:
        raise AssertionError("the project is held")

    monkeypatch.setattr(runtime, "_run_cancellable", never)
    payload = json.dumps({"track_id": "ava", "rel_path": "raw/video/Ava.mp4"})
    argv = ["doc", "submit", "--project", str(ws.path), "SetTrackMedia", "--payload", payload]
    result = CliRunner().invoke(app, argv)
    assert result.exit_code == 0, result.output
    assert _track_file(ws).name == "Ava.mp4"


def test_new_audio_for_a_track_says_which_sound_it_is(ws: ProjectWorkspace, tmp_path: Path) -> None:
    video = video_with(tmp_path / "Ava.mkv", beep(2.0), beep(2.0), codec="flac")
    with write_grant(WriteGrantKind.DISPATCHER):
        EpisodeService(ws).add_empty_track("ava")
    done = EpisodeService(ws).set_track_media("ava", str(video))
    assert done.note == "Ava.mkv has 2 sound tracks, and ShareCut uses number 1."


def test_a_file_that_was_cut_off_or_damaged_comes_in_and_says_so(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    whole = video_with(tmp_path / "whole.mkv", beep(4.0), codec="flac")
    cut, bad = tmp_path / "cut.mkv", tmp_path / "bad.mkv"
    cut.write_bytes(cut_in_half(whole))
    wrong = bytearray(whole.read_bytes())
    at = len(wrong) // 2
    wrong[at : at + 20_000] = bytes(20_000)
    bad.write_bytes(wrong)
    said = EpisodeService(ws).add_track("cut", str(cut))
    assert "The sound of cut.mkv stops at 0:0" in said and "instead of 0:04." in said
    assert "If you have a whole one, import that instead." in said
    said = EpisodeService(ws).add_track("bad", str(bad))
    assert "Parts of the sound of bad.mkv can't be read and may be missing." in said
    # A sound that ends before the picture is as it was recorded.
    short = video_with(tmp_path / "short.mp4", beep(2.0))
    assert EpisodeService(ws).add_track("short", str(short)) == "Added track short"


@pytest.mark.parametrize(
    ("line", "counts"),
    [
        ("[h264 @ 0x55d0] co located POCs unavailable", False),
        ("[in#0/mov,mp4,m4a,3gp,3g2,mj2 @ 0x5] Referenced QT chapter track not found", False),
        ("[mov,mp4,m4a,3gp,3g2,mj2 @ 0x5] Referenced QT chapter track not found", False),
        ("[aac @ 0x5] Input buffer exhausted before END element found", True),
        ("[aist#0:1/aac @ 0x5] [dec:aac @ 0x6] Error submitting packet to decoder: x", True),
        ("Error while decoding stream #0:1: Invalid data found when processing input", True),
        ("[mov,mp4,m4a,3gp,3g2,mj2 @ 0x5] stream 1, offset 0x77d36: partial file", True),
        ("[in#0/matroska,webm @ 0x5] File ended prematurely", True),
        ("[in#0/matroska,webm @ 0x5] Error during demuxing: Input/output error", True),
        ("[matroska,webm @ 0x5] Element at 0x1 ending at 0x9 exceeds containing master el"
         "ement ending at 0x5", True),
    ],
)  # fmt: skip
def test_only_trouble_with_the_sound_or_with_reading_the_file_is_damage(
    line: str, counts: bool
) -> None:
    sound = VideoSound(0, 1, "aac", 48_000, 2)
    before = "[h264 @ 0x55d0] co located POCs unavailable\n"
    assert sound.damage_in(f"{before}{line}\n".encode()) is counts


def test_a_missing_chapter_list_says_nothing_about_the_sound(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    chapters = tmp_path / "chapters.txt"
    chapters.write_text(
        ";FFMETADATA1\n[CHAPTER]\nTIMEBASE=1/1\nSTART=0\nEND=2\ntitle=One\n", encoding="utf-8"
    )
    plain = video_with(tmp_path / "plain.mov", beep(4.0), codec="pcm_s16le")
    video = tmp_path / "Ava.mov"
    argv = ["ffmpeg", "-v", "error", "-i", str(plain), "-i", str(chapters)]
    argv += ["-map", "0:v", "-map", "0:a", "-map_chapters", "1", "-c", "copy", str(video)]
    subprocess.run(argv, check=True)
    # Both tracks name the list by its number.
    three, missing = (b"chap" + number.to_bytes(4, "big") for number in (3, 99))
    video.write_bytes(video.read_bytes().replace(three, missing))
    log = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(video), "-f", "null", "-"], capture_output=True
    ).stderr
    assert b"Referenced QT chapter track not found" in log
    assert EpisodeService(ws).add_track("ava", str(video)) == "Added track ava"


def test_the_whole_log_is_read_past_what_the_picture_fills_it_with() -> None:
    said = "import sys; sys.stderr.write('[h264 @ 0x1] noise\\n' * 500 + 'last')"
    log = runtime._run_cancellable([sys.executable, "-c", said], lambda: False)
    assert log.endswith(b"last")


def test_a_length_that_the_file_is_not_sure_of_is_left_out(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    # In pieces of two seconds, of which the last is not whole: the file knows only its pieces.
    pieces = ("-movflags", "empty_moov", "-frag_duration", "2000000")
    whole = video_with(tmp_path / "whole.mp4", beep(4.0), codec="pcm_s16le", extra=pieces)
    data = whole.read_bytes()
    cut = tmp_path / "Ava.mp4"
    cut.write_bytes(data[: data.rindex(b"mdat") + 1000])
    said = EpisodeService(ws).add_track("ava", str(cut))
    assert "The sound of Ava.mp4 stops at 0:02. The file may be cut off" in said


def test_a_file_that_ffprobe_has_no_time_for_is_not_called_damaged(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    video = video_with(tmp_path / "Ava.mkv", beep(2.0), codec="flac", extra=("-live", "1"))

    def slow(*_args: Any, **_given: Any) -> None:
        raise _AudioExtentTimedOut

    monkeypatch.setattr("podcast_mcp.engines.ffmpeg.probe._read_audio_extent", slow)
    with pytest.raises(CodedValueError, match=r"^Ava\.mkv couldn't be checked\. Try again\.$"):
        EpisodeService(ws).add_track("ava", str(video))


def test_a_file_that_is_no_video_is_refused_in_plain_words(
    ws: ProjectWorkspace, tmp_path: Path
) -> None:
    (tmp_path / "Ava.mp4").write_bytes(b"not yet")
    with pytest.raises(CodedValueError) as caught:
        EpisodeService(ws).add_track("ava", str(tmp_path / "Ava.mp4"))
    assert str(caught.value) == "Ava.mp4 can't be read. It may be damaged or still copying."


def test_a_name_in_another_script_works(ws: ProjectWorkspace, tmp_path: Path) -> None:
    EpisodeService(ws).add_track("a", str(video_with(tmp_path / "日本.mp4", beep(2.0))))
    EpisodeService(ws).add_track("b", str(write_wav(tmp_path / "Иван.wav", beep(2.0), 48_000)))
    assert [_track_file(ws, name).name for name in ("a", "b")] == ["日本.wav", "Иван.wav"]


def test_a_track_that_is_saved_stays_when_it_cannot_be_prepared(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def fails(*_args: Any, **_given: Any) -> None:
        raise OSError(errno.ENAMETOOLONG, "File name too long")

    monkeypatch.setattr(video_sound_file, "schedule_track_waveforms", fails)
    video = video_with(tmp_path / "Ava.mp4", beep(2.0))
    assert EpisodeService(ws).add_track("ava", str(video)) == "Added track ava"


class _Stop(NullProgress):
    def update(self, task_id: str, current: int, **_given: Any) -> None:
        if task_id == "video_sound":
            raise CancelledProgress("stop")


@pytest.mark.parametrize("why", ["cancel", "disk full", "no room", "damaged"])
def test_an_import_that_stops_leaves_nothing(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, why: str
) -> None:
    video = video_with(tmp_path / "Ava.mp4", beep(2.0))
    raised: type[BaseException] | tuple[type[BaseException], ...] = CancelledProgress
    if why == "disk full":
        said = b"av_interleaved_write_frame(): No space left on device"

        def fails(cmd: list[str], _check: object) -> None:
            Path(cmd[-1]).write_bytes(b"RIFF")
            raise subprocess.CalledProcessError(1, cmd, stderr=said)

        monkeypatch.setattr(runtime, "_run_cancellable", fails)
        raised = ProjectWriteFailedError
    elif why == "no room":
        monkeypatch.setattr(video_sound_file, "free_bytes", lambda _folder: 1000)
        raised = ProjectWriteFailedError
    elif why == "damaged":
        monkeypatch.setattr(VideoSound, "wav_args", lambda *_a: ["ffmpeg", "-i", "/nowhere"])
        raised = CodedValueError
    with (
        bind_progress(_Stop() if why == "cancel" else NullProgress()),
        pytest.raises(raised) as caught,
    ):
        EpisodeService(ws).add_track("ava", str(video))
    if why == "disk full":
        assert str(caught.value) == (
            "The disk is full, so the sound of Ava.mp4 can't be taken out. Free some space, then "
            "try again."
        )
    if why == "no room":
        assert str(caught.value).startswith("There isn't enough disk space for the sound.")
    if why == "damaged":
        assert str(caught.value) == "The sound of Ava.mp4 can't be read. The file may be damaged."
    assert list((ws.path.parent / "raw").rglob("*")) == []
    assert ProjectWorkspace.open(ws.path).project.tracks == []


def test_the_command_line_takes_the_sound_with_video_off(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("PODCAST_VIDEO", raising=False)
    video = video_with(tmp_path / "Ava.mp4", beep(2.0))
    argv = ["episode", "add-track", "--project", str(ws.path), "--id", "ava", "--file", str(video)]
    result = CliRunner().invoke(app, argv)
    assert result.exit_code == 0, result.output
    project = ProjectWorkspace.open(ws.path).project
    assert project.timeline.cameras == [] and [t.id for t in project.tracks] == ["ava"]
    assert not list((ws.path.parent / "raw").glob(".import-*"))


def test_leftovers_of_an_import_that_was_killed_go_at_the_next_one(
    ws: ProjectWorkspace, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    left = ws.path.parent / "raw" / ".import-999999999-aa"
    left.mkdir(parents=True)
    monkeypatch.setattr(_camera_files, "_ORPHAN_AGE_SEC", -1)
    EpisodeService(ws).add_track("ava", str(video_with(tmp_path / "Ava.mp4", beep(2.0))))
    assert not left.exists()
