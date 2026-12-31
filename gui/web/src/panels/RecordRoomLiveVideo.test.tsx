import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import {
  type BrowserVideoCaptureFactories,
  type CameraPermissionsNavigator,
  cameraVideoConstraints,
  createCrashableVideoStorage,
  createVideoOpfsWriter,
  type MediaRecorderEventLike,
  type MediaRecorderLike,
  type RecordSnapshot,
  type VideoPreflightBrowserAdapter,
  type VideoSegmentUploadHandler,
  type VideoSendSummary,
} from "../record";
import { concatBytes } from "../record/keeper/fmp4";
import {
  getLocalLiveVideo,
  resetLiveVideoBridge,
} from "../record/monitor/liveVideoBridge";
import type { TakeState } from "../record/types";
import {
  type UploadSource,
  VideoUploadFaultError,
} from "../record/upload/videoSegmentUpload";
import { expectNoA11yViolations } from "../test/a11y";
import { createFakeSyncOpfs } from "../test/fakeSyncOpfs";
import { fmp4Fragment, fmp4Init } from "../test/fmp4Boxes";
import { statusRow, testUploader, videoSource } from "../test/videoSend";
import { RecordRoomLiveVideo } from "./RecordRoomLiveVideo";

const recordingBytes = concatBytes(
  fmp4Init(),
  fmp4Fragment({ startSec: 0, durationSec: 2 }),
);

function blobOf(bytes: Uint8Array) {
  return { size: bytes.length, arrayBuffer: async () => bytes.slice().buffer };
}

const GIB = 1024 * 1024 * 1024;

function makeSnapshot(overrides: Partial<RecordSnapshot> = {}): RecordSnapshot {
  return {
    session_id: "room-preflight-1",
    state: "lobby",
    take_index: 0,
    recording_ms: 0,
    start_blockers: [],
    caps: { recorded: 4, producers: 2 },
    capabilities: ["join", "monitor", "comment", "video"],
    video_enabled: true,
    participants: [
      {
        participant_id: "p_host",
        role: "host",
        display_name: "Host",
        connected: true,
        consented: true,
        muted: false,
        headphones_ack: true,
      },
      {
        participant_id: "p_g1",
        role: "guest",
        display_name: "Ava",
        connected: true,
        consented: true,
        muted: false,
        headphones_ack: true,
      },
    ],
    ...overrides,
  };
}

function makeFakeStream(deviceId = "cam-front") {
  const track = {
    stop: vi.fn(),
    getSettings: () => ({ deviceId }),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  };
  const stream = {
    getTracks: () => [track],
    getVideoTracks: () => [track],
  } as unknown as MediaStream;
  return { stream, track };
}

function makePreflightAdapter(
  overrides: Partial<VideoPreflightBrowserAdapter> = {},
): VideoPreflightBrowserAdapter {
  return {
    isNativeApp: () => false,
    probeWorkerMediaStreamTrackProcessor: vi.fn(async () => true),
    hasVideoEncoder: () => true,
    supportsWebCodecsH264: async () => true,
    isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
    probeOpfsWritable: vi.fn(async () => true),
    estimateStorage: vi.fn(async () => ({ quota: 25 * GIB, usage: GIB })),
    persistStorage: vi.fn(async () => true),
    getBattery: vi.fn(async () => ({ level: 0.9, charging: false })),
    hasWakeLock: () => true,
    hasPressureObserver: () => true,
    hasBackgroundFetch: () => false,
    wakeLock: {
      request: vi.fn(async () => ({ released: false, release: vi.fn() })),
    },
    ...overrides,
  };
}

