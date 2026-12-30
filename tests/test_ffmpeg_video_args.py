"""Tests for pure FFmpeg video proxy, sprite, still, chunk & mux argv builder (VID-11, #6102)."""

from __future__ import annotations

from typing import Any

import pytest

from podcast_mcp.engines.ffmpeg.video_args import (
    ChunkOverlayInput,
    ChunkRenderOptions,
    OverlayCrop,
    build_chunk_render_args,
    build_concat_video_args,
    build_mux_master_args,
    build_proxy_transcode_args,
    build_sprite_sheet_args,
    escape_ffmpeg_filter_path,
    escape_ffmpeg_filter_text,
    ffmpeg_args_digest,
    resolve_safe_video_encoder,
    validate_cli_path,
)
from podcast_mcp.engines.ffmpeg.video_picture_args import build_full_res_still_args
from podcast_mcp.engines.video_encoder_tier import VideoEncoderProbe, degraded_none_probe
from podcast_mcp.engines.video_export_presets import (
    VIDEO_EXPORT_PRESETS,
    ExportChunk,
    VideoExportPreset,
    resolve_preset_availability,
)
from podcast_mcp.engines.video_overlays import MediaOverlayContent, OverlayRect, VideoOverlay
from podcast_mcp.engines.video_proxy_plan import plan_full_res_still, plan_sprite_sheets
from podcast_mcp.engines.video_reframe import PixelCrop
from podcast_mcp.util.coded_error import CodedValueError

_FP = "ab12cd34ef56"


def _hw_probe(encoder: str = "h264_videotoolbox") -> VideoEncoderProbe:
    return VideoEncoderProbe("hw", encoder, "ok", (encoder,), (), "a" * 64)


def _sw_probe(encoder: str = "libopenh264") -> VideoEncoderProbe:
    return VideoEncoderProbe("openh264", encoder, "hw: none", (encoder,), (), "a" * 64)


class TestEscapingAndCodecGuardrails:
    def test_two_level_filter_escaping_blocks_option_injection_and_preserves_windows_paths(
        self,
    ) -> None:
        # Level-1 escapes \, :, ', % and leading/trailing spaces; Level-2 escapes \, ', [, ], ;, ,
        assert escape_ffmpeg_filter_path("export/ep:1'captions'.ass") == (
            r"export/ep\\:1\\\'captions\\\'.ass"
        )
        assert escape_ffmpeg_filter_path(r"C:\media\ep_01.ass") == (r"C\\:\\\\media\\\\ep_01.ass")
        assert escape_ffmpeg_filter_path("media/foo.ass:fontsdir=/evil") == (
            r"media/foo.ass\\:fontsdir=/evil"
        )
        assert escape_ffmpeg_filter_text(" a:b;c,d[e] ") == r"\\ a\\:b\;c\,d\[e\]\\\ "
        assert escape_ffmpeg_filter_text(" ") == r"\\\ "

    @pytest.mark.parametrize(
        "bad",
        (
            "",
            "   ",
            "-vf",
            " -i",
            "a\nb.mp4",
            "a\x00b.mp4",
            "clip.mp4\r",
            "http://example.com/a.mp4",
            "https://example.com/a.mp4",
            "tcp://127.0.0.1:9999",
            "pipe:0",
            "fd:3",
            "concat:a.mp4|b.mp4",
            "data:text/plain,abc",
            "subfile,start,0,end,10,,media/a.mp4",
            "foo:bar.ass",  # unanchored colon before any path separator
        ),
    )
    def test_validate_cli_path_rejects_option_injection_controls_and_avio_urls(
        self, bad: str
    ) -> None:
        with pytest.raises(CodedValueError) as exc:
            validate_cli_path(bad)
        assert exc.value.code == "invalid_arguments"

    def test_validate_cli_path_allows_windows_drives_and_in_process_ffmpeg_bin(self) -> None:
        assert validate_cli_path(r"C:\media\cam.mov") == r"C:\media\cam.mov"
        assert validate_cli_path("export/ep:1.ass") == "export/ep:1.ass"
        assert (
            validate_cli_path("in-process:ffmpeg", "ffmpeg_bin", allow_in_process_bin=True)
            == "in-process:ffmpeg"
        )
        with pytest.raises(CodedValueError):
            validate_cli_path("in-process:ffmpeg")

    @pytest.mark.parametrize("gpl", ("libx264", "LIBX264", "libx264rgb", "libx265"))
    def test_gpl_encoders_are_always_refused(self, gpl: str) -> None:
        with pytest.raises(CodedValueError) as exc:
            resolve_safe_video_encoder(_hw_probe(gpl))
        assert exc.value.code == "invalid_arguments"
        with pytest.raises(CodedValueError) as exc:
            resolve_safe_video_encoder(_sw_probe(gpl))
        assert exc.value.code == "invalid_arguments"
        with pytest.raises(CodedValueError) as exc:
            resolve_safe_video_encoder(
                _hw_probe(),
                codec="hevc",
                allow_hevc_hardware=True,
                hevc_legal_cleared=True,
                hevc_encoder=gpl,
            )
        assert exc.value.code == "invalid_arguments"

    def test_hevc_requires_hw_tier_and_both_flags_and_none_tier_refuses(self) -> None:
        assert resolve_safe_video_encoder(_hw_probe()) == ("h264_videotoolbox", "hw")
        assert resolve_safe_video_encoder(_sw_probe()) == ("libopenh264", "openh264")
        assert resolve_safe_video_encoder(
            _hw_probe("h264_nvenc"),
            codec="hevc",
            allow_hevc_hardware=True,
            hevc_legal_cleared=True,
        ) == ("hevc_nvenc", "hw")

        with pytest.raises(CodedValueError):
            resolve_safe_video_encoder(_hw_probe(), codec="hevc", allow_hevc_hardware=True)
        with pytest.raises(CodedValueError):
            resolve_safe_video_encoder(
                _sw_probe(), codec="hevc", allow_hevc_hardware=True, hevc_legal_cleared=True
            )
        with pytest.raises(CodedValueError):
            resolve_safe_video_encoder(degraded_none_probe())


