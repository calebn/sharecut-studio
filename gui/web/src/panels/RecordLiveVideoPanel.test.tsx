import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { NO_VIDEO_SEND, type VideoPreflightReport } from "../record";
import type {
  GuestVideoPreflightInput,
  LiveVideoParticipantInput,
} from "../record/keeper/liveVideoPolicy";
import {
  AUDIO_STORAGE_RESERVE_BYTES,
  detectVideoKeeperCapabilities,
  selectInitialVideoRung,
} from "../record/keeper/videoCapabilities";
import type { VideoSegmentReclaimInput } from "../record/keeper/videoReclaim";
import {
  getLiveVideoWants,
  resetLiveVideoBridge,
  setRemoteLiveVideo,
} from "../record/monitor/liveVideoBridge";
import { expectNoA11yViolations } from "../test/a11y";
import { stubViewportShell } from "../test/viewportShell";
import { RecordLiveVideoPanel } from "./RecordLiveVideoPanel";

const SHA_A = "a".repeat(64);
const SHA_B = "b".repeat(64);

function makeParticipants(count: number): LiveVideoParticipantInput[] {
  const list: LiveVideoParticipantInput[] = [];
  for (let i = 0; i < count; i += 1) {
    list.push({
      id: `peer-${String(i + 1)}`,
      displayName: i === 2 ? "  " : `Participant ${String(i + 1)}`,
      cameraEnabled: true,
      videoConsentGranted: true,
      speaking: i === 0,
      isLocal: i === 0,
    });
  }
  return list;
}

const PREFLIGHT_LOW_STORAGE: GuestVideoPreflightInput = {
  tier: "K2",
  camera: { width: 1280, height: 720, fps: 30 },
  durationMinutes: 20,
  availableStorageBytes: AUDIO_STORAGE_RESERVE_BYTES + 10 * 1024 * 1024,
  storagePersisted: false,
};

const KEEPER_SEGMENTS: readonly VideoSegmentReclaimInput[] = [
  {
    segmentIndex: 0,
    byteLength: 1_048_576,
    localSha256: SHA_A,
    landedSha256: SHA_A,
    fileAckReceived: true,
    landed: true,
    held: false,
    reclaimed: false,
  },
  {
    segmentIndex: 1,
    byteLength: 2_097_152,
    localSha256: SHA_B,
    landedSha256: null,
    fileAckReceived: false,
    landed: false,
    held: false,
    reclaimed: false,
  },
];

