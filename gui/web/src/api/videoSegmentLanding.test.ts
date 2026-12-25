import { afterEach, describe, expect, it, vi } from "vitest";
import { fetchCameraSegmentContinuity } from "./videoSegmentLanding";

const PROJECT_PATH = "/episodes/ep-12/episode.sharecut";
const PATH_QUERY = `path=${encodeURIComponent(PROJECT_PATH)}`;

function reply(body: unknown, init?: ResponseInit) {
  return vi.spyOn(globalThis, "fetch").mockResolvedValue(
    new Response(JSON.stringify(body), {
      status: 200,
      headers: { "Content-Type": "application/json" },
      ...init,
    }),
  );
}

describe("videoSegmentLanding API client", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("refuses blank or guest share paths before sending any request", async () => {
    const spy = reply({ visible: true });
    await expect(
      fetchCameraSegmentContinuity({
        projectPath: "   ",
        cameraId: "cam-a",
      }),
    ).rejects.toThrow(/episode path/i);
    await expect(
      fetchCameraSegmentContinuity({
        projectPath: "share:guest-token",
        cameraId: "cam-a",
      }),
    ).rejects.toThrow(/shared view/i);
    expect(spy).not.toHaveBeenCalled();
  });

  it("loads camera continuity with strict visible flag and rejects malformed payloads", async () => {
    reply({ visible: false, spans: [] });
    await expect(
      fetchCameraSegmentContinuity({
        projectPath: PROJECT_PATH,
        cameraId: "cam-a",
      }),
    ).resolves.toMatchObject({ visible: false, spans: [], has_gaps: false });

    const spy = reply({
      visible: true,
      take_id: "take-1",
      camera_id: "cam-a",
      spans: [
        {
          segment_index: 0,
          media_id: "m-0",
          rung_id: "4k30",
          width: 3840,
          height: 2160,
          fps: 30,
          timeline_start_sec: 0,
          timeline_end_sec: 300,
          is_rung_transition: false,
          gap_before_sec: 0,
        },
        {
          segment_index: 1,
          media_id: "m-1",
          rung_id: "1080p30",
          width: 1920,
          height: 1080,
          fps: 30,
          timeline_start_sec: 300,
          timeline_end_sec: 600,
          is_rung_transition: true,
          gap_before_sec: 0,
        },
      ],
      rung_sequence: ["4k30", "1080p30"],
      rung_transition_count: 1,
      missing_segment_indices: [],
      has_gaps: false,
      total_playable_duration_sec: 600,
      remux_required: false,
    });
    const visible = await fetchCameraSegmentContinuity({
      projectPath: PROJECT_PATH,
      cameraId: "cam-a",
      takeId: "take-1",
      verifyDisk: true,
    });
    expect(visible.visible).toBe(true);
    expect(visible.spans).toHaveLength(2);
    expect(visible.rung_transition_count).toBe(1);
    const [url] = spy.mock.calls.at(-1)!;
    expect(url).toBe(
      `/api/video/cameras/cam-a/segments/continuity?take_id=take-1&verify_disk=true&${PATH_QUERY}`,
    );

    reply({ take_id: "missing-visible" });
    await expect(
      fetchCameraSegmentContinuity({
        projectPath: PROJECT_PATH,
        cameraId: "cam-a",
      }),
    ).rejects.toThrow(/unreadable/i);
  });
});