describe("RecordRoomLiveVideo", () => {
  it("renders null and performs zero camera or preflight browser calls when gated off", () => {
    const query = vi.fn();
    const getUserMedia = vi.fn();
    const enumerateDevices = vi.fn();
    const cameraNavigator: CameraPermissionsNavigator = {
      permissions: { query },
      mediaDevices: { getUserMedia, enumerateDevices },
    };
    const preflightAdapter = makePreflightAdapter();

    const { container: noFlag } = render(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot()}
        localParticipantId="p_g1"
        videoEnabled={false}
        cameraNavigator={cameraNavigator}
        preflightAdapter={preflightAdapter}
      />,
    );
    expect(noFlag.firstChild).toBeNull();

    const { container: noCap } = render(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({ capabilities: ["join", "monitor"] })}
        localParticipantId="p_g1"
        videoEnabled={true}
        bootstrapCapabilities={["join", "monitor"]}
        cameraNavigator={cameraNavigator}
        preflightAdapter={preflightAdapter}
      />,
    );
    expect(noCap.firstChild).toBeNull();

    expect(query).not.toHaveBeenCalled();
    expect(getUserMedia).not.toHaveBeenCalled();
    expect(enumerateDevices).not.toHaveBeenCalled();
    expect(
      preflightAdapter.probeWorkerMediaStreamTrackProcessor,
    ).not.toHaveBeenCalled();
    expect(preflightAdapter.estimateStorage).not.toHaveBeenCalled();
    expect(preflightAdapter.persistStorage).not.toHaveBeenCalled();
    expect(preflightAdapter.getBattery).not.toHaveBeenCalled();
    expect(preflightAdapter.wakeLock?.request).not.toHaveBeenCalled();
  });

  it("stays deny-by-default on mount, binds srcObject on Enable camera, switches cameras, and cleans up on Turn off camera", async () => {
    const user = userEvent.setup();
    const front = makeFakeStream("cam-front");
    const back = makeFakeStream("cam-back");
    const getUserMedia = vi
      .fn()
      .mockResolvedValueOnce(front.stream)
      .mockResolvedValueOnce(back.stream);
    const enumerateDevices = vi.fn(async () => [
      {
        kind: "videoinput",
        deviceId: "cam-front",
        label: "Front Camera",
        groupId: "g1",
      } as MediaDeviceInfo,
      {
        kind: "videoinput",
        deviceId: "cam-back",
        label: "Back Camera",
        groupId: "g2",
      } as MediaDeviceInfo,
    ]);

    const preflightAdapter = makePreflightAdapter();
    const idleFactories: BrowserVideoCaptureFactories = {
      createMediaRecorder: () => {
        const rec = {
          state: "inactive",
          ondataavailable: null,
          onerror: null,
          onstop: null as (() => void) | null,
          start: () => {
            rec.state = "recording";
          },
          stop: () => {
            rec.state = "inactive";
            rec.onstop?.();
          },
        };
        return rec;
      },
    };

    const { container, unmount } = render(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({ state: "recording" })}
        localParticipantId="p_g1"
        videoEnabled={true}
        headingLevel={2}
        cameraNavigator={{
          mediaDevices: { getUserMedia, enumerateDevices },
        }}
        preflightAdapter={preflightAdapter}
        captureFactories={idleFactories}
      />,
    );

    const enableBtn = await screen.findByRole("button", {
      name: "Enable camera",
    });
    expect(getUserMedia).not.toHaveBeenCalled();
    expect(screen.queryByLabelText("Local camera preview")).toBeNull();
    expect(await screen.findByText("Reduced recovery")).toBeTruthy();
    expect(screen.getByText(/An hour of video needs about/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "Keep storage" })).toBeTruthy();

    await user.click(enableBtn);

    const preview = (await screen.findByLabelText(
      "Local camera preview",
    )) as HTMLVideoElement;
    expect(preview.srcObject).toBe(front.stream);
    expect(getUserMedia).toHaveBeenCalledWith(cameraVideoConstraints());
    expect(await screen.findByText("Screen awake")).toBeTruthy();

    await expectNoA11yViolations(container);

    const select = await screen.findByLabelText("Camera");
    await user.selectOptions(select, "cam-back");

    await waitFor(() => {
      expect(preview.srcObject).toBe(back.stream);
    });
    expect(front.track.stop).toHaveBeenCalledTimes(1);
    expect(getUserMedia).toHaveBeenNthCalledWith(
      2,
      cameraVideoConstraints("cam-back"),
    );

    await user.click(screen.getByRole("button", { name: "Turn off camera" }));
    expect(back.track.stop).toHaveBeenCalledTimes(1);
    expect(preview.srcObject).toBeNull();
    expect(screen.queryByLabelText("Local camera preview")).toBeNull();
    unmount();
  });

  it("surfaces K3 Reduced recovery badge, Keep storage action, and camera denial copy cleanly with axe passing at headingLevel=3", async () => {
    const user = userEvent.setup();
    const k3Stream = makeFakeStream("cam-1");
    const getUserMedia = vi
      .fn()
      .mockRejectedValueOnce(new DOMException("denied", "NotAllowedError"))
      .mockResolvedValueOnce(k3Stream.stream);
    const persistStorage = vi.fn(async () => true);

    const { container } = render(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot()}
        localParticipantId="p_host"
        videoEnabled={true}
        headingLevel={3}
        cameraNavigator={{
          mediaDevices: {
            getUserMedia,
            enumerateDevices: async () => [],
          },
        }}
        preflightAdapter={makePreflightAdapter({
          probeWorkerMediaStreamTrackProcessor: async () => false,
          persistStorage,
        })}
      />,
    );

    // K3 Reduced recovery and Keep storage are visible before clicking Enable camera.
    expect(await screen.findByText("Reduced recovery")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Keep storage" })).toBeTruthy();

    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    const deniedEl = await screen.findByText(/Camera access is blocked\./);
    expect(deniedEl.getAttribute("role")).toBe("status");

    await user.click(screen.getByRole("button", { name: "Enable camera" }));
    expect(await screen.findByText("Reduced recovery")).toBeTruthy();

    await user.click(
      await screen.findByRole("button", { name: "Keep storage" }),
    );
    expect(persistStorage).toHaveBeenCalledTimes(1);
    expect(await screen.findByText("Storage kept")).toBeTruthy();

    await expectNoA11yViolations(container);
  });

  it("wires live MediaStream through K3 capture into OPFS writer, switches cameras mid-take cleanly, and surfaces durable telemetry + audio priority + phone form factor", async () => {
    const user = userEvent.setup();
    const front = makeFakeStream("cam-front");
    const back = makeFakeStream("cam-back");
    const getUserMedia = vi
      .fn()
      .mockResolvedValueOnce(front.stream)
      .mockResolvedValueOnce(back.stream);
    const enumerateDevices = vi.fn(async () => [
      {
        kind: "videoinput",
        deviceId: "cam-front",
        label: "Front Camera",
        groupId: "g1",
      } as MediaDeviceInfo,
      {
        kind: "videoinput",
        deviceId: "cam-back",
        label: "Back Camera",
        groupId: "g2",
      } as MediaDeviceInfo,
    ]);

    const storage = createCrashableVideoStorage();
    const writer = createVideoOpfsWriter(storage);
    const startedStreams: unknown[] = [];
    const stoppedStreams: unknown[] = [];
    const recorders: {
      stream: unknown;
      state: string;
      ondataavailable: ((ev: MediaRecorderEventLike) => void) | null;
      onerror: ((ev: unknown) => void) | null;
      onstop: (() => void) | null;
      start(): void;
      stop(): void;
    }[] = [];

    const header = fmp4Init();
    const frontHead = fmp4Fragment({ startSec: 0, durationSec: 2, fill: 1 });
    const frontTail = fmp4Fragment({ startSec: 2, durationSec: 2, fill: 2 });
    const backHead = fmp4Fragment({ startSec: 0, durationSec: 2, fill: 3 });
    const backTail = fmp4Fragment({ startSec: 2, durationSec: 2, fill: 4 });
    const front0 = concatBytes(header, frontHead);
    const segment0 = concatBytes(front0, frontTail);
    const back1 = concatBytes(header, backHead);
    const segment1 = concatBytes(back1, backTail);
    const saved = (bytes: number, sealed: number, verb = "Capturing") =>
      new RegExp(
        `${verb} 1080p30 · ${bytes} B on this device · ${sealed} sealed`,
      );

    const captureFactories: BrowserVideoCaptureFactories = {
      isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
      createMediaRecorder: (stream) => {
        const rec = {
          stream,
          state: "inactive",
          ondataavailable: null as
            | ((ev: MediaRecorderEventLike) => void)
            | null,
          onerror: null,
          onstop: null as (() => void) | null,
          start: () => {
            rec.state = "recording";
            startedStreams.push(stream);
          },
          stop: () => {
            if (rec.state === "inactive") return;
            rec.state = "inactive";
            const tail =
              stoppedStreams.push(stream) === 1 ? frontTail : backTail;
            rec.ondataavailable?.({ data: blobOf(tail) });
            rec.onstop?.();
          },
        };
        recorders.push(rec);
        return rec;
      },
    };

    const { container, rerender } = render(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({ state: "recording" })}
        localParticipantId="p_g1"
        videoEnabled={true}
        viewerWidth="phone"
        audioUploadActive={true}
        cameraNavigator={{
          mediaDevices: { getUserMedia, enumerateDevices },
        }}
        preflightAdapter={makePreflightAdapter({
          probeWorkerMediaStreamTrackProcessor: async () => false,
          hasVideoEncoder: () => false,
        })}
        captureFactories={captureFactories}
        videoWriter={writer}
      />,
    );

    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );

    await waitFor(() => expect(startedStreams).toEqual([front.stream]));
    expect(await screen.findByText("Audio upload priority")).toBeTruthy();
    expect(
      await screen.findByText(
        /Capturing 1080p30 · 0 B on this device · 0 sealed/,
      ),
    ).toBeTruthy();

    // Emit a live 2s K3 fragment on front camera before switching mid-take.
    recorders[0]?.ondataavailable?.({ data: blobOf(front0) });
    expect(await screen.findByText(saved(front0.length, 0))).toBeTruthy();
    expect(storage.inspectRawFile(0)).toEqual(front0);

    // Switch camera mid-take: previous capture stops before new stream starts.
    await user.selectOptions(
      await screen.findByLabelText("Camera"),
      "cam-back",
    );
    await waitFor(() => {
      expect(stoppedStreams).toEqual([front.stream]);
      expect(startedStreams).toEqual([front.stream, back.stream]);
    });

    // Emit a live chunk on back camera too so both segments preserve distinct durable bytes.
    await waitFor(() => expect(recorders.length).toBeGreaterThanOrEqual(2));
    recorders[1]?.ondataavailable?.({ data: blobOf(back1) });
    expect(
      await screen.findByText(saved(segment0.length + back1.length, 1)),
    ).toBeTruthy();

    // Stopping take drains final recorder chunk on back camera cleanly.
    rerender(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({ state: "stopped" })}
        localParticipantId="p_g1"
        videoEnabled={true}
        viewerWidth="phone"
        audioUploadActive={false}
        cameraNavigator={{
          mediaDevices: { getUserMedia, enumerateDevices },
        }}
        preflightAdapter={makePreflightAdapter({
          probeWorkerMediaStreamTrackProcessor: async () => false,
          hasVideoEncoder: () => false,
        })}
        captureFactories={captureFactories}
        videoWriter={writer}
      />,
    );

    await waitFor(() => {
      expect(stoppedStreams).toEqual([front.stream, back.stream]);
    });
    expect(
      await screen.findByText(
        saved(segment0.length + segment1.length, 2, "Captured"),
      ),
    ).toBeTruthy();
    expect(storage.inspectRawFile(0)).toEqual(segment0);
    expect(storage.inspectRawFile(1)).toEqual(segment1);

    await expectNoA11yViolations(container);
    await writer.closeAll();
  });

  it("surfaces startRecording preflight failures instead of swallowing them", async () => {
    const user = userEvent.setup();
    const cam = makeFakeStream("cam-fail");
    let failPreflight = false;
    const { rerender } = render(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({ state: "lobby" })}
        localParticipantId="p_g1"
        videoEnabled={true}
        cameraNavigator={{
          mediaDevices: {
            getUserMedia: vi.fn(async () => cam.stream),
            enumerateDevices: vi.fn(async () => [
              {
                kind: "videoinput",
                deviceId: "cam-a",
                label: "Cam A",
              } as MediaDeviceInfo,
            ]),
          },
        }}
        preflightAdapter={makePreflightAdapter({
          estimateStorage: async () => {
            if (failPreflight) {
              throw new Error("Storage probe failed");
            }
            return { quota: 500_000_000, usage: 1_000_000 };
          },
        })}
      />,
    );

    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    await screen.findByText("Camera ready");

    failPreflight = true;
    rerender(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({ state: "recording" })}
        localParticipantId="p_g1"
        videoEnabled={true}
        cameraNavigator={{
          mediaDevices: {
            getUserMedia: vi.fn(async () => cam.stream),
            enumerateDevices: vi.fn(async () => [
              {
                kind: "videoinput",
                deviceId: "cam-a",
                label: "Cam A",
              } as MediaDeviceInfo,
            ]),
          },
        }}
        preflightAdapter={makePreflightAdapter({
          estimateStorage: async () => {
            if (failPreflight) {
              throw new Error("Storage probe failed");
            }
            return { quota: 500_000_000, usage: 1_000_000 };
          },
        })}
      />,
    );

    expect(await screen.findByText("Storage probe failed")).toBeTruthy();
  });

  it("wires OPFS storageBackend and sealed-segment upload pacing with retry through RecordRoomLiveVideo", async () => {
    const user = userEvent.setup();
    const cam = makeFakeStream("cam-opfs");
    const storage = createCrashableVideoStorage();
    let failUpload = true;
    const uploadedBytes: Uint8Array[] = [];
    const startsSec: number[] = [];
    const recorders: {
      state: string;
      ondataavailable: ((ev: MediaRecorderEventLike) => void) | null;
      onerror: ((ev: unknown) => void) | null;
      onstop: (() => void) | null;
      start(): void;
      stop(): void;
    }[] = [];

    const captureFactories: BrowserVideoCaptureFactories = {
      isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
      createMediaRecorder: () => {
        const rec = {
          state: "inactive",
          ondataavailable: null as
            | ((ev: MediaRecorderEventLike) => void)
            | null,
          onerror: null,
          onstop: null as (() => void) | null,
          start: () => {
            rec.state = "recording";
          },
          stop: () => {
            if (rec.state === "inactive") return;
            rec.state = "inactive";
            rec.ondataavailable?.({
              data: blobOf(recordingBytes),
            });
            rec.onstop?.();
          },
        };
        recorders.push(rec);
        return rec;
      },
    };

    const nav: CameraPermissionsNavigator = {
      mediaDevices: {
        getUserMedia: vi.fn(async () => cam.stream),
        enumerateDevices: vi.fn(async () => [
          {
            kind: "videoinput",
            deviceId: "cam-a",
            label: "Cam A",
          } as MediaDeviceInfo,
        ]),
      },
    };

    const adapter = makePreflightAdapter({
      probeWorkerMediaStreamTrackProcessor: async () => false,
      hasVideoEncoder: () => false,
    });

    const uploadSegment: VideoSegmentUploadHandler = ({ segment, read }) => ({
      storedBytes: () => 0,
      step: async () => {
        startsSec.push(segment.startSec);
        const bytes = await read(0, recordingBytes.length);
        if (failUpload) {
          throw new Error("Segment upload error");
        }
        uploadedBytes.push(bytes);
        return "done";
      },
    });

    const { container, rerender } = render(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({ state: "recording", recording_ms: 30_000 })}
        localParticipantId="p_g1"
        videoEnabled={true}
        audioUploadActive={true}
        cameraNavigator={nav}
        preflightAdapter={adapter}
        captureFactories={captureFactories}
        storageBackend={storage}
        uploader={testUploader(uploadSegment, { wakeKey: "lease" })}
      />,
    );

    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    await waitFor(() => expect(recorders).toHaveLength(1));
    expect(await screen.findByText("Durable backup")).toBeTruthy();

    // Stop take so segment seals while audioUploadActive pauses video uploads.
    rerender(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({ state: "stopped" })}
        localParticipantId="p_g1"
        videoEnabled={true}
        audioUploadActive={true}
        cameraNavigator={nav}
        preflightAdapter={adapter}
        captureFactories={captureFactories}
        storageBackend={storage}
        uploader={testUploader(uploadSegment, { wakeKey: "lease" })}
      />,
    );

    expect(
      await screen.findByText("Your video sends after your audio."),
    ).toBeTruthy();
    expect(uploadedBytes).toHaveLength(0);

    // Clear audioUploadActive -> upload starts -> fails across retries -> retry button appears.
    rerender(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({ state: "stopped" })}
        localParticipantId="p_g1"
        videoEnabled={true}
        audioUploadActive={false}
        cameraNavigator={nav}
        preflightAdapter={adapter}
        captureFactories={captureFactories}
        storageBackend={storage}
        uploader={testUploader(uploadSegment, { wakeKey: "lease" })}
      />,
    );

    expect(
      await screen.findByRole(
        "button",
        { name: "Try again" },
        { timeout: 5000 },
      ),
    ).toBeTruthy();
    expect(screen.queryByText("Segment upload error")).toBeNull();

    failUpload = false;
    await user.click(screen.getByRole("button", { name: "Try again" }));

    expect(await screen.findByText("Your video has been sent.")).toBeTruthy();
    expect(uploadedBytes).toEqual([recordingBytes]);
    expect(Math.min(...startsSec)).toBeGreaterThanOrEqual(30);
    expect(Math.max(...startsSec)).toBeLessThan(60);
    await expectNoA11yViolations(container);
  });

  function makeConsentGateHarness(streamDeviceId = "cam-consent") {
    const cam = makeFakeStream(streamDeviceId);
    const storage = createCrashableVideoStorage();
    const recorders: {
      startCount: number;
      stopCount: number;
      state: string;
      ondataavailable: ((ev: MediaRecorderEventLike) => void) | null;
      onerror: ((ev: unknown) => void) | null;
      onstop: (() => void) | null;
      start(): void;
      stop(): void;
    }[] = [];

    const captureFactories: BrowserVideoCaptureFactories = {
      isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
      createMediaRecorder: () => {
        const rec = {
          startCount: 0,
          stopCount: 0,
          state: "inactive",
          ondataavailable: null as
            | ((ev: MediaRecorderEventLike) => void)
            | null,
          onerror: null,
          onstop: null as (() => void) | null,
          start: () => {
            rec.state = "recording";
            rec.startCount += 1;
          },
          stop: () => {
            if (rec.state === "inactive") return;
            rec.state = "inactive";
            rec.stopCount += 1;
            rec.ondataavailable?.({
              data: blobOf(recordingBytes),
            });
            rec.onstop?.();
          },
        };
        recorders.push(rec);
        return rec;
      },
    };

    const nav: CameraPermissionsNavigator = {
      mediaDevices: {
        getUserMedia: vi.fn(async () => cam.stream),
        enumerateDevices: vi.fn(async () => [
          {
            kind: "videoinput",
            deviceId: streamDeviceId,
            label: "Cam Consent",
          } as MediaDeviceInfo,
        ]),
      },
    };

    const adapter = makePreflightAdapter({
      probeWorkerMediaStreamTrackProcessor: async () => false,
      hasVideoEncoder: () => false,
    });

    return { storage, recorders, captureFactories, nav, adapter };
  }

  it("blocks video keeper recording for unconsented/declined guests and producers, while allowing consented guests and hosts", async () => {
    const user = userEvent.setup();
    window.localStorage.clear();

    const envPending = makeConsentGateHarness("cam-pending");
    const { unmount: unmountPending } = render(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({
          session_id: "room-consent-pending",
          state: "recording",
          participants: [
            {
              participant_id: "p_host",
              role: "host",
              display_name: "Host",
              connected: true,
              consented: true,
              muted: false,
              headphones_ack: true,
            },
            {
              participant_id: "p_g1",
              role: "guest",
              display_name: "Pending Guest",
              connected: true,
              consented: null,
              muted: false,
              headphones_ack: true,
            },
          ],
        })}
        localParticipantId="p_g1"
        videoEnabled={true}
        cameraNavigator={envPending.nav}
        preflightAdapter={envPending.adapter}
        captureFactories={envPending.captureFactories}
        storageBackend={envPending.storage}
      />,
    );
    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    expect(await screen.findByText("Camera ready")).toBeTruthy();
    expect(envPending.recorders).toHaveLength(0);
    unmountPending();

    const envDeclined = makeConsentGateHarness("cam-declined");
    const { unmount: unmountDeclined } = render(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({
          session_id: "room-consent-declined",
          state: "recording",
          participants: [
            {
              participant_id: "p_host",
              role: "host",
              display_name: "Host",
              connected: true,
              consented: true,
              muted: false,
              headphones_ack: true,
            },
            {
              participant_id: "p_g1",
              role: "guest",
              display_name: "Declined Guest",
              connected: true,
              consented: false,
              muted: false,
              headphones_ack: true,
            },
          ],
        })}
        localParticipantId="p_g1"
        videoEnabled={true}
        cameraNavigator={envDeclined.nav}
        preflightAdapter={envDeclined.adapter}
        captureFactories={envDeclined.captureFactories}
        storageBackend={envDeclined.storage}
      />,
    );
    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    expect(await screen.findByText("Camera ready")).toBeTruthy();
    expect(envDeclined.recorders).toHaveLength(0);
    unmountDeclined();

    const envProducer = makeConsentGateHarness("cam-producer");
    const { unmount: unmountProducer } = render(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({
          session_id: "room-consent-producer",
          state: "recording",
          participants: [
            {
              participant_id: "p_host",
              role: "host",
              display_name: "Host",
              connected: true,
              consented: true,
              muted: false,
              headphones_ack: true,
            },
            {
              participant_id: "p_prod",
              role: "producer",
              display_name: "Producer",
              connected: true,
              consented: true,
              muted: false,
              headphones_ack: true,
            },
          ],
        })}
        localParticipantId="p_prod"
        videoEnabled={true}
        cameraNavigator={envProducer.nav}
        preflightAdapter={envProducer.adapter}
        captureFactories={envProducer.captureFactories}
        storageBackend={envProducer.storage}
      />,
    );
    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    expect(await screen.findByText("Camera ready")).toBeTruthy();
    expect(envProducer.recorders).toHaveLength(0);
    unmountProducer();

    // Consented host (even when consented is null per hostRecording parity) records normally.
    const envHost = makeConsentGateHarness("cam-host");
    const { unmount: unmountHost } = render(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({
          session_id: "room-consent-host",
          state: "recording",
          participants: [
            {
              participant_id: "p_host",
              role: "host",
              display_name: "Host",
              connected: true,
              consented: null,
              muted: false,
              headphones_ack: true,
            },
          ],
        })}
        localParticipantId="p_host"
        videoEnabled={true}
        cameraNavigator={envHost.nav}
        preflightAdapter={envHost.adapter}
        captureFactories={envHost.captureFactories}
        storageBackend={envHost.storage}
      />,
    );
    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    await waitFor(() => expect(envHost.recorders).toHaveLength(1));
    expect(envHost.recorders[0]?.state).toBe("recording");
    unmountHost();
  });

  it("stops an active video keeper take on Audio only, resumes on Camera on, and never starts on reload when audio_only is stored", async () => {
    const user = userEvent.setup();
    window.localStorage.clear();

    const env = makeConsentGateHarness("cam-toggle");
    const snap = makeSnapshot({
      session_id: "room-mode-toggle",
      state: "recording",
    });

    const { unmount } = render(
      <RecordRoomLiveVideo
        snapshot={snap}
        localParticipantId="p_g1"
        videoEnabled={true}
        cameraNavigator={env.nav}
        preflightAdapter={env.adapter}
        captureFactories={env.captureFactories}
        storageBackend={env.storage}
      />,
    );

    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    await waitFor(() => expect(env.recorders).toHaveLength(1));
    expect(env.recorders[0]?.state).toBe("recording");

    // Switching to Audio only stops active video keeper recording and turns off cameraEnabled.
    await user.click(screen.getByRole("radio", { name: "Audio only" }));
    await waitFor(() => expect(env.recorders[0]?.state).toBe("inactive"));
    expect(env.recorders[0]?.stopCount).toBe(1);
    expect(screen.getAllByText("Camera off").length).toBeGreaterThan(0);

    // Switching back to Camera on restarts recording cleanly.
    await user.click(screen.getByRole("radio", { name: "Camera on" }));
    await waitFor(() => expect(env.recorders).toHaveLength(2));
    expect(env.recorders[1]?.state).toBe("recording");
    unmount();

    // Reloading with persisted audio_only must never momentarily start video keeper capture.
    const envReload = makeConsentGateHarness("cam-reload");
    window.localStorage.setItem(
      "sharecut:record-live-video-mode:session:room-mode-reload:p_g1",
      "audio_only",
    );
    render(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({
          session_id: "room-mode-reload",
          state: "recording",
        })}
        localParticipantId="p_g1"
        videoEnabled={true}
        cameraNavigator={envReload.nav}
        preflightAdapter={envReload.adapter}
        captureFactories={envReload.captureFactories}
        storageBackend={envReload.storage}
      />,
    );
    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    expect(await screen.findByText("Camera paused")).toBeTruthy();
    expect(screen.queryByLabelText("Local camera preview")).toBeNull();
    expect(screen.getByRole("radio", { name: "Audio only" })).toHaveAttribute(
      "aria-checked",
      "true",
    );
    expect(envReload.recorders).toHaveLength(0);
    window.localStorage.clear();
  });

  it("counts the take clock from when the snapshot arrived, not from mount", async () => {
    const user = userEvent.setup();
    const { stream } = makeFakeStream();
    const recorders: unknown[] = [];
    const startsSec: number[] = [];
    const cameraNavigator = {
      permissions: {
        query: vi.fn(async () => ({
          state: "prompt" as PermissionState,
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
        })),
      },
      mediaDevices: {
        getUserMedia: vi.fn(async () => stream),
        enumerateDevices: vi.fn(async () => []),
      },
    } as unknown as CameraPermissionsNavigator;
    const captureFactories: BrowserVideoCaptureFactories = {
      createMediaRecorder: () => {
        const rec = {
          state: "inactive",
          ondataavailable: null as
            | ((ev: MediaRecorderEventLike) => void)
            | null,
          onerror: null,
          onstop: null as (() => void) | null,
          start() {
            rec.state = "recording";
          },
          stop() {
            rec.state = "inactive";
            rec.ondataavailable?.({
              data: blobOf(recordingBytes),
            });
            rec.onstop?.();
          },
        };
        recorders.push(rec);
        return rec;
      },
      isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
    };
    const receivedAtMs = performance.now() - 60_000;
    const view = (state: RecordSnapshot["state"]) => (
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({ state, recording_ms: 30_000 })}
        snapshotReceivedAtMs={receivedAtMs}
        localParticipantId="p_g1"
        videoEnabled={true}
        cameraNavigator={cameraNavigator}
        preflightAdapter={makePreflightAdapter({
          probeWorkerMediaStreamTrackProcessor: async () => false,
        })}
        captureFactories={captureFactories}
        storageBackend={createCrashableVideoStorage()}
        uploader={testUploader(({ segment }) => ({
          storedBytes: () => 0,
          step: async () => {
            startsSec.push(segment.startSec);
            return "done";
          },
        }))}
      />
    );
    const { rerender, unmount } = render(view("recording"));

    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    await waitFor(() => expect(recorders).toHaveLength(1));
    rerender(view("stopped"));

    await waitFor(() => expect(startsSec).toHaveLength(1));
    expect(startsSec[0]).toBeGreaterThanOrEqual(90);
    unmount();
  });

  it("sends nothing that the camera recorded after a pause that the page heard of late", async () => {
    const user = userEvent.setup();
    const { stream } = makeFakeStream();
    const recorders: unknown[] = [];
    const sentSec: number[] = [];
    const cameraNavigator = {
      permissions: {
        query: vi.fn(async () => ({
          state: "prompt" as PermissionState,
          addEventListener: vi.fn(),
          removeEventListener: vi.fn(),
        })),
      },
      mediaDevices: {
        getUserMedia: vi.fn(async () => stream),
        enumerateDevices: vi.fn(async () => []),
      },
    } as unknown as CameraPermissionsNavigator;
    const captureFactories: BrowserVideoCaptureFactories = {
      createMediaRecorder: () => {
        const rec = {
          state: "inactive",
          ondataavailable: null as
            | ((ev: MediaRecorderEventLike) => void)
            | null,
          onerror: null,
          onstop: null as (() => void) | null,
          start() {
            rec.state = "recording";
            recordsFromMs = performance.now();
          },
          stop() {
            rec.state = "inactive";
            rec.ondataavailable?.({
              data: blobOf(sixSeconds),
            });
            rec.onstop?.();
          },
        };
        recorders.push(rec);
        return rec;
      },
      isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
    };
    const sixSeconds = concatBytes(
      fmp4Init(),
      ...[0, 2, 4].map((startSec) =>
        fmp4Fragment({ startSec, durationSec: 2 }),
      ),
    );
    const receivedAtMs = performance.now();
    let recordsFromMs = 0;
    const takes = (): TakeState[] => [
      {
        take_index: 0,
        session_start_wall_ms: 0,
        session_start_iso: "",
        pauses: [
          {
            seq: 0,
            // Three seconds after the camera began to record.
            pause_wall_ms: 33_000 + recordsFromMs - receivedAtMs,
            resume_wall_ms: null,
          },
        ],
        consented_participant_ids: ["p_g1"],
      },
    ];
    const view = (state: RecordSnapshot["state"]) => (
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({
          state,
          recording_ms: 30_000,
          takes: state === "paused" ? takes() : [],
        })}
        snapshotReceivedAtMs={receivedAtMs}
        localParticipantId="p_g1"
        videoEnabled={true}
        cameraNavigator={cameraNavigator}
        preflightAdapter={makePreflightAdapter({
          probeWorkerMediaStreamTrackProcessor: async () => false,
        })}
        captureFactories={captureFactories}
        storageBackend={createCrashableVideoStorage()}
        uploader={testUploader(({ segment }) => ({
          storedBytes: () => 0,
          step: async () => {
            sentSec.push(segment.durationSec);
            return "done";
          },
        }))}
      />
    );
    const { rerender, unmount } = render(view("recording"));

    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    await waitFor(() => expect(recorders).toHaveLength(1));
    rerender(view("paused"));

    await waitFor(() => expect(sentSec).toEqual([4]));
    unmount();
  });

  it("keeps the upload scope while the local participant id is briefly unknown", async () => {
    const user = userEvent.setup();
    const { stream } = makeFakeStream();
    const signals: AbortSignal[] = [];
    const storage = createCrashableVideoStorage();
    const captureFactories: BrowserVideoCaptureFactories = {
      createMediaRecorder: () => {
        const rec = {
          state: "inactive",
          ondataavailable: null as
            | ((ev: MediaRecorderEventLike) => void)
            | null,
          onerror: null,
          onstop: null as (() => void) | null,
          start() {
            rec.state = "recording";
          },
          stop() {
            rec.state = "inactive";
            rec.ondataavailable?.({ data: blobOf(recordingBytes) });
            rec.onstop?.();
          },
        };
        return rec;
      },
      isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
    };
    const cameraNavigator = {
      mediaDevices: {
        getUserMedia: vi.fn(async () => stream),
        enumerateDevices: vi.fn(async () => []),
      },
    };
    const preflightAdapter = makePreflightAdapter({
      probeWorkerMediaStreamTrackProcessor: async () => false,
    });
    const view = (
      state: RecordSnapshot["state"],
      localParticipantId: string | null,
    ) => (
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({ state })}
        localParticipantId={localParticipantId}
        videoEnabled={true}
        cameraNavigator={cameraNavigator}
        preflightAdapter={preflightAdapter}
        captureFactories={captureFactories}
        storageBackend={storage}
        uploader={testUploader(() => ({
          storedBytes: () => 0,
          step: (signal) => {
            signals.push(signal);
            return new Promise<never>(() => undefined);
          },
        }))}
      />
    );
    const { rerender, unmount } = render(view("recording", "p_g1"));
    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    await waitFor(() => expect(getLocalLiveVideo()?.track).toBeDefined());
    rerender(view("stopped", "p_g1"));
    await waitFor(() => expect(signals).toHaveLength(1));

    rerender(view("stopped", null));
    rerender(view("stopped", "p_g1"));
    expect(signals[0]?.aborted).toBe(false);
    unmount();
  });

  it.each([
    [true, 1],
    [undefined, 0],
  ])("keeps segment records only when asked (%s)", async (keep, records) => {
    const user = userEvent.setup();
    const { stream } = makeFakeStream();
    const fs = createFakeSyncOpfs({ writable: true });
    const captureFactories: BrowserVideoCaptureFactories = {
      createMediaRecorder: () => {
        const rec = {
          state: "inactive",
          ondataavailable: null as
            | ((ev: MediaRecorderEventLike) => void)
            | null,
          onerror: null,
          onstop: null as (() => void) | null,
          start() {
            rec.state = "recording";
          },
          stop() {
            rec.state = "inactive";
            rec.ondataavailable?.({ data: blobOf(recordingBytes) });
            rec.onstop?.();
          },
        };
        return rec;
      },
      isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
    };
    const cameraNavigator = {
      mediaDevices: {
        getUserMedia: vi.fn(async () => stream),
        enumerateDevices: vi.fn(async () => []),
      },
    };
    const preflightAdapter = makePreflightAdapter({
      probeWorkerMediaStreamTrackProcessor: async () => false,
    });
    const sealed = vi.fn(async () => "done" as const);
    const view = (state: RecordSnapshot["state"]) => (
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({ state })}
        localParticipantId="p_g1"
        videoEnabled={true}
        cameraNavigator={cameraNavigator}
        preflightAdapter={preflightAdapter}
        captureFactories={captureFactories}
        opfsRoot={fs.root}
        keepSegmentRecords={keep}
        uploader={testUploader(() => ({ step: sealed, storedBytes: () => 0 }))}
      />
    );
    const { rerender, unmount } = render(view("recording"));
    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    await waitFor(() => expect(getLocalLiveVideo()?.track).toBeDefined());
    rerender(view("stopped"));
    await waitFor(() => expect(sealed).toHaveBeenCalled());

    const file = "Sharecut Recordings/room-preflight-1/0/p_g1/video-0";
    expect(fs.bytes(`${file}.mp4`)?.length).toBe(recordingBytes.length);
    await waitFor(() => {
      const names = [...fs.files().keys()].filter((n) => n.endsWith(".json"));
      expect(names).toEqual(records ? [`${file}.json`] : []);
    });
    if (records) {
      await waitFor(() =>
        expect(
          JSON.parse(new TextDecoder().decode(fs.bytes(`${file}.json`)!)),
        ).toMatchObject({
          state: "sent",
          bytes: recordingBytes.length,
          durationSec: 2,
        }),
      );
    }
    unmount();
  });

  it("offers copies of unsent video only between takes", async () => {
    const user = userEvent.setup();
    const { stream } = makeFakeStream();
    const fs = createFakeSyncOpfs({ writable: true });
    const captureFactories: BrowserVideoCaptureFactories = {
      createMediaRecorder: () => {
        const rec = {
          state: "inactive",
          ondataavailable: null as
            | ((ev: MediaRecorderEventLike) => void)
            | null,
          onerror: null,
          onstop: null as (() => void) | null,
          start() {
            rec.state = "recording";
          },
          stop() {
            rec.state = "inactive";
            rec.ondataavailable?.({ data: blobOf(recordingBytes) });
            rec.onstop?.();
          },
        };
        return rec;
      },
      isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
    };
    const cameraNavigator = {
      mediaDevices: {
        getUserMedia: vi.fn(async () => stream),
        enumerateDevices: vi.fn(async () => []),
      },
    };
    const preflightAdapter = makePreflightAdapter({
      probeWorkerMediaStreamTrackProcessor: async () => false,
    });
    const uploader = testUploader(() => ({
      storedBytes: () => 0,
      step: () => new Promise<never>(() => undefined),
    }));
    const view = (state: RecordSnapshot["state"], take = 0) => (
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({ state, take_index: take })}
        localParticipantId="p_g1"
        videoEnabled={true}
        cameraNavigator={cameraNavigator}
        preflightAdapter={preflightAdapter}
        captureFactories={captureFactories}
        opfsRoot={fs.root}
        keepSegmentRecords
        uploader={uploader}
      />
    );
    const list = () =>
      screen.queryByText("Unsent video on this device (1 part)");
    const { rerender, unmount } = render(view("recording"));
    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    await waitFor(() => expect(getLocalLiveVideo()?.track).toBeDefined());
    expect(list()).toBeNull();

    rerender(view("stopped"));
    await waitFor(() => expect(list()).toBeInTheDocument());
    expect(list()?.closest("details")).not.toHaveAttribute("open");

    rerender(view("recording", 1));
    expect(list()).toBeNull();
    rerender(view("paused", 1));
    expect(list()).toBeNull();
    unmount();
  });

  it("stops saying Capturing, and says why, when the first fragment cannot be written", async () => {
    const user = userEvent.setup();
    const { stream } = makeFakeStream();
    const disk = createCrashableVideoStorage();
    const storage = {
      ...disk,
      openSegmentFile: async (index: number) => ({
        ...(await disk.openSegmentFile(index)),
        writeAt: async () => {
          throw new Error("no disk");
        },
      }),
    };
    let recorder: { ondataavailable: MediaRecorderLike["ondataavailable"] };
    render(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({ state: "recording" })}
        localParticipantId="p_g1"
        videoEnabled={true}
        cameraNavigator={{
          mediaDevices: {
            getUserMedia: vi.fn(async () => stream),
            enumerateDevices: vi.fn(async () => []),
          },
        }}
        preflightAdapter={makePreflightAdapter()}
        captureFactories={{
          isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
          createMediaRecorder: () => {
            const next: MediaRecorderLike = {
              state: "inactive",
              ondataavailable: null,
              onerror: null,
              onstop: null,
              start: () => undefined,
              stop: () => undefined,
            };
            recorder = next;
            return next;
          },
        }}
        storageBackend={storage}
      />,
    );
    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    expect(await screen.findByText(/^Capturing 1080p30/)).toBeTruthy();

    recorder!.ondataavailable?.({ data: blobOf(recordingBytes) });
    expect(
      await screen.findByText(
        "This device couldn't save your video. Your audio is recorded separately. To try again, turn the camera off and on.",
      ),
    ).toBeTruthy();
    expect(screen.queryByText(/^Capturing/)).toBeNull();
  });

  it("opens the copy list on its own when the send has stopped", async () => {
    const user = userEvent.setup();
    const { stream } = makeFakeStream();
    const fs = createFakeSyncOpfs({ writable: true });
    const captureFactories: BrowserVideoCaptureFactories = {
      createMediaRecorder: () => {
        const rec = {
          state: "inactive",
          ondataavailable: null as
            | ((ev: MediaRecorderEventLike) => void)
            | null,
          onerror: null,
          onstop: null as (() => void) | null,
          start() {
            rec.state = "recording";
          },
          stop() {
            rec.state = "inactive";
            rec.ondataavailable?.({ data: blobOf(recordingBytes) });
            rec.onstop?.();
          },
        };
        return rec;
      },
      isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
    };
    const cameraNavigator = {
      mediaDevices: {
        getUserMedia: vi.fn(async () => stream),
        enumerateDevices: vi.fn(async () => []),
      },
    };
    const preflightAdapter = makePreflightAdapter({
      probeWorkerMediaStreamTrackProcessor: async () => false,
    });
    const uploader = testUploader(() => ({
      storedBytes: () => 0,
      step: async () => {
        throw new VideoUploadFaultError(
          { kind: "stop", code: "video_segment_conflict" },
          null,
        );
      },
    }));
    const view = (state: RecordSnapshot["state"], take = 0) => (
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({ state, take_index: take })}
        localParticipantId="p_g1"
        videoEnabled={true}
        cameraNavigator={cameraNavigator}
        preflightAdapter={preflightAdapter}
        captureFactories={captureFactories}
        opfsRoot={fs.root}
        keepSegmentRecords
        uploader={uploader}
      />
    );
    const list = () =>
      screen.queryByText("Unsent video on this device (1 part)");
    const { rerender, unmount } = render(view("recording"));
    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    await waitFor(() => expect(getLocalLiveVideo()?.track).toBeDefined());
    expect(list()).toBeNull();

    rerender(view("stopped"));
    await waitFor(() =>
      expect(list()?.closest("details")).toHaveAttribute("open"),
    );
    unmount();
  });

  it("reports a sent piece the host could not add, and its later landing", async () => {
    const user = userEvent.setup();
    const { stream } = makeFakeStream();
    const fs = createFakeSyncOpfs({ writable: true });
    const captureFactories: BrowserVideoCaptureFactories = {
      createMediaRecorder: () => {
        const rec = {
          state: "inactive",
          ondataavailable: null as
            | ((ev: MediaRecorderEventLike) => void)
            | null,
          onerror: null,
          onstop: null as (() => void) | null,
          start() {
            rec.state = "recording";
          },
          stop() {
            rec.state = "inactive";
            rec.ondataavailable?.({ data: blobOf(recordingBytes) });
            rec.onstop?.();
          },
        };
        return rec;
      },
      isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
    };
    const cameraNavigator = {
      mediaDevices: {
        getUserMedia: vi.fn(async () => stream),
        enumerateDevices: vi.fn(async () => []),
      },
    };
    const preflightAdapter = makePreflightAdapter({
      probeWorkerMediaStreamTrackProcessor: async () => false,
    });
    const sent: UploadSource[] = [];
    let hostState = "staged";
    const uploaderFor = (wakeKey: string) =>
      testUploader(
        (source) => ({
          storedBytes: () => 0,
          step: async () => {
            sent.push(source);
            return "done" as const;
          },
        }),
        {
          wakeKey,
          status: async () => ({
            segments: sent.map((source) => statusRow(source, hostState)),
          }),
        },
      );
    const first = uploaderFor("lease-1");
    const second = uploaderFor("lease-2");
    const third = uploaderFor("lease-3");
    const report = vi.fn<(summary: VideoSendSummary) => void>();
    const view = (
      state: RecordSnapshot["state"],
      uploader: ReturnType<typeof uploaderFor>,
    ) => (
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({ state })}
        localParticipantId="p_g1"
        videoEnabled={true}
        cameraNavigator={cameraNavigator}
        preflightAdapter={preflightAdapter}
        captureFactories={captureFactories}
        opfsRoot={fs.root}
        keepSegmentRecords
        uploader={uploader}
        onSendSummary={report}
      />
    );
    const { rerender, unmount } = render(view("recording", first));
    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    await waitFor(() => expect(getLocalLiveVideo()?.track).toBeDefined());
    rerender(view("stopped", first));
    await waitFor(() =>
      expect(report.mock.lastCall?.[0]).toMatchObject({
        phase: "sent",
        unplacedCount: 0,
      }),
    );

    hostState = "land_failed";
    rerender(view("stopped", second));
    await waitFor(() =>
      expect(report.mock.lastCall?.[0]).toMatchObject({ unplacedCount: 1 }),
    );

    hostState = "landed";
    rerender(view("stopped", third));
    await waitFor(() =>
      expect(report.mock.lastCall?.[0]).toMatchObject({ unplacedCount: 0 }),
    );
    unmount();
  });

  it("reports that the host lost a piece whose copy was removed for room", async () => {
    const fs = createFakeSyncOpfs({ writable: true });
    const sessionId = makeSnapshot().session_id;
    const piece = { bytes: 8, sha256: "a".repeat(64) };
    fs.seed(
      `Sharecut Recordings/${sessionId}/0/p_g1/video-0.json`,
      new TextEncoder().encode(
        JSON.stringify({
          v: 1,
          take: 0,
          segment: 0,
          rung: "1080p30",
          startSec: 0,
          durationSec: 2,
          ...piece,
          state: "sent",
          atMs: 1,
          freed: true,
        }),
      ),
    );
    const uploaderFor = (wakeKey: string, onHost: boolean) =>
      testUploader(() => ({ storedBytes: () => 0, step: async () => "done" }), {
        wakeKey,
        status: async () => ({
          segments: [
            {
              ...statusRow(videoSource(0, 0), "staged", piece.sha256),
              byte_length: piece.bytes,
              on_host: onHost,
            },
          ],
        }),
      });
    const first = uploaderFor("lease-1", true);
    const second = uploaderFor("lease-2", false);
    const report = vi.fn<(summary: VideoSendSummary) => void>();
    const view = (uploader: typeof first) => (
      <RecordRoomLiveVideo
        snapshot={makeSnapshot({ state: "stopped" })}
        localParticipantId="p_g1"
        videoEnabled={true}
        opfsRoot={fs.root}
        keepSegmentRecords
        uploader={uploader}
        onSendSummary={report}
      />
    );
    const { rerender, unmount } = render(view(first));
    await waitFor(() =>
      expect(report.mock.lastCall?.[0]).toMatchObject({
        phase: "sent",
        freedLost: false,
      }),
    );

    rerender(view(second));
    await waitFor(() =>
      expect(report.mock.lastCall?.[0]).toMatchObject({ freedLost: true }),
    );
    unmount();
  });

  it("offers the camera to peers only while it is on, consented and admitted", async () => {
    resetLiveVideoBridge();
    const user = userEvent.setup();
    const cam = makeFakeStream("cam-front");
    const { unmount } = render(
      <RecordRoomLiveVideo
        snapshot={makeSnapshot()}
        localParticipantId="p_g1"
        videoEnabled={true}
        headingLevel={2}
        cameraNavigator={{
          mediaDevices: {
            getUserMedia: vi.fn(async () => cam.stream),
            enumerateDevices: vi.fn(async () => []),
          },
        }}
        preflightAdapter={makePreflightAdapter()}
      />,
    );
    await user.click(
      await screen.findByRole("button", { name: "Enable camera" }),
    );
    await waitFor(() => {
      expect(getLocalLiveVideo()?.track).toBe(cam.track);
    });
    expect(getLocalLiveVideo()?.caps).toEqual({
      maxBitrateBps: 500_000,
      maxFramerate: 15,
      maxHeight: 360,
    });
    await user.click(screen.getByRole("radio", { name: "Audio only" }));
    await waitFor(() => {
      expect(getLocalLiveVideo()).toBeNull();
    });
    await user.click(screen.getByRole("radio", { name: "Camera on" }));
    await waitFor(() => {
      expect(getLocalLiveVideo()?.track).toBe(cam.track);
    });
    unmount();
    expect(getLocalLiveVideo()).toBeNull();
  });

  it("never offers a camera for a guest who has not consented", async () => {
    resetLiveVideoBridge();
    const user = userEvent.setup();
    const cam = makeFakeStream("cam-front");
    const snapshot = makeSnapshot();
    const unconsented = {
      ...snapshot,
      participants: snapshot.participants.map((p) =>
        p.participant_id === "p_g1" ? { ...p, consented: false } : p,
      ),
    };
    const { unmount } = render(
      <RecordRoomLiveVideo
        snapshot={unconsented}
        localParticipantId="p_g1"
        videoEnabled={true}
        cameraNavigator={{
          mediaDevices: {
            getUserMedia: vi.fn(async () => cam.stream),
            enumerateDevices: vi.fn(async () => []),
          },
        }}
        preflightAdapter={makePreflightAdapter()}
      />,
    );
    const enable = screen.queryByRole("button", { name: "Enable camera" });
    if (enable) await user.click(enable);
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(getLocalLiveVideo()).toBeNull();
    unmount();
  });
});