class TestProxySpriteAndStillArgs:
    def test_proxy_540p_is_video_only_with_mediaseek_and_exact_bitrate(self) -> None:
        argv = build_proxy_transcode_args(
            "media/cam_a.mov",
            "cache/proxies/540p/seg_00001.mp4",
            tier="proxy_540p",
            source_dims=(3840, 2160),
            probe=_hw_probe(),
            fps=(30000, 1001),
            start_sec=10.0,
            duration_sec=10.0,
        )
        assert "-an" in argv
        # From the keyframe before, so a frame that began long before the segment is not lost.
        assert argv[argv.index("-vf") + 1] == (
            "settb=AVTB,setpts=max(PTS-(1.000000+0.002000)/TB\\,0),"
            "tpad=stop_mode=clone:stop_duration=12.000000,fps=fps=30000/1001:start_time=0:round=up,"
            "trim=end_frame=300,scale=960:540:flags=lanczos"
        )
        assert argv[argv.index("-c:v") + 1] == "h264_videotoolbox"
        assert argv[argv.index("-b:v") + 1] == "2000k"
        assert argv[argv.index("-maxrate") + 1] == "2400k"
        assert argv[argv.index("-bufsize") + 1] == "4800k"
        assert argv[argv.index("-g") + 1] == "300"
        i_idx = argv.index("-i")
        assert argv.index("-ss") < i_idx
        assert argv[i_idx - 3 : i_idx] == ("-noaccurate_seek", "-ss", "9.000000")
        assert "-ss" not in argv[i_idx:] and "-t" not in argv
        assert argv[argv.index("-pix_fmt") + 1] == "yuv420p"
        assert argv[argv.index("-movflags") + 1] == "+faststart"
        assert "libx264" not in argv

    def test_proxy_openh264_uses_constrained_baseline(self) -> None:
        argv = build_proxy_transcode_args(
            "media/cam_a.mov",
            "cache/proxies/360p/seg_00000.mp4",
            tier="proxy_360p",
            source_dims=(1920, 1080),
            probe=_sw_probe(),
            start_sec=0.0,
            duration_sec=10.0,
        )
        assert argv[argv.index("-c:v") + 1] == "libopenh264"
        assert argv[argv.index("-profile:v") + 1] == "constrained_baseline"
        assert argv[argv.index("-vf") + 1].endswith(",scale=640:360:flags=lanczos")

    def test_sprite_sheet_and_full_res_still_argvs(self) -> None:
        grid = plan_sprite_sheets(
            _FP, 20.0, interval_sec=2.0, tile_width=160, tile_height=90, cols=3, rows=2
        )
        assert len(grid.sheets) == 2
        s0_argv = build_sprite_sheet_args(
            "media/cam.mov", "cache/sprites/sheet_0000.jpg", grid.sheets[0], interval_sec=2.0
        )
        assert s0_argv[s0_argv.index("-vf") + 1] == (
            "setpts=max(PTS-0.000000/TB\\,0),tpad=stop_mode=clone:stop_duration=14.000000,"
            "fps=fps=1/2:start_time=0,trim=end_frame=6,scale=160:90:flags=lanczos,scale=out_color_matrix=bt601:out_range=full,tile=3x2"
        )
        assert s0_argv[s0_argv.index("-frames:v") + 1] == "1"
        assert "-an" in s0_argv

        # Sheet 1 starts at 12.0s: pre-roll seek before -i (11.0s), pre-roll clamped to 0 inside -vf,
        # and NO output -ss after -i (otherwise output -ss discards tile=CxR's single PTS=0 frame).
        s1_argv = build_sprite_sheet_args(
            "media/cam.mov", "cache/sprites/sheet_0001.jpg", grid.sheets[1], interval_sec=2.0
        )
        i_idx = s1_argv.index("-i")
        assert s1_argv.index("-ss") < i_idx
        assert s1_argv[s1_argv.index("-ss") + 1] == "11.000000"
        assert "-ss" not in s1_argv[i_idx + 1 :]
        assert s1_argv[s1_argv.index("-vf") + 1] == (
            "setpts=max(PTS-1.000000/TB\\,0),tpad=stop_mode=clone:stop_duration=10.000000,"
            "fps=fps=1/2:start_time=0,trim=end_frame=4,scale=160:90:flags=lanczos,scale=out_color_matrix=bt601:out_range=full,tile=3x2"
        )

        fast_argv = build_sprite_sheet_args(
            "media/cam.mov", "cache/sprites/sheet_0001.jpg", grid.sheets[1], keyframes_only=True
        )
        assert fast_argv[fast_argv.index("-skip_frame") + 1] == "nokey"
        assert fast_argv.index("-skip_frame") < fast_argv.index("-i")
        assert fast_argv.index("-noaccurate_seek") < fast_argv.index("-i")
        assert s1_argv[s1_argv.index("-t") + 1] == "9.000000"
        assert fast_argv[fast_argv.index("-t") + 1] == "11.000000"
        assert fast_argv[fast_argv.index("-vf") + 1] == s1_argv[s1_argv.index("-vf") + 1]
        assert "-skip_frame" not in s0_argv

        still = plan_full_res_still(_FP, 4.5, duration_sec=60.0)
        st_argv = build_full_res_still_args(
            "media/cam.mov",
            "cache/stills/still.jpg",
            still,
            crop=PixelCrop(x=420, y=0, width=1080, height=1920),
        )
        assert st_argv.index("-ss") < st_argv.index("-i")
        assert ",crop=1080:1920:420:0,scale=" in st_argv[st_argv.index("-vf") + 1]
        assert st_argv[st_argv.index("-frames:v") + 1] == "1"


