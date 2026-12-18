import { describe, expect, it } from "vitest";
import {
  createPressureLadderState,
  evaluatePressureStep,
} from "./pressureLadder";
import { AUDIO_STORAGE_RESERVE_BYTES } from "./videoCapabilities";
import {
  applyPressureToSegments,
  computeVideoSessionQuotaBytes,
  createVideoSegmentPolicyState,
  pauseVideoSegments,
  recordVideoFragment,
  recoverFromCrashMarker,
  rejoinVideoSegments,
  resumeVideoSegments,
  stopVideoSegments,
  VIDEO_SEGMENT_FRAGMENT_SEC,
  VIDEO_SEGMENT_MAX_BYTES,
  VIDEO_SEGMENT_MAX_DURATION_SEC,
  VIDEO_SESSION_QUOTA_MULTIPLIER,
} from "./videoSegmentPolicy";

const COMFORTABLE_FREE_BYTES = 20 * 1024 * 1024 * 1024;
const ONE_GIB = 1024 * 1024 * 1024;

describe("videoSegmentPolicy", () => {
  it("aligns segment constants with D-video-segment-landing and VID-05 caps", () => {
    expect(VIDEO_SEGMENT_FRAGMENT_SEC).toBe(2);
    expect(VIDEO_SEGMENT_MAX_DURATION_SEC).toBe(300);
    expect(VIDEO_SEGMENT_MAX_BYTES).toBe(4 * ONE_GIB);
    expect(VIDEO_SESSION_QUOTA_MULTIPLIER).toBe(2);
    expect(computeVideoSessionQuotaBytes(5 * ONE_GIB)).toBe(10 * ONE_GIB);
    expect(() => computeVideoSessionQuotaBytes(-1)).toThrow(RangeError);
  });

  it("rotates cleanly every 300s (150 x 2s fragments) into standalone CameraMedia segments", () => {
    let state = createVideoSegmentPolicyState({
      cameraId: "cam-host",
      takeIndex: 0,
      tier: "K2",
      initialRung: "4k30",
    });

    // Write 150 closed-GOP 2s fragments = exact 300s (segment 0).
    for (let i = 0; i < 150; i += 1) {
      const step = recordVideoFragment(state, {
        bytes: 8_750_000,
        isKeyframe: true,
        atMs: i * 2_000,
      });
      expect(step.accepted).toBe(true);
      expect(step.rotated).toBe(false);
      state = step.state;
    }

    expect(state.openSegment?.segmentIndex).toBe(0);
    expect(state.openSegment?.fragmentCount).toBe(150);
    expect(state.openSegment?.durationSec).toBe(300);
    expect(state.completedSegments).toHaveLength(0);

    // Fragment #151 at t=300s triggers duration_cap rotation into segment 1.
    const rollover = recordVideoFragment(state, {
      bytes: 8_750_000,
      isKeyframe: true,
      atMs: 300_000,
    });
    expect(rollover.accepted).toBe(true);
    expect(rollover.rotated).toBe(true);
    expect(rollover.openedSegmentIndex).toBe(1);
    expect(rollover.sealedSegment).toMatchObject({
      handoffKind: "CameraMedia",
      cameraId: "cam-host",
      takeIndex: 0,
      segmentIndex: 0,
      rung: "4k30",
      codec: "avc1.640033",
      fragmentCount: 150,
      durationSec: 300,
      bytes: 150 * 8_750_000,
      standalonePlayable: true,
      rotationReason: "duration_cap",
    });
    expect(rollover.state.openSegment?.segmentIndex).toBe(1);
    expect(rollover.state.openSegment?.fragmentCount).toBe(1);
  });

  it("rotates on pressure rung step-down and closes cleanly on audio-only fallback", () => {
    let ladder = createPressureLadderState("K2", "4k30");
    let segState = createVideoSegmentPolicyState({
      cameraId: "cam-guest",
      takeIndex: 2,
      tier: "K2",
      initialRung: ladder.currentRung,
    });

    segState = recordVideoFragment(segState, {
      bytes: 9_000_000,
      isKeyframe: true,
      atMs: 1_000,
    }).state;

    // Moderate queue pressure steps 4k30 -> 1080p60 with requiresNewSegment=true.
    const decision1 = evaluatePressureStep(
      ladder,
      { freeBytes: COMFORTABLE_FREE_BYTES, encodeQueueDepth: 8 },
      10_000,
    );
    expect(decision1.requiresNewSegment).toBe(true);
    ladder = decision1.state;

    const afterStep1 = applyPressureToSegments(segState, decision1, 10_000);
    expect(afterStep1.rotated).toBe(true);
    expect(afterStep1.sealedSegment).toMatchObject({
      segmentIndex: 0,
      rung: "4k30",
      codec: "avc1.640033",
      rotationReason: "rung_change",
      standalonePlayable: true,
    });
    segState = afterStep1.state;
    expect(segState.currentRung).toBe("1080p60");
    expect(segState.currentCodec).toBe("avc1.64002a");

    // Write under the new rung -> opens monotonic segmentIndex 1 with new codec.
    const fragNext = recordVideoFragment(segState, {
      bytes: 3_750_000,
      isKeyframe: true,
      atMs: 12_000,
    });
    expect(fragNext.accepted).toBe(true);
    expect(fragNext.openedSegmentIndex).toBe(1);
    segState = fragNext.state;

    // Crossing the 700 MB reserve stops video immediately -> seals segment 1 cleanly.
    const decisionStop = evaluatePressureStep(
      ladder,
      { freeBytes: AUDIO_STORAGE_RESERVE_BYTES },
      14_000,
    );
    expect(decisionStop.action).toBe("stop_video");
    const afterStop = applyPressureToSegments(segState, decisionStop, 14_000);
    expect(afterStop.rotated).toBe(true);
    expect(afterStop.sealedSegment?.segmentIndex).toBe(1);
    expect(afterStop.sealedSegment?.rung).toBe("1080p60");
    expect(afterStop.state.stoppedReason).toBe("audio_only");

    // Subsequent video fragment is cleanly rejected while audio continues safely.
    const rejected = recordVideoFragment(afterStop.state, {
      bytes: 1_000_000,
      isKeyframe: true,
      atMs: 16_000,
    });
    expect(rejected.accepted).toBe(false);
    expect(rejected.rejectedReason).toBe("audio_only");
  });

  it("rotates cleanly on pause, resume, and rejoin without emitting 0-byte segments", () => {
    let state = createVideoSegmentPolicyState({
      cameraId: "cam-host",
      takeIndex: 0,
      tier: "K3",
      initialRung: "1080p30",
      codecOverride: "avc1.640028",
    });

    // Pausing before any fragment arrives must NOT emit a 0-byte CameraMedia.
    const earlyPause = pauseVideoSegments(state, 500);
    expect(earlyPause.rotated).toBe(false);
    expect(earlyPause.sealedSegment).toBeNull();
    state = resumeVideoSegments(earlyPause.state);

    state = recordVideoFragment(state, {
      bytes: 2_500_000,
      isKeyframe: true,
      atMs: 2_000,
    }).state;

    // Pause seals segment 0; fragments while paused are rejected.
    const paused = pauseVideoSegments(state, 4_000);
    expect(paused.rotated).toBe(true);
    expect(paused.sealedSegment?.segmentIndex).toBe(0);
    expect(paused.sealedSegment?.rotationReason).toBe("pause");

    const whilePaused = recordVideoFragment(paused.state, {
      bytes: 2_500_000,
      isKeyframe: true,
      atMs: 6_000,
    });
    expect(whilePaused.accepted).toBe(false);
    expect(whilePaused.rejectedReason).toBe("paused");

    // Resume opens segment 1; rejoin seals segment 1 and advances to segment 2.
    state = resumeVideoSegments(paused.state);
    const postResume = recordVideoFragment(state, {
      bytes: 2_500_000,
      isKeyframe: true,
      atMs: 10_000,
    });
    expect(postResume.openedSegmentIndex).toBe(1);

    const rejoined = rejoinVideoSegments(postResume.state, { atMs: 20_000 });
    expect(rejoined.rotated).toBe(true);
    expect(rejoined.sealedSegment).toMatchObject({
      segmentIndex: 1,
      rotationReason: "rejoin",
    });

    const postRejoin = recordVideoFragment(rejoined.state, {
      bytes: 2_500_000,
      isKeyframe: true,
      atMs: 22_000,
    });
    expect(postRejoin.openedSegmentIndex).toBe(2);

    const stopped = stopVideoSegments(postRejoin.state, 24_000);
    expect(stopped.sealedSegment?.segmentIndex).toBe(2);
    expect(stopped.sealedSegment?.rotationReason).toBe("stop");
    expect(stopped.state.completedSegments.map((s) => s.segmentIndex)).toEqual([
      0, 1, 2,
    ]);
  });

  it("rotates before exceeding the 4 GiB per-segment cap and stops before 2x session quota", () => {
    // 1. 4 GiB segment cap rotation
    const projectedBytes = 5 * ONE_GIB;
    const sessionQuota = computeVideoSessionQuotaBytes(projectedBytes);
    expect(sessionQuota).toBe(10 * ONE_GIB);

    let state = createVideoSegmentPolicyState({
      cameraId: "cam-4k",
      takeIndex: 0,
      tier: "K2",
      initialRung: "4k30",
      sessionQuotaBytes: sessionQuota,
    });

    // Write two 2 GiB chunks -> exact 4 GiB fits in segment 0.
    state = recordVideoFragment(state, {
      bytes: 2 * ONE_GIB,
      isKeyframe: true,
      atMs: 2_000,
    }).state;
    state = recordVideoFragment(state, {
      bytes: 2 * ONE_GIB,
      isKeyframe: true,
      atMs: 4_000,
    }).state;
    expect(state.openSegment?.bytes).toBe(VIDEO_SEGMENT_MAX_BYTES);

    // Next 1 GiB fragment MUST rotate BEFORE exceeding 4 GiB.
    const capRotate = recordVideoFragment(state, {
      bytes: ONE_GIB,
      isKeyframe: true,
      atMs: 6_000,
    });
    expect(capRotate.accepted).toBe(true);
    expect(capRotate.rotated).toBe(true);
    expect(capRotate.sealedSegment?.bytes).toBe(VIDEO_SEGMENT_MAX_BYTES);
    expect(capRotate.sealedSegment?.rotationReason).toBe("size_cap");
    expect(capRotate.openedSegmentIndex).toBe(1);
    state = capRotate.state;

    // Fill session up to 10 GiB (5 GiB already recorded + 3 GiB + 2 GiB).
    state = recordVideoFragment(state, {
      bytes: 3 * ONE_GIB,
      isKeyframe: true,
      atMs: 8_000,
    }).state;
    // Rotate at 4 GiB boundary once more, then approach 10 GiB total.
    state = recordVideoFragment(state, {
      bytes: 2 * ONE_GIB,
      isKeyframe: true,
      atMs: 10_000,
    }).state;
    expect(state.totalRecordedBytes).toBe(sessionQuota);

    // Adding even 1 byte past the 2x session quota seals segment 2 cleanly and stops.
    const overQuota = recordVideoFragment(state, {
      bytes: 1024,
      isKeyframe: true,
      atMs: 12_000,
    });
    expect(overQuota.accepted).toBe(false);
    expect(overQuota.rejectedReason).toBe("session_quota");
    expect(overQuota.rotated).toBe(true);
    expect(overQuota.sealedSegment).toMatchObject({
      segmentIndex: 2,
      bytes: 2 * ONE_GIB,
      rotationReason: "session_quota",
    });
    expect(overQuota.state.stoppedReason).toBe("session_quota");
  });

  it("writes flush-time crash markers and recovers without overwriting the partial segment index", () => {
    let state = createVideoSegmentPolicyState({
      cameraId: "cam-crash",
      takeIndex: 1,
      tier: "K2",
      initialRung: "4k30",
    });

    const f1 = recordVideoFragment(state, {
      bytes: 8_000_000,
      isKeyframe: true,
      atMs: 2_000,
    });
    const f2 = recordVideoFragment(f1.state, {
      bytes: 8_200_000,
      isKeyframe: true,
      atMs: 4_000,
    });
    state = f2.state;

    expect(state.lastCrashMarker).toMatchObject({
      schemaVersion: 1,
      segmentIndex: 0,
      nextSegmentIndex: 1,
      durableFragments: 2,
      durableDurationSec: 4,
      durableBytes: 16_200_000,
      closedGopBoundary: true,
      state: "open",
      rotationReason: null,
    });

    // Simulate abrupt tab crash -> restore from durable marker.
    const recovered = recoverFromCrashMarker(state.lastCrashMarker!);
    expect(recovered.recoveredSegment).toMatchObject({
      handoffKind: "CameraMedia",
      segmentIndex: 0,
      fragmentCount: 2,
      durationSec: 4,
      bytes: 16_200_000,
      standalonePlayable: true,
      rotationReason: "crash_recovery",
    });
    expect(recovered.state.nextSegmentIndex).toBe(1);

    // Next recorded fragment after reload starts safely at segmentIndex 1.
    const afterReload = recordVideoFragment(recovered.state, {
      bytes: 8_000_000,
      isKeyframe: true,
      atMs: 8_000,
    });
    expect(afterReload.openedSegmentIndex).toBe(1);
    expect(afterReload.state.completedSegments[0]?.segmentIndex).toBe(0);
  });
});
