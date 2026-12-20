import { afterEach, describe, expect, it, vi } from "vitest";
import {
  evaluateCameraSegmentReclaim,
  fetchCameraSegmentContinuity,
  landVideoSegment,
  selectSegmentLandingTransport,
} from "./videoSegmentLanding";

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
    await expect(
      selectSegmentLandingTransport({
        projectPath: "share:guest-token",
        bucketConfigured: false,
      }),
    ).rejects.toThrow(/shared view/i);
    expect(spy).not.toHaveBeenCalled();
  });

  it("selects segment landing transport and validates TURN relay refusal", async () => {
    const spy = reply({
      transport: "hold_on_device",
      allowed_to_send: false,
      hold_bytes_on_device: true,
      notice_code: "relay_pair_refused",
      guest_message: "Waiting for a direct connection.",
      host_notice: "Relay ICE pair refused; keeping segment on guest device.",
      local_candidate_type: "relay",
      remote_candidate_type: "srflx",
    });

    const resp = await selectSegmentLandingTransport({
      projectPath: PROJECT_PATH,
      bucketConfigured: false,
      localCandidateType: "relay",
      remoteCandidateType: "srflx",
      relayPairDetected: true,
    });

    expect(resp.transport).toBe("hold_on_device");
    expect(resp.notice_code).toBe("relay_pair_refused");
    expect(resp.hold_bytes_on_device).toBe(true);
    const [url, init] = spy.mock.calls[0]!;
    expect(url).toBe(`/api/video/segments/transport?${PATH_QUERY}`);
    expect(init?.method).toBe("POST");
  });

  it("loads camera continuity with strict visible flag and rejects malformed payloads", async () => {
    reply({ visible: false, spans: [] });
    await expect(
      fetchCameraSegmentContinuity({
        projectPath: PROJECT_PATH,
        cameraId: "cam-a",
      }),
    ).resolves.toMatchObject({ visible: false, spans: [], has_gaps: false });

    reply({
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

    reply({ take_id: "missing-visible" });
    await expect(
      fetchCameraSegmentContinuity({
        projectPath: PROJECT_PATH,
        cameraId: "cam-a",
      }),
    ).rejects.toThrow(/unreadable/i);
  });

  it("lands video segments and evaluates two-gate reclaim safety", async () => {
    const landSpy = reply({
      media_id: "m-0",
      source_id: "src-0",
      camera_id: "cam-a",
      take_id: "take-1",
      segment_index: 0,
      rung_id: "4k30",
      relpath: "media/cam-a/seg-000.mp4",
      sha256: "a".repeat(64),
      quick_fp: "fp-0",
      durable_bytes: 5_000_000,
      deduplicated: false,
      sync_method: "ledger",
      sync_confidence: 1,
      synced: true,
      missing_segment_indices: [],
      continuity: {
        visible: true,
        take_id: "take-1",
        camera_id: "cam-a",
        spans: [],
        rung_sequence: ["4k30"],
        rung_transition_count: 0,
        missing_segment_indices: [],
        has_gaps: false,
        total_playable_duration_sec: 300,
        remux_required: false,
      },
    });
    const landed = await landVideoSegment({
      projectPath: PROJECT_PATH,
      takeId: "take-1",
      participantId: "p-1",
      cameraId: "cam-a",
      segmentIndex: 0,
      rungId: "4k30",
      width: 3840,
      height: 2160,
      fps: 30,
      startSessionSec: 0,
      durationSec: 300,
      sha256: "a".repeat(64),
      segmentPath: "media/cam-a/seg-000.mp4",
    });
    expect(landed.media_id).toBe("m-0");
    expect(landSpy.mock.calls[0]?.[0]).toBe(
      `/api/video/segments/land?${PATH_QUERY}`,
    );

    const reclaimSpy = reply({
      take_id: "take-1",
      camera_id: "cam-a",
      segment_index: 0,
      reclaimable: false,
      reclaimable_bytes: 0,
      blocking_reasons: ["missing_file_ack"],
      host_landed: true,
      sha256_verified: true,
      sync_row_recorded: true,
      landed_media_id: "m-0",
    });
    const reclaim = await evaluateCameraSegmentReclaim({
      projectPath: PROJECT_PATH,
      cameraId: "cam-a",
      takeId: "take-1",
      segmentIndex: 0,
      fileAckReceived: false,
    });
    expect(reclaim.reclaimable).toBe(false);
    expect(reclaim.blocking_reasons).toEqual(["missing_file_ack"]);
    expect(reclaimSpy.mock.calls[1]?.[0]).toBe(
      `/api/video/cameras/cam-a/segments/reclaim?${PATH_QUERY}`,
    );
  });
});