describe("RecordLiveVideoPanel", () => {
  afterEach(() => {
    window.localStorage.clear();
    resetLiveVideoBridge();
    vi.unstubAllGlobals();
  });

  it("shows a peer's live camera in their tile, never the local person's", async () => {
    const remote = { id: "remote-cam" } as MediaStream;
    const { container } = render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        localParticipantId="peer-1"
        preflightInput={null}
        prefersReducedMotion={true}
      />,
    );
    expect(container.querySelector(".record-live-tile-video")).toBeNull();
    act(() => {
      setRemoteLiveVideo("peer-2", remote);
      setRemoteLiveVideo("peer-1", { id: "own" } as MediaStream);
    });
    const videos = container.querySelectorAll<HTMLVideoElement>(
      ".record-live-tile-video",
    );
    expect(videos).toHaveLength(1);
    expect(videos[0]?.srcObject).toBe(remote);
    expect(videos[0]?.muted).toBe(true);
    expect(screen.getByLabelText("Participant 2's camera")).toBeTruthy();
    act(() => setRemoteLiveVideo("peer-2", null));
    expect(container.querySelector(".record-live-tile-video")).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("reports what the local camera may send, and nothing once audio only", async () => {
    const onLocalSendCaps = vi.fn();
    render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        localParticipantId="peer-1"
        preflightInput={null}
        storageKeyScope="room-send-caps"
        onLocalSendCaps={onLocalSendCaps}
      />,
    );
    expect(onLocalSendCaps).toHaveBeenLastCalledWith({
      maxBitrateBps: 500_000,
      maxFramerate: 15,
      maxHeight: 360,
    });
    const calls = onLocalSendCaps.mock.calls.length;
    await userEvent.click(screen.getByRole("radio", { name: "Audio only" }));
    expect(onLocalSendCaps).toHaveBeenLastCalledWith(null);
    expect(onLocalSendCaps.mock.calls.length).toBe(calls + 1);
  });

  it("renders null when PODCAST_VIDEO or room video capability is off", () => {
    const { container: flagOff } = render(
      <RecordLiveVideoPanel
        videoEnabled={false}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        preflightInput={PREFLIGHT_LOW_STORAGE}
      />,
    );
    expect(flagOff.firstChild).toBeNull();

    const { container: capOff } = render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={false}
        participants={makeParticipants(2)}
        preflightInput={PREFLIGHT_LOW_STORAGE}
      />,
    );
    expect(capOff.firstChild).toBeNull();
  });

  it("shows all 10 cameras through the media server, 4 across", () => {
    render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(10)}
        topology="sfu"
        preflightInput={null}
        storageKeyScope="room-panel-sfu"
      />,
    );
    const grid = screen.getByRole("region", { name: "Room participant tiles" });
    expect(grid.getAttribute("data-columns")).toBe("4");
    expect(screen.queryByText("Room video limit")).toBeNull();
  });

  it("a phone shows the last speakers' cameras, and the rest by name (#6557)", () => {
    stubViewportShell("phone", { handheld: true });
    render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(8)}
        localParticipantId="peer-1"
        topology="sfu"
        preflightInput={null}
        storageKeyScope="room-panel-sfu-phone"
      />,
    );
    // Its own camera and the first four others, in grid order.
    const grid = screen.getByRole("region", { name: "Room participant tiles" });
    expect(screen.getAllByText("Shown when they speak")).toHaveLength(3);
    expect(grid.getAttribute("data-columns")).toBe("3");
    const wants = getLiveVideoWants();
    expect(wants && Object.fromEntries(wants)).toEqual({
      "peer-2": "full",
      "peer-3": "full",
      "peer-4": "full",
      "peer-5": "full",
      "peer-6": "off",
      "peer-7": "off",
      "peer-8": "off",
    });
  });

  it("a mesh room asks nothing of the media server", () => {
    render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(3)}
        localParticipantId="peer-1"
        preflightInput={null}
      />,
    );
    expect(getLiveVideoWants()).toBeNull();
  });

  it("renders 4:3 tiles up to cap, preflight notices, keeper backlog, and passes axe", async () => {
    const { container } = render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(6)}
        prefersReducedMotion={true}
        preflightInput={PREFLIGHT_LOW_STORAGE}
        keeperSegments={KEEPER_SEGMENTS}
        cameraPermissionState="denied"
        unsupportedCodec={true}
        storageKeyScope="room-panel-1"
      />,
    );

    expect(screen.getByText("Live room video")).toBeTruthy();
    expect(screen.getByText("360p15")).toBeTruthy();
    expect(screen.getByText("192 kbps audio reserved")).toBeTruthy();
    expect(screen.getByText("Guest")).toBeTruthy();
    expect(screen.getAllByText("Room video limit")).toHaveLength(2);
    expect(
      screen.getByText(
        "Camera permission is blocked; audio recording continues unaffected.",
      ),
    ).toBeTruthy();
    expect(
      screen.getByText(
        "Device video codec is unsupported; audio recording continues unaffected.",
      ),
    ).toBeTruthy();
    expect(screen.getByText("On this device")).toBeTruthy();
    expect(
      screen.getByText(
        /3\.0 MiB on device · 2\.0 MiB pending upload · 1 landed · 1 reclaimable/,
      ),
    ).toBeTruthy();
    expect(container.querySelector(".record-live-tile--pulse")).toBeNull();

    await expectNoA11yViolations(container);
  });

  it("toggles local Audio only mode and persists per scope without blocking fallback", async () => {
    const user = userEvent.setup();
    render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        preflightInput={PREFLIGHT_LOW_STORAGE}
        cameraPermissionState="denied"
        storageKeyScope="room-panel-toggle"
      />,
    );

    const audioOnlyRadio = screen.getByRole("radio", { name: "Audio only" });
    expect(audioOnlyRadio.getAttribute("aria-checked")).toBe("false");

    // The room sees the camera go, so passing over the choice must not switch it.
    screen.getByRole("radio", { name: "Camera on" }).focus();
    await user.keyboard("{ArrowRight}");
    expect(audioOnlyRadio).toHaveFocus();
    expect(audioOnlyRadio.getAttribute("aria-checked")).toBe("false");

    await user.keyboard(" ");

    expect(audioOnlyRadio.getAttribute("aria-checked")).toBe("true");
    expect(screen.getByText("Camera off")).toBeTruthy();
    expect(
      window.localStorage.getItem(
        "sharecut:record-live-video-mode:room-panel-toggle",
      ),
    ).toBe("audio_only");
  });

  it("renders localCamera preview binding, camera selector, denied error, and browserKeeper K3/headroom/pacing state cleanly", async () => {
    const user = userEvent.setup();
    const fakeStream = { getTracks: () => [] } as unknown as MediaStream;
    const onSelectDevice = vi.fn();
    const onStopCamera = vi.fn();
    const onRequestPersist = vi.fn();

    const capabilities = detectVideoKeeperCapabilities({
      cameraGranted: true,
      workerHasMediaStreamTrackProcessor: false,
      hasVideoEncoder: true,
      supportsWebCodecsH264: true,
      mediaRecorderMp4MimeType: "video/mp4",
      opfsWritable: true,
      storageEstimate: {
        quotaBytes: 25 * 1024 * 1024 * 1024,
        usageBytes: 1024 * 1024 * 1024,
      },
    });
    const rungSelection = selectInitialVideoRung({
      capabilities,
      deviceFormFactor: "desktop",
      cameraMaxWidth: 1920,
      cameraMaxHeight: 1080,
      cameraMaxFps: 30,
    });
    const preflightReport: VideoPreflightReport = {
      capabilities,
      rungSelection,
      storage: {
        estimate: {
          quotaBytes: 25 * 1024 * 1024 * 1024,
          usageBytes: 1024 * 1024 * 1024,
        },
        maxVideoBytes: 24 * 1024 * 1024 * 1024 - AUDIO_STORAGE_RESERVE_BYTES,
        estimatedBytesNeeded: 4_500_000_000,
        lowForExpectedTake: false,
        audioReserveFits: true,
        persisted: false,
      },
      battery: { supported: true, level: 0.8, charging: false },
      signals: {
        wakeLock: true,
        pressureObserver: false,
        backgroundFetch: false,
      },
      mediaRecorderMp4MimeType: "video/mp4",
      workerHasMediaStreamTrackProcessor: false,
      hasVideoEncoder: true,
      supportsWebCodecsH264: true,
      opfsWritable: true,
    };

    const { container, unmount } = render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        headingLevel={2}
        participants={makeParticipants(2)}
        preflightInput={null}
        localCamera={{
          status: "granted",
          copy: null,
          stream: fakeStream,
          devices: [
            { deviceId: "cam-a", label: "Camera A", groupId: "g1" },
            { deviceId: "cam-b", label: "Camera B", groupId: "g2" },
          ],
          selectedDeviceId: "cam-a",
          onRequestCamera: vi.fn(),
          onStopCamera,
          onSelectDevice,
        }}
        browserKeeper={{
          preflight: preflightReport,
          tier: "K3",
          badge: "Reduced recovery",
          status: {
            phase: "recording",
            takeIndex: 0,
            load: null,
            tier: "K3",
            rung: "1080p30",
            reducedRecoveryBadge: true,
            videoStopped: false,
            segmentIndex: 0,
            durableLenBytes: 0,
            totalDurableBytes: 0,
            pendingBytes: 0,
            pausedReason: "high_priority_active",
            wakeLockHeld: true,
            storagePersisted: false,
            notices: [
              {
                code: "k3_reduced_recovery",
                message: "Browser video recovery is reduced to ~4s segments.",
              },
            ],
          },
          pacerSnapshot: null,
          audioUploadActive: true,
          error: null,
          onRequestPersist,
        }}
      />,
    );

    const videoEl = screen.getByLabelText(
      "Local camera preview",
    ) as HTMLVideoElement;
    expect(videoEl.srcObject).toBe(fakeStream);
    expect(screen.getByText("Camera ready")).toBeTruthy();
    expect(screen.getByText("Reduced recovery")).toBeTruthy();
    expect(screen.getByText("Screen awake")).toBeTruthy();
    expect(screen.getByText("Audio upload priority")).toBeTruthy();
    expect(
      screen.getByText("An hour of video needs about 4.5 GB on this device."),
    ).toBeTruthy();
    expect(
      screen.getByText("Capturing 1080p30 · 0 B on this device · 0 sealed"),
    ).toBeTruthy();
    expect(
      screen.getByText("Browser video recovery is reduced to ~4s segments."),
    ).toBeTruthy();

    await user.selectOptions(screen.getByLabelText("Camera"), "cam-b");
    expect(onSelectDevice).toHaveBeenCalledWith("cam-b");

    await user.click(screen.getByRole("button", { name: "Keep storage" }));
    expect(onRequestPersist).toHaveBeenCalledTimes(1);

    await expectNoA11yViolations(container);

    unmount();
    expect(videoEl.srcObject).toBeNull();
  });

  it("does not call memory-held video saved", () => {
    render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        preflightInput={null}
        browserKeeper={{
          preflight: null,
          tier: "K2",
          badge: null,
          storageMode: "memory",
          status: {
            phase: "stopped",
            takeIndex: 0,
            load: null,
            tier: "K2",
            rung: "720p30",
            reducedRecoveryBadge: false,
            videoStopped: false,
            segmentIndex: 1,
            durableLenBytes: 0,
            totalDurableBytes: 2_097_152,
            pendingBytes: 0,
            pausedReason: null,
            wakeLockHeld: false,
            storagePersisted: true,
            notices: [],
          },
          pacerSnapshot: null,
          audioUploadActive: false,
          error: null,
        }}
      />,
    );

    expect(screen.getByText(/2\.0 MiB/)).toBeTruthy();
    expect(screen.queryByText(/MiB on this device/)).toBeNull();
  });

  it("does not title a memory-held backlog as saved on this device", () => {
    render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        preflightInput={null}
        keeperSegments={[]}
        browserKeeper={{
          preflight: null,
          tier: "K2",
          badge: null,
          storageMode: "memory",
          status: {
            phase: "stopped",
            takeIndex: 0,
            load: null,
            tier: "K2",
            rung: "1080p30",
            reducedRecoveryBadge: false,
            videoStopped: false,
            segmentIndex: 1,
            durableLenBytes: 0,
            totalDurableBytes: 1_048_576,
            pendingBytes: 0,
            pausedReason: null,
            wakeLockHeld: false,
            storagePersisted: false,
            notices: [],
          },
          pacerSnapshot: null,
          audioUploadActive: false,
          error: null,
        }}
      />,
    );

    expect(
      screen.getByRole("region", { name: "Held on this page only" }),
    ).toBeTruthy();
    expect(screen.queryByText("On this device")).toBeNull();
    expect(screen.queryByText(/on device/)).toBeNull();
  });

  it("renders durable bytes saved and sealed segments count in active and stopped keeper states", async () => {
    const { container, rerender } = render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        preflightInput={null}
        browserKeeper={{
          preflight: null,
          tier: "K2",
          badge: null,
          status: {
            phase: "recording",
            takeIndex: 0,
            load: null,
            tier: "K2",
            rung: "4k30",
            reducedRecoveryBadge: false,
            videoStopped: false,
            segmentIndex: 1,
            durableLenBytes: 0,
            totalDurableBytes: 2_097_152,
            pendingBytes: 0,
            pausedReason: null,
            wakeLockHeld: true,
            storagePersisted: true,
            notices: [],
          },
          pacerSnapshot: null,
          audioUploadActive: false,
          error: null,
        }}
      />,
    );

    expect(
      screen.getByText("Capturing 4k30 · 2.0 MiB on this device · 1 sealed"),
    ).toBeTruthy();
    await expectNoA11yViolations(container);

    rerender(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        preflightInput={null}
        browserKeeper={{
          preflight: null,
          tier: "K2",
          badge: null,
          status: {
            phase: "stopped",
            takeIndex: 0,
            load: null,
            tier: "K2",
            rung: "720p30",
            reducedRecoveryBadge: false,
            videoStopped: false,
            segmentIndex: 2,
            durableLenBytes: 0,
            totalDurableBytes: 1_572_864,
            pendingBytes: 0,
            pausedReason: null,
            wakeLockHeld: false,
            storagePersisted: true,
            notices: [],
          },
          pacerSnapshot: null,
          audioUploadActive: false,
          error: null,
        }}
      />,
    );

    expect(
      screen.getByText("Captured 720p30 · 1.5 MiB on this device · 2 sealed"),
    ).toBeTruthy();
    await expectNoA11yViolations(container);

    rerender(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        preflightInput={null}
        browserKeeper={{
          preflight: null,
          tier: "K4",
          badge: null,
          status: {
            phase: "recording",
            takeIndex: 0,
            load: null,
            tier: "K4",
            rung: "audio-only",
            reducedRecoveryBadge: false,
            videoStopped: true,
            segmentIndex: 0,
            durableLenBytes: 0,
            totalDurableBytes: 0,
            pendingBytes: 0,
            pausedReason: null,
            wakeLockHeld: false,
            storagePersisted: false,
            notices: [],
          },
          pacerSnapshot: null,
          audioUploadActive: false,
          error: null,
        }}
      />,
    );

    expect(screen.queryByText(/Capturing audio-only/i)).toBeNull();
  });

  it("renders durable backup pill, held video, and an accessible retry action", async () => {
    const user = userEvent.setup();
    const onRetryUploads = vi.fn();

    const { container } = render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        preflightInput={null}
        browserKeeper={{
          preflight: null,
          tier: "K2",
          badge: null,
          status: {
            phase: "stopped",
            takeIndex: 0,
            load: null,
            tier: "K2",
            rung: "1080p30",
            reducedRecoveryBadge: false,
            videoStopped: false,
            segmentIndex: 2,
            durableLenBytes: 0,
            totalDurableBytes: 1_048_576,
            pendingBytes: 0,
            pausedReason: null,
            wakeLockHeld: false,
            storagePersisted: true,
            notices: [],
          },
          storageMode: "opfs",
          pacerSnapshot: null,
          sendSummary: {
            ...NO_VIDEO_SEND,
            phase: "held",
            reason: "other",
            unsentCount: 1,
          },
          audioUploadActive: false,
          error: null,
          onRetryUploads,
        }}
      />,
    );

    expect(screen.getByText("Durable backup")).toBeTruthy();
    expect(screen.getByText(/Some video hasn't been sent yet/)).toBeTruthy();

    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(onRetryUploads).toHaveBeenCalledTimes(1);
    await expectNoA11yViolations(container);
  });

  it("keeps the held video line out of live regions when the dock says it", () => {
    const panel = (quietSend: boolean) => (
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        preflightInput={null}
        browserKeeper={{
          preflight: null,
          tier: "K2",
          badge: null,
          status: null,
          storageMode: "opfs",
          pacerSnapshot: null,
          sendSummary: { ...NO_VIDEO_SEND, phase: "held", reason: "other" },
          quietSend,
          audioUploadActive: false,
          error: null,
        }}
      />
    );
    const line = () => screen.getByText(/Some video hasn't been sent yet/);
    const { rerender } = render(panel(false));
    expect(line().closest("[role=status]")).not.toBeNull();

    rerender(panel(true));
    expect(line().closest("[role=status]")).toBeNull();
  });

  it("reports effective live video mode via onEffectiveModeChange across toggles and host audio-only lock", async () => {
    const user = userEvent.setup();
    const modes: string[] = [];
    const { rerender } = render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        preflightInput={null}
        storageKeyScope="panel-mode-cb"
        onEffectiveModeChange={(mode) => modes.push(mode)}
      />,
    );

    expect(modes.at(-1)).toBe("camera_on");

    await user.click(screen.getByRole("radio", { name: "Audio only" }));
    expect(modes.at(-1)).toBe("audio_only");

    await user.click(screen.getByRole("radio", { name: "Camera on" }));
    expect(modes.at(-1)).toBe("camera_on");

    rerender(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        preflightInput={null}
        audioPriorityOnlyOverride={true}
        storageKeyScope="panel-mode-cb"
        onEffectiveModeChange={(mode) => modes.push(mode)}
      />,
    );
    expect(modes.at(-1)).toBe("audio_only");
  });

  it("disables Enable camera when host enforces audio-priority mode and marks preflight capacity status", async () => {
    const user = userEvent.setup();
    const onRequestCamera = vi.fn();

    const { container, rerender } = render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        preflightInput={null}
        audioPriorityOnlyOverride={true}
        localCamera={{
          status: "idle",
          copy: null,
          stream: null,
          devices: [],
          selectedDeviceId: "",
          onRequestCamera,
          onStopCamera: vi.fn(),
        }}
        browserKeeper={{
          preflight: null,
          preflighting: true,
          tier: null,
          badge: null,
          status: null,
          pacerSnapshot: null,
          audioUploadActive: false,
          error: null,
        }}
      />,
    );

    const enableBtn = screen.getByRole("button", { name: "Enable camera" });
    expect(enableBtn).toBeGated();
    expect(enableBtn.getAttribute("data-tip")).toBe(
      "Host enforced audio-priority mode.",
    );
    await user.click(enableBtn);
    expect(onRequestCamera).not.toHaveBeenCalled();

    const preflightStatus = screen.getByText("Checking device video capacity…");
    expect(preflightStatus.getAttribute("role")).toBe("status");
    await expectNoA11yViolations(container);

    // Prompting status keeps priority over audio-only lock reason.
    rerender(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        preflightInput={null}
        audioPriorityOnlyOverride={true}
        localCamera={{
          status: "prompting",
          copy: "Waiting for camera permission.",
          stream: null,
          devices: [],
          selectedDeviceId: "",
          onRequestCamera,
          onStopCamera: vi.fn(),
        }}
      />,
    );
    const promptingBtn = screen.getByRole("button", {
      name: "Requesting camera…",
    });
    expect(promptingBtn).toBeGated();
    expect(promptingBtn.getAttribute("data-tip")).toBe(
      "Waiting for browser camera permission.",
    );
  });

  it("hides camera preview and shows Camera paused in Audio-only mode, then resumes cleanly on Camera on", async () => {
    const user = userEvent.setup();
    const fakeStream = { getTracks: () => [] } as unknown as MediaStream;
    const onStopCamera = vi.fn();

    const { container, rerender } = render(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        preflightInput={null}
        storageKeyScope="panel-preview-toggle"
        localCamera={{
          status: "granted",
          copy: null,
          stream: fakeStream,
          devices: [],
          selectedDeviceId: "",
          onRequestCamera: vi.fn(),
          onStopCamera,
        }}
      />,
    );

    const initialVideo = screen.getByLabelText(
      "Local camera preview",
    ) as HTMLVideoElement;
    expect(initialVideo.srcObject).toBe(fakeStream);
    expect(screen.getByText("Camera ready")).toBeTruthy();

    await user.click(screen.getByRole("radio", { name: "Audio only" }));

    expect(screen.queryByLabelText("Local camera preview")).toBeNull();
    expect(screen.queryByText("Camera ready")).toBeNull();
    expect(screen.getByText("Camera paused")).toBeTruthy();
    const pausedNotice = screen.getByText(
      "Audio-only mode — camera preview paused.",
    );
    expect(pausedNotice.getAttribute("role")).toBe("status");
    const turnOffBtn = screen.getByRole("button", { name: "Turn off camera" });
    expect(turnOffBtn).toBeEnabled();
    await expectNoA11yViolations(container);

    // Switch back to Camera on -> video preview remounts and re-binds srcObject.
    await user.click(screen.getByRole("radio", { name: "Camera on" }));
    const resumedVideo = screen.getByLabelText(
      "Local camera preview",
    ) as HTMLVideoElement;
    expect(resumedVideo.srcObject).toBe(fakeStream);
    expect(screen.getByText("Camera ready")).toBeTruthy();
    expect(
      screen.queryByText("Audio-only mode — camera preview paused."),
    ).toBeNull();
    await expectNoA11yViolations(container);

    // Host audio-priority lock also hides preview while keeping Turn off camera active.
    rerender(
      <RecordLiveVideoPanel
        videoEnabled={true}
        roomCapabilityVideo={true}
        participants={makeParticipants(2)}
        preflightInput={null}
        audioPriorityOnlyOverride={true}
        storageKeyScope="panel-preview-toggle"
        localCamera={{
          status: "granted",
          copy: null,
          stream: fakeStream,
          devices: [],
          selectedDeviceId: "",
          onRequestCamera: vi.fn(),
          onStopCamera,
        }}
      />,
    );
    expect(screen.queryByLabelText("Local camera preview")).toBeNull();
    expect(screen.getByText("Camera paused")).toBeTruthy();
    await user.click(screen.getByRole("button", { name: "Turn off camera" }));
    expect(onStopCamera).toHaveBeenCalledTimes(1);
    await expectNoA11yViolations(container);
  });

  it.each(["some", "none"] as const)(
    "does not say captured video is on this device with %s of it kept",
    (deviceCopy) => {
      render(
        <RecordLiveVideoPanel
          videoEnabled={true}
          roomCapabilityVideo={true}
          participants={makeParticipants(2)}
          preflightInput={null}
          browserKeeper={{
            preflight: null,
            tier: "K2",
            badge: null,
            status: {
              phase: "stopped",
              takeIndex: 0,
              load: null,
              tier: "K2",
              rung: "720p30",
              reducedRecoveryBadge: false,
              videoStopped: false,
              segmentIndex: 2,
              durableLenBytes: 0,
              totalDurableBytes: 1_572_864,
              pendingBytes: 0,
              pausedReason: null,
              wakeLockHeld: false,
              storagePersisted: true,
              notices: [],
            },
            sendSummary: { ...NO_VIDEO_SEND, phase: "sent", deviceCopy },
            pacerSnapshot: null,
            audioUploadActive: false,
            error: null,
          }}
        />,
      );
      expect(
        screen.getByText("Captured 720p30 · 1.5 MiB · 2 sealed"),
      ).toBeTruthy();
    },
  );
});
