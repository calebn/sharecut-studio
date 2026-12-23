import { describe, expect, it } from "vitest";
import { videoReadinessRow } from "./videoReadinessRow";

describe("videoReadinessRow", () => {
  it("returns null for null or visible=false", () => {
    expect(videoReadinessRow(null)).toBeNull();
    expect(videoReadinessRow({ visible: false, status: "ready" })).toBeNull();
  });

  it("maps loading and error states", () => {
    expect(videoReadinessRow("loading")).toEqual({
      id: "video",
      state: "needs-you",
      title: "Video",
      detail: "Checking video export…",
    });

    expect(videoReadinessRow("error")).toEqual({
      id: "video",
      state: "needs-you",
      title: "Video",
      detail: "Could not check video export",
      fix: {
        label: "Fix",
        name: "Fix video export",
        stage: "edit",
        target: "video",
      },
    });
  });

  it("maps ready states with encoder details", () => {
    expect(
      videoReadinessRow({
        visible: true,
        status: "ready",
        encoder_tier: "hw",
        encoder_name: "h264_videotoolbox",
      }),
    ).toEqual({
      id: "video",
      state: "done",
      title: "Video",
      detail: "Ready (h264_videotoolbox)",
    });

    expect(
      videoReadinessRow({
        visible: true,
        status: "ready",
        encoder_tier: "hw",
        encoder_name: null,
      }),
    ).toEqual({
      id: "video",
      state: "done",
      title: "Video",
      detail: "Ready (hardware)",
    });

    expect(
      videoReadinessRow({
        visible: true,
        status: "ready",
        encoder_tier: "openh264",
      }),
    ).toEqual({
      id: "video",
      state: "done",
      title: "Video",
      detail: "Ready (software H.264)",
    });

    expect(
      videoReadinessRow({
        visible: true,
        status: "ready",
        encoder_tier: "none",
      }),
    ).toEqual({
      id: "video",
      state: "done",
      title: "Video",
      detail: "Ready",
    });
  });

  it("maps blocked and warning states with specific issue details and Fix route", () => {
    const fix = {
      label: "Fix",
      name: "Fix video export",
      stage: "edit" as const,
      target: "video",
    };

    expect(
      videoReadinessRow({
        visible: true,
        status: "blocked",
        missing_media_count: 2,
        unsynced_cameras: 1,
        master_audio_present: false,
        encoder_tier: "none",
      }),
    ).toEqual({
      id: "video",
      state: "needs-you",
      title: "Video",
      detail:
        "2 missing camera files · 1 unsynced camera · No audible track · No video encoder",
      fix,
    });

    expect(
      videoReadinessRow({
        visible: true,
        status: "blocked",
        unsynced_cameras: 2,
        master_audio_present: true,
        encoder_tier: "hw",
      }),
    ).toEqual({
      id: "video",
      state: "needs-you",
      title: "Video",
      detail: "2 unsynced cameras",
      fix,
    });

    expect(
      videoReadinessRow({
        visible: true,
        status: "blocked",
        blockers: ["  Disk space too low  "],
        warnings: ["Large render"],
      }),
    ).toEqual({
      id: "video",
      state: "needs-you",
      title: "Video",
      detail: "Disk space too low",
      fix,
    });

    expect(
      videoReadinessRow({
        visible: true,
        status: "warning",
        warnings: ["Using software H.264 encoder"],
      }),
    ).toEqual({
      id: "video",
      state: "needs-you",
      title: "Video",
      detail: "Using software H.264 encoder",
      fix,
    });

    expect(
      videoReadinessRow({
        visible: true,
        status: "blocked",
      }),
    ).toEqual({
      id: "video",
      state: "needs-you",
      title: "Video",
      detail: "Video export blocked",
      fix,
    });

    expect(
      videoReadinessRow({
        visible: true,
        status: "warning",
      }),
    ).toEqual({
      id: "video",
      state: "needs-you",
      title: "Video",
      detail: "Check video settings",
      fix,
    });
  });
});
