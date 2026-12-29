import { act, render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type {
  BrowserVideoCaptureFactories,
  HostCamera,
  RecordSnapshot,
  VideoPreflightBrowserAdapter,
  VideoWriterSink,
} from "../record";
import {
  getLocalLiveVideo,
  resetLiveVideoBridge,
} from "../record/monitor/liveVideoBridge";
import { expectNoA11yViolations } from "../test/a11y";
import { fakeCamera } from "../test/fakeCamera";
import { fakePressure } from "../test/fakePressure";
import { RecordRoomLiveVideo } from "./RecordRoomLiveVideo";

const person = (participant_id: string, role: "host" | "guest") => ({
  participant_id,
  role,
  display_name: role === "host" ? "Host" : "Ava",
  connected: true,
  consented: true,
  muted: false,
  headphones_ack: true,
});

function snapshotOf(
  state: RecordSnapshot["state"],
  take_index = 0,
  others = true,
): RecordSnapshot {
  return {
    session_id: "room-1",
    state,
    take_index,
    recording_ms: 0,
    start_blockers: [],
    caps: { recorded: 4, producers: 2 },
    capabilities: ["join", "monitor", "comment", "video"],
    video_enabled: true,
    participants: [
      ...(others ? [person("p_host", "host")] : []),
      person("p_g1", "guest"),
    ],
  };
}

const adapter: VideoPreflightBrowserAdapter = {
  isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
  probeOpfsWritable: async () => true,
};

const writer: VideoWriterSink = {
  open: async () => undefined,
  append: () => undefined,
  flush: async () => undefined,
  read: async () => new Uint8Array(0),
};

const captureFactories: BrowserVideoCaptureFactories = {
  joinTracks: (tracks) => ({ getVideoTracks: () => tracks }),
  createMediaRecorder: () => {
    const recorder = {
      state: "inactive",
      ondataavailable: null,
      onerror: null,
      onstop: null as (() => void) | null,
      start: () => {
        recorder.state = "recording";
      },
      stop: () => {
        recorder.state = "inactive";
        recorder.onstop?.();
      },
    };
    return recorder;
  },
};

const settle = () => act(() => new Promise((resolve) => setTimeout(resolve)));

async function room(size: readonly [number, number], others = true) {
  const computer = fakePressure();
  const pressureParts = vi.fn(() => computer.parts);
  const { track } = fakeCamera(...size);
  const live = {
    ...track,
    stop: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  };
  const stream = {
    getTracks: () => [live],
    getVideoTracks: () => [live],
  } as unknown as MediaStream;
  const cameraNavigator = {
    mediaDevices: {
      getUserMedia: async () => stream,
      enumerateDevices: async () => [],
    },
  };
  const cameras: HostCamera[] = [];
  const onCameraChange = (camera: HostCamera) => {
    cameras.push(camera);
  };
  const view = (snapshot: RecordSnapshot) => (
    <RecordRoomLiveVideo
      snapshot={snapshot}
      localParticipantId="p_g1"
      videoEnabled={true}
      cameraNavigator={cameraNavigator}
      preflightAdapter={adapter}
      captureFactories={captureFactories}
      pressureParts={pressureParts}
      videoWriter={writer}
      onCameraChange={onCameraChange}
    />
  );
  const shown = render(view(snapshotOf("lobby", 0, others)));
  const show = async (state: RecordSnapshot["state"], take = 0) => {
    shown.rerender(view(snapshotOf(state, take, others)));
    await settle();
  };
  await settle();
  const enable = async () => {
    act(() => screen.getByRole("button", { name: "Enable camera" }).click());
    await settle();
  };
  /** Long enough for one step to a smaller picture on a critical computer. */
  const oneStep = async (seconds = 26) => {
    await act(() => computer.pass(seconds));
    await settle();
  };
  /** Long enough for one that ends something. */
  const oneEnd = () => oneStep(140);
  return {
    ...shown,
    computer,
    pressureParts,
    cameras,
    show,
    enable,
    oneStep,
    oneEnd,
  };
}

const LOWER =
  "This device is busy, so your video is now 360p. Your audio isn't affected.";
const LIVE_OFF =
  "Live pictures are off until this take ends, because this device is busy. Your recording goes on.";
const STOPPED =
  "This device is too busy to record video, so your video stopped. Your audio isn't affected. Video records again in the next take.";
const FULL_FPS = 15;
const fps = () => getLocalLiveVideo()?.caps.maxFramerate ?? null;

afterEach(() => resetLiveVideoBridge());

describe("RecordRoomLiveVideo on a computer that can't keep up", () => {
  it("takes the live picture down first, then the recorded one, and last ends both", async () => {
    const r = await room([640, 480]);
    await r.enable();
    await r.show("recording");
    r.computer.cpu("critical");
    expect(fps()).toBe(FULL_FPS);

    await r.oneStep();
    expect(fps()).toBe(10);
    expect(screen.queryByText(/busy/)).toBeNull();
    expect(screen.getByText("1080p30")).toBeTruthy();

    await r.oneStep();
    expect(screen.getByText(LOWER).parentElement).toHaveAttribute(
      "role",
      "status",
    );
    expect(screen.getByText("360p30")).toBeTruthy();
    expect(r.cameras.at(-1)?.overloaded).toBeNull();

    await r.oneStep(139);
    expect(getLocalLiveVideo()).not.toBeNull();
    await r.oneStep(1);
    expect(getLocalLiveVideo()).toBeNull();
    expect(screen.getByText(LIVE_OFF)).toBeTruthy();
    expect(screen.getAllByText("Off to protect the audio")).toHaveLength(2);
    expect(screen.getByText(LOWER)).toBeTruthy();
    await expectNoA11yViolations(r.container);

    await r.oneEnd();
    expect(screen.getByText(STOPPED)).toBeTruthy();
    expect(screen.queryByText(LOWER)).toBeNull();
    expect(r.cameras.at(-1)?.overloaded).toBe("busy");
    expect(r.computer.watchers()).toBe(0);

    await r.show("paused");
    expect(screen.getByText(STOPPED)).toBeTruthy();
    await r.show("stopped");
    expect(fps()).toBe(FULL_FPS);
    expect(screen.queryByText(LIVE_OFF)).toBeNull();
    expect(screen.getByText(STOPPED)).toBeTruthy();

    r.computer.cpu("nominal");
    await r.show("recording", 1);
    expect(screen.queryByText(STOPPED)).toBeNull();
    expect(r.cameras.at(-1)?.overloaded).toBeNull();
    expect(fps()).toBe(FULL_FPS);
    expect(screen.getByText("1080p30")).toBeTruthy();
    expect(r.computer.watchers()).toBe(2);
  });

  it.each<[string, (computer: ReturnType<typeof fakePressure>) => void]>([
    ["that is only fairly busy", (computer) => computer.cpu("serious")],
    ["that loses some pictures", (computer) => computer.loseFrames(12)],
  ])("only makes the pictures smaller on a computer %s", async (_, burden) => {
    const r = await room([1920, 1080]);
    await r.enable();
    await r.show("recording");
    burden(r.computer);
    for (let i = 0; i < 30; i += 1) await r.oneStep(60);
    expect(screen.getByText(LOWER)).toBeTruthy();
    expect(screen.getByText("360p30")).toBeTruthy();
    expect(fps()).toBe(10);
    expect(screen.queryByText(LIVE_OFF)).toBeNull();
  });

  it("keeps all of it down over a pause", async () => {
    const r = await room([640, 480]);
    await r.enable();
    await r.show("recording");
    r.computer.cpu("critical");
    await r.oneStep();
    await r.oneStep();
    await r.show("paused");
    expect(r.computer.watchers()).toBe(0);
    expect(screen.getByText(LOWER)).toBeTruthy();
    await r.show("recording");
    expect(r.computer.watchers()).toBe(2);
    expect(screen.getByText(LOWER)).toBeTruthy();
    expect(fps()).toBe(10);
  });

  it("goes straight to the recording where nobody gets the live picture", async () => {
    const r = await room([1920, 1080], false);
    await r.enable();
    await r.show("recording");
    r.computer.cpu("critical");
    await r.oneStep();
    expect(
      screen.getByText(
        "This device is busy, so your video is now 720p. Your audio isn't affected.",
      ),
    ).toBeTruthy();
  });

  it("lowers the video once for a low battery, and ends it for an almost empty one", async () => {
    const r = await room([1920, 1080], false);
    r.computer.battery.level = 0.14;
    await r.enable();
    await r.show("recording");
    for (let i = 0; i < 8; i += 1) await r.oneStep();
    expect(
      screen.getByText(
        "The battery is low, so your video is now 720p. Your audio isn't affected.",
      ),
    ).toBeTruthy();
    r.computer.battery.level = 0.04;
    await r.oneStep();
    expect(screen.getByText(/The battery is low, .* 360p/)).toBeTruthy();
    await r.oneEnd();
    expect(
      screen.getByText(
        "The battery is almost empty, so your video stopped. Your audio isn't affected. Video records again in the next take.",
      ),
    ).toBeTruthy();
    expect(r.cameras.at(-1)?.overloaded).toBe("battery");
  });

  it("never ends a video for a battery that is only low", async () => {
    const r = await room([640, 360]);
    r.computer.battery.level = 0.14;
    await r.enable();
    await r.show("recording");
    for (let i = 0; i < 8; i += 1) await r.oneStep();
    expect(screen.queryByText(/battery/)).toBeNull();
    expect(fps()).toBe(FULL_FPS);
  });

  it("watches nothing without a camera or without a take, and lets go when it closes", async () => {
    const r = await room([640, 480]);
    await r.show("recording");
    expect(r.pressureParts).not.toHaveBeenCalled();
    await r.show("stopped");
    await r.enable();
    expect(r.pressureParts).not.toHaveBeenCalled();
    await r.show("recording", 1);
    expect(r.computer.watchers()).toBe(2);
    r.unmount();
    expect(r.computer.watchers()).toBe(0);
  });
});
