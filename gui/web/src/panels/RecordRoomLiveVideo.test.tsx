import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type {
  CameraPermissionsNavigator,
  RecordSnapshot,
  VideoPreflightBrowserAdapter,
} from "../record";
import { expectNoA11yViolations } from "../test/a11y";
import { RecordRoomLiveVideo } from "./RecordRoomLiveVideo";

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
      />,
    );

    const enableBtn = await screen.findByRole("button", {
      name: "Enable camera",
    });
    expect(getUserMedia).not.toHaveBeenCalled();
    expect(screen.queryByLabelText("Local camera preview")).toBeNull();
    // Preflight shows real K2 capacity, non-zero estimate, and Keep storage BEFORE Enable camera.
    expect(await screen.findByText("K2 · Full recovery")).toBeTruthy();
    expect(screen.queryByText(/0 B estimated/)).toBeNull();
    expect(screen.getByRole("button", { name: "Keep storage" })).toBeTruthy();

    await user.click(enableBtn);

    const preview = (await screen.findByLabelText(
      "Local camera preview",
    )) as HTMLVideoElement;
    expect(preview.srcObject).toBe(front.stream);
    expect(getUserMedia).toHaveBeenCalledWith({ audio: false, video: true });
    expect(await screen.findByText("Screen awake")).toBeTruthy();

    await expectNoA11yViolations(container);

    const select = await screen.findByLabelText("Camera");
    await user.selectOptions(select, "cam-back");

    await waitFor(() => {
      expect(preview.srcObject).toBe(back.stream);
    });
    expect(front.track.stop).toHaveBeenCalledTimes(1);
    expect(getUserMedia).toHaveBeenNthCalledWith(2, {
      audio: false,
      video: { deviceId: { exact: "cam-back" } },
    });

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
});