class TestChunkRenderMuxAndDigest:
    def test_chunk_render_composes_crop_overlays_escaped_ass_and_level_52(self) -> None:
        probe = _hw_probe()
        preset_4k = VIDEO_EXPORT_PRESETS["youtube_4k"]
        avail_60 = resolve_preset_availability(preset_4k, probe, fps=60)
        chunk = ExportChunk(0, 0, 3600, 3600, 0.0, 60.0, 60.0, "")

        ov = VideoOverlay(
            overlay_id="broll-1",
            kind="broll",
            row=0,
            start_sec=5.0,
            end_sec=15.0,
            content=MediaOverlayContent(asset_id="b1", source_start_sec=2.0),
        )
        opts = ChunkRenderOptions(
            fps=60,
            crop=PixelCrop(x=0, y=0, width=3840, height=2160),
            subtitles_ass_path="export/ep:1'captions'.ass",
            overlays=(ChunkOverlayInput(ov, "media/broll.mov", OverlayRect(0, 0, 3840, 2160)),),
        )
        argv = build_chunk_render_args(
            "media/master_cam.mov",
            "staging/chunk_0000.mp4",
            preset=preset_4k,
            availability=avail_60,
            chunk=chunk,
            probe=probe,
            options=opts,
        )
        fc = argv[argv.index("-filter_complex") + 1]
        assert "setpts=max(PTS-(0.000000+0.002000)/TB\\,0)," in fc
        assert "crop=3840:2160:0:0,scale=3840:2160:flags=lanczos,setsar=1" in fc
        assert "overlay=x=0:y=0:enable='between(t,4.991667,14.991667)'" in fc
        assert r"ass=filename=export/ep\\:1\\\'captions\\\'.ass" in fc
        assert argv[argv.index("-map") + 1] == "[vout]"
        assert argv[argv.index("-level:v") + 1] == "5.2"
        assert argv[argv.index("-frames:v") + 1] == str(chunk.frame_count)
        assert "-an" in argv

        # Sync-accurate source_start_sec seeks source video while keeping overlay timeline-relative
        shifted_argv = build_chunk_render_args(
            "media/master_cam.mov",
            "staging/chunk_shifted.mp4",
            preset=preset_4k,
            availability=avail_60,
            chunk=chunk,
            probe=probe,
            options=ChunkRenderOptions(
                fps=60,
                source_start_sec=12.5,
                overlays=(ChunkOverlayInput(ov, "media/broll.mov", OverlayRect(0, 0, 3840, 2160)),),
            ),
        )
        shifted_fc = shifted_argv[shifted_argv.index("-filter_complex") + 1]
        assert "setpts=max(PTS-(0.500000+0.002000)/TB\\,0)," in shifted_fc
        assert "overlay=x=0:y=0:enable='between(t,4.991667,14.991667)'" in shifted_fc
        assert shifted_argv[shifted_argv.index("-ss") + 1] == "12.000000"
        assert "[0:v]" in shifted_fc

        # Mismatched preset_id / invalid overlay item / unavailable preset fail closed
        avail_1080 = resolve_preset_availability(
            VIDEO_EXPORT_PRESETS["youtube_1080p"], probe, fps=30
        )
        with pytest.raises(CodedValueError):
            build_chunk_render_args(
                "media/cam.mov",
                "staging/c.mp4",
                preset=preset_4k,
                availability=avail_1080,
                chunk=chunk,
                probe=probe,
            )
        bad_ov: Any = ("not-an-overlay",)
        with pytest.raises(CodedValueError):
            build_chunk_render_args(
                "media/cam.mov",
                "staging/c.mp4",
                preset=preset_4k,
                availability=avail_60,
                chunk=chunk,
                probe=probe,
                options=ChunkRenderOptions(overlays=bad_ov),
            )

        # HEVC chunk emits -tag:v hvc1 for QuickTime compatibility and enforces both flags
        hevc_preset = VideoExportPreset(
            "youtube_4k", "4K HEVC", 3840, 2160, "16:9", "hevc", 14_000, 18_000
        )
        hevc_avail = resolve_preset_availability(hevc_preset, probe, fps=30, hevc_allowed=True)
        with pytest.raises(CodedValueError):
            build_chunk_render_args(
                "media/cam.mov",
                "staging/chunk.mp4",
                preset=hevc_preset,
                availability=hevc_avail,
                chunk=chunk,
                probe=probe,
            )
        hevc_argv = build_chunk_render_args(
            "media/cam.mov",
            "staging/chunk.mp4",
            preset=hevc_preset,
            availability=hevc_avail,
            chunk=chunk,
            probe=probe,
            options=ChunkRenderOptions(fps=30, allow_hevc_hardware=True, hevc_legal_cleared=True),
        )
        assert hevc_argv[hevc_argv.index("-c:v") + 1] == "hevc_videotoolbox"
        assert hevc_argv[hevc_argv.index("-tag:v") + 1] == "hvc1"

    def test_mux_master_preserves_video_copy_aac_master_faststart_and_editlist(self) -> None:
        argv = build_mux_master_args(
            "staging/chunks.txt",
            "export/mastered.wav",
            "export/episode.mp4",
            audio_bitrate_kbps=192,
        )
        assert argv[argv.index("-f") + 1] == "concat"
        assert argv[argv.index("-safe") + 1] == "0"
        assert argv[argv.index("-c:v") + 1] == "copy"
        assert argv[argv.index("-c:a") + 1] == "aac"
        assert argv[argv.index("-b:a") + 1] == "192k"
        assert argv[argv.index("-movflags") + 1] == "+faststart"
        assert argv[argv.index("-use_editlist") + 1] == "1"
        assert "-map" in argv and "0:v:0" in argv and "1:a:0" in argv

        d1 = ffmpeg_args_digest(argv)
        d2 = ffmpeg_args_digest(argv)
        assert d1 == d2 and len(d1) == 64
        assert d1 != ffmpeg_args_digest((*argv[:-1], "export/other.mp4"))
        with pytest.raises(CodedValueError):
            ffmpeg_args_digest(())

        # Mid-episode audio window < 1s preroll emits bounded -t before -i and exact atrim
        win_early = build_mux_master_args(
            "staging/chunks.txt",
            "export/mastered.wav",
            "export/clip.mp4",
            audio_start_sec=0.5,
            audio_duration_sec=1.0,
        )
        idx_audio = win_early.index("export/mastered.wav")
        assert win_early[idx_audio - 3 : idx_audio] == ("-t", "1.500000", "-i")
        assert "-ss" not in win_early
        assert win_early[win_early.index("-af") + 1] == (
            "atrim=start=0.500000:duration=1.000000,asetpts=PTS-STARTPTS"
        )

        # Mid-episode audio window > 1s uses MediaSeek input -ss/-t strictly before -i master_audio
        win_mid = build_mux_master_args(
            "staging/chunks.txt",
            "export/mastered.wav",
            "export/clip_mid.mp4",
            audio_start_sec=65.0,
            audio_duration_sec=10.0,
        )
        idx_mid_audio = win_mid.index("export/mastered.wav")
        assert win_mid[idx_mid_audio - 5 : idx_mid_audio] == (
            "-ss",
            "64.000000",
            "-t",
            "11.000000",
            "-i",
        )
        assert win_mid[win_mid.index("-af") + 1] == (
            "atrim=start=1.000000:duration=10.000000,asetpts=PTS-STARTPTS"
        )

        # Sound shorter than the picture goes on as silence, with or without a window
        whole = build_mux_master_args(
            "staging/chunks.txt", "export/mastered.wav", "export/show.mp4", picture_sec=30.0
        )
        assert whole[whole.index("-af") + 1] == "apad=whole_dur=30.000000"
        part = build_mux_master_args(
            "staging/chunks.txt",
            "export/mastered.wav",
            "export/clip_pad.mp4",
            audio_start_sec=0.0,
            audio_duration_sec=3.0,
            picture_sec=3.0,
        )
        assert part[part.index("-af") + 1].endswith("asetpts=PTS-STARTPTS,apad=whole_dur=3.000000")

        # A clip starts and ends mid-signal, so its sound fades at both ends
        faded = build_mux_master_args(
            "staging/chunks.txt",
            "export/mastered.wav",
            "export/clip_fade.mp4",
            audio_start_sec=0.0,
            audio_duration_sec=3.0,
            picture_sec=3.0,
            edge_fade_sec=0.005,
        )
        assert faded[faded.index("-af") + 1].endswith(
            "asetpts=PTS-STARTPTS,afade=t=in:d=0.005000,"
            "afade=t=out:st=2.995000:d=0.005000,apad=whole_dur=3.000000"
        )

        # Open-ended seek and duration-only window
        seek_only = build_mux_master_args(
            "staging/chunks.txt",
            "export/mastered.wav",
            "export/clip_seek.mp4",
            audio_start_sec=5.0,
        )
        assert seek_only[seek_only.index("-af") + 1] == "atrim=start=1.000000,asetpts=PTS-STARTPTS"
        dur_only = build_mux_master_args(
            "staging/chunks.txt",
            "export/mastered.wav",
            "export/clip_dur.mp4",
            audio_duration_sec=2.0,
        )
        assert dur_only[
            dur_only.index("export/mastered.wav") - 3 : dur_only.index("export/mastered.wav")
        ] == (
            "-t",
            "2.000000",
            "-i",
        )

        for bad_kw in (
            {"audio_start_sec": -0.1},
            {"audio_start_sec": True},
            {"audio_duration_sec": 0.0},
            {"audio_duration_sec": float("nan")},
            {"audio_duration_sec": False},
        ):
            with pytest.raises(CodedValueError):
                build_mux_master_args(
                    "staging/chunks.txt",
                    "export/mastered.wav",
                    "export/bad.mp4",
                    **bad_kw,
                )

        concat_argv = build_concat_video_args("staging/subs.txt", "cache/chunk.mp4")
        assert concat_argv[concat_argv.index("-f") + 1] == "concat"
        assert concat_argv[concat_argv.index("-safe") + 1] == "0"
        assert concat_argv[concat_argv.index("-i") + 1] == "staging/subs.txt"
        assert concat_argv[concat_argv.index("-c:v") + 1] == "copy"
        assert "-an" in concat_argv
        assert concat_argv[-1] == "cache/chunk.mp4"

    def test_chunk_render_args_hold_and_slate_modes(self) -> None:
        probe = _hw_probe()
        preset_1080 = VIDEO_EXPORT_PRESETS["youtube_1080p"]
        avail_30 = resolve_preset_availability(preset_1080, probe, fps=30)
        preset_vert = VIDEO_EXPORT_PRESETS["social_vertical"]
        avail_vert = resolve_preset_availability(preset_vert, probe, fps=30)
        chunk = ExportChunk(0, 0, 15, 15, 0.0, 0.5, 0.5, "")
        ov = VideoOverlay(
            overlay_id="ov1",
            kind="broll",
            row=0,
            start_sec=0.0,
            end_sec=0.5,
            content=MediaOverlayContent(asset_id="b1", source_start_sec=0.0),
        )

        # Hold freezes the single frame at source_start_sec with tpad clone and preserves crop/overlays
        hold_argv = build_chunk_render_args(
            "media/master_cam.mov",
            "staging/chunk_hold.mp4",
            preset=preset_vert,
            availability=avail_vert,
            chunk=chunk,
            probe=probe,
            options=ChunkRenderOptions(
                fps=30,
                source_start_sec=12.5,
                source_mode="hold",
                crop=PixelCrop(240, 0, 1440, 1080),
                overlays=(ChunkOverlayInput(ov, "media/broll.mov", OverlayRect(0, 0, 1080, 1920)),),
            ),
        )
        hold_fc = hold_argv[hold_argv.index("-filter_complex") + 1]
        assert hold_argv[hold_argv.index("-ss") + 1] == "12.000000"
        assert (
            "settb=AVTB,setpts=max(PTS-(0.500000-0.000002)/TB\\,0),"
            "tpad=stop_mode=clone:stop_duration=2.033333,fps=fps=30:start_time=0:round=up,"
            "trim=end_frame=1,tpad="
        ) in hold_fc
        assert "tpad=stop_mode=clone:stop_duration=0.500000,fps=30,trim=duration=0.500000" in (
            hold_fc
        )
        assert "crop=1440:1080:240:0,scale=1080:1920:flags=lanczos,setsar=1[vbase]" in hold_fc
        assert "overlay=x=0:y=0:enable='between(t,-0.016667,0.483333)'" in hold_fc

        # A hold in the first second reads from the start of the file
        hold_early_argv = build_chunk_render_args(
            "media/master_cam.mov",
            "staging/chunk_hold_early.mp4",
            preset=preset_1080,
            availability=avail_30,
            chunk=chunk,
            probe=probe,
            options=ChunkRenderOptions(fps=30, source_start_sec=0.95, source_mode="hold"),
        )
        assert "-ss" not in hold_early_argv
        assert (
            "settb=AVTB,setpts=max(PTS-(0.950000-0.000002)/TB\\,0),"
            "tpad=stop_mode=clone:stop_duration=2.033333,fps=fps=30:start_time=0:round=up,"
            "trim=end_frame=1,tpad="
        ) in hold_early_argv[hold_early_argv.index("-filter_complex") + 1]

        # Slate synthesizes black via lavfi without reading any source file
        slate_argv = build_chunk_render_args(
            None,
            "staging/chunk_slate.mp4",
            preset=preset_1080,
            availability=avail_30,
            chunk=chunk,
            probe=probe,
            options=ChunkRenderOptions(fps=30, source_mode="slate"),
        )
        assert slate_argv[slate_argv.index("-f") + 1] == "lavfi"
        assert slate_argv[slate_argv.index("-i") + 1] == "color=c=black:s=1920x1080:r=30:d=0.500000"
        assert "media/master_cam.mov" not in slate_argv
        slate_fc = slate_argv[slate_argv.index("-filter_complex") + 1]
        assert (
            slate_fc
            == "[0:v]setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709,setsar=1[vbase]"
        )

        # Slate with explicit path still avoids reading it and supports overlays cleanly
        slate_ov_argv = build_chunk_render_args(
            "media/unused.mov",
            "staging/chunk_slate_ov.mp4",
            preset=preset_1080,
            availability=avail_30,
            chunk=chunk,
            probe=probe,
            options=ChunkRenderOptions(
                fps=30,
                source_mode="slate",
                overlays=(ChunkOverlayInput(ov, "media/broll.mov", OverlayRect(0, 0, 1920, 1080)),),
            ),
        )
        assert "media/unused.mov" not in slate_ov_argv
        assert (
            "[0:v]setparams=range=tv:color_primaries=bt709:color_trc=bt709:colorspace=bt709,setsar=1[vbase];"
            in slate_ov_argv[slate_ov_argv.index("-filter_complex") + 1]
        )

        bad_mode: Any = "freeze"
        with pytest.raises(CodedValueError):
            build_chunk_render_args(
                "media/cam.mov",
                "staging/bad.mp4",
                preset=preset_1080,
                availability=avail_30,
                chunk=chunk,
                probe=probe,
                options=ChunkRenderOptions(source_mode=bad_mode),
            )
        for req_mode in ("play", "hold"):
            mode_typed: Any = req_mode
            with pytest.raises(CodedValueError):
                build_chunk_render_args(
                    None,
                    "staging/bad.mp4",
                    preset=preset_1080,
                    availability=avail_30,
                    chunk=chunk,
                    probe=probe,
                    options=ChunkRenderOptions(source_mode=mode_typed),
                )

        cropped_ov_argv = build_chunk_render_args(
            "media/master_cam.mov",
            "staging/chunk_ov_crop.mp4",
            preset=preset_vert,
            availability=avail_vert,
            chunk=chunk,
            probe=probe,
            options=ChunkRenderOptions(
                fps=30,
                overlays=(
                    ChunkOverlayInput(
                        ov,
                        "media/broll.mov",
                        OverlayRect(0, 0, 1080, 1920),
                        crop=OverlayCrop("9:16"),
                    ),
                ),
            ),
        )
        assert (
            "settb=AVTB,setpts=max(PTS-(0.000000+0.002000)/TB\\,0),"
            "tpad=stop_mode=clone:stop_duration=2.500000,fps=fps=30:start_time=0:round=up,"
            "trim=end_frame=15,setpts=PTS+0,"
            "crop=w=min(iw\\,ih*9/16)/1.000000:h=min(ih\\,iw*16/9)/1.000000"
            ":x=iw*0.500000-ow/2:y=ih*0.500000-oh/2,scale=1080:1920:flags=lanczos[ov1]"
        ) in cropped_ov_argv[cropped_ov_argv.index("-filter_complex") + 1]
        bad_crop: Any = "not-a-crop"
        with pytest.raises(CodedValueError):
            ChunkOverlayInput(ov, "media/broll.mov", OverlayRect(0, 0, 1080, 1920), crop=bad_crop)
