import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RecordRoomLiveVideo } from "../panels/RecordRoomLiveVideo";
import { commandLocks } from "../test/commandLocks";
import { createFakeSyncOpfs, type FakeSyncOpfs } from "../test/fakeSyncOpfs";
import { stubSyncWorkers } from "../test/fakeSyncWorker";
import { GuestRoomApp } from "./GuestRoomApp";
import type { RecordSnapshot, VideoPreflightBrowserAdapter } from "./index";
import type { MediaRecorderLike } from "./keeper/browserVideoCapture";
import { createMemoryWriterSink } from "./keeper/videoKeeperWriterHelpers";

const GIB = 1024 * 1024 * 1024;
const flags = window as unknown as Record<string, unknown>;

const adapter: VideoPreflightBrowserAdapter = {
  isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
  probeOpfsWritable: async () => true,
  estimateStorage: async () => ({ quota: 30 * GIB, usage: GIB }),
  persistStorage: async () => false,
};
const NO_ROOM = /so video is off to protect your audio recording\.$/;

const cameraNavigator = {
  mediaDevices: {
    enumerateDevices: async () => [],
    getUserMedia: async () => {
      const track = {
        stop: () => undefined,
        getSettings: () => ({ deviceId: "cam" }),
      };
      return {
        getTracks: () => [track],
        getVideoTracks: () => [track],
      } as unknown as MediaStream;
    },
  },
};

function snapshot(
  consented: boolean,
  state: RecordSnapshot["state"] = "lobby",
): RecordSnapshot {
  return {
    session_id: "s1",
    state,
    take_index: 0,
    caps: { recorded: 4, producers: 2 },
    capabilities: ["video"],
    video_enabled: true,
    participants: [
      {
        participant_id: "p1",
        role: "guest",
        display_name: "Ava",
        connected: true,
        consented,
        muted: false,
        headphones_ack: true,
      },
    ],
  };
}

describe("the room for audio in a guest's page", () => {
  let fs: FakeSyncOpfs;
  let workers: ReturnType<typeof stubSyncWorkers>;
  let recorders: MediaRecorderLike[];

  beforeEach(() => {
    window.history.replaceState(null, "", "/?e2e=1");
    flags.__SHARECUT_E2E = true;
    flags.__SHARECUT_E2E_AUDIO_RESERVE_BYTES = 5_000;
    fs = createFakeSyncOpfs({ workerOnly: true });
    fs.seed("Sharecut Recordings/s1/0/p1/0.wav", new Uint8Array(4));
    vi.stubGlobal("navigator", {
      locks: commandLocks(),
      storage: fs.storage,
    });
    workers = stubSyncWorkers(fs);
    recorders = [];
  });

  afterEach(() => {
    // The page keeps an idle worker, which would go on writing to this disk.
    for (const { worker } of workers) worker.crash();
    window.history.replaceState(null, "", "/");
    delete flags.__SHARECUT_E2E;
    delete flags.__SHARECUT_E2E_AUDIO_RESERVE_BYTES;
    vi.unstubAllGlobals();
  });

  const sizes = () =>
    fs
      .names("Sharecut Recordings")
      .map((name) => fs.bytes(`Sharecut Recordings/${name}`)?.length);
  const gone = () => waitFor(() => expect(sizes()).toEqual([]));
  const held = () => waitFor(() => expect(sizes()).toEqual([5_000]));

  /** How often the page began to write it. */
  const fills = () =>
    workers.filter(({ name }) => name === "sharecut-audio-reserve").length;
  const createMediaRecorder = () => {
    const recorder: MediaRecorderLike = {
      state: "inactive",
      ondataavailable: null,
      onerror: null,
      onstop: null,
      start: () => undefined,
      stop: () => recorder.onstop?.(),
    };
    recorders.push(recorder);
    return recorder;
  };

  const room = (
    props: {
      consented?: boolean;
      take?: number;
      state?: RecordSnapshot["state"];
    } = {},
  ) => (
    <RecordRoomLiveVideo
      snapshot={{
        ...snapshot(props.consented ?? true, props.state),
        take_index: props.take ?? 0,
      }}
      localParticipantId="p1"
      videoEnabled
      cameraNavigator={cameraNavigator}
      preflightAdapter={adapter}
      captureFactories={{
        isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
        createMediaRecorder,
      }}
    />
  );
  const press = async (name: string) => {
    await userEvent.click(await screen.findByRole("button", { name }));
  };

  it("is made in the lobby with the camera, kept between takes, and gone with the camera", async () => {
    const view = render(room());
    await screen.findByText(/An hour of video needs about/);
    expect(sizes()).toEqual([]);
    await press("Enable camera");
    await held();
    view.rerender(room({ take: 1 }));
    await held();
    await press("Turn off camera");
    await gone();
  });

  it("waits for the guest's yes to be recorded, and goes when they take it back", async () => {
    const view = render(room({ consented: false }));
    await press("Enable camera");
    await screen.findByText("Camera ready");
    expect(sizes()).toEqual([]);
    view.rerender(room());
    await held();
    view.rerender(room({ consented: false }));
    await gone();
  });

  it("goes in Audio only", async () => {
    render(room());
    await press("Enable camera");
    await held();
    await userEvent.click(screen.getByRole("radio", { name: "Audio only" }));
    await gone();
    await userEvent.click(screen.getByRole("radio", { name: "Camera on" }));
    await held();
  });

  it("goes when the room's view closes and when the page does", async () => {
    const view = render(room());
    await press("Enable camera");
    await held();
    view.unmount();
    await gone();

    render(room());
    await press("Enable camera");
    await held();
    // At once: a page that closes gets no later turn.
    window.dispatchEvent(new Event("pagehide"));
    expect(sizes()).toEqual([]);

    // The browser may show the same page again.
    const shown = (persisted: boolean) =>
      window.dispatchEvent(Object.assign(new Event("pageshow"), { persisted }));
    shown(false);
    shown(true);
    await held();
    expect(fills()).toBe(3);
  });

  const take = async (count: number) => {
    await waitFor(() => expect(recorders).toHaveLength(count));
    await screen.findByText(/^Capturing/);
  };

  it("is not written again in a take, only after it", async () => {
    const view = render(room());
    const show = (state: RecordSnapshot["state"], take = 0) =>
      view.rerender(room({ state, take }));
    await press("Enable camera");
    await held();
    show("recording");
    await take(1);
    await press("Keep storage");
    show("paused");
    await screen.findByText(/^Captured|Camera ready/);
    show("recording");
    await take(2);
    await press("Turn off camera");
    expect(sizes()).toEqual([5_000]);
    await press("Enable camera");
    await take(3);
    expect(sizes()).toEqual([5_000]);
    expect(fills()).toBe(1);

    // Audio takes it.
    await fs
      .engine()
      .removeEntry(
        `Sharecut Recordings/${fs.names("Sharecut Recordings")[0] ?? ""}`,
      );
    show("paused");
    show("recording");
    expect(await screen.findAllByText(NO_ROOM)).toHaveLength(1);
    expect(recorders).toHaveLength(3);
    expect(sizes()).toEqual([]);
    expect(fills()).toBe(1);

    show("stopped");
    await held();
    expect(fills()).toBe(2);
    show("recording", 1);
    await take(4);
    expect(fills()).toBe(2);
  });

  it("that didn't fit is tried again after the take, and the reason shows once", async () => {
    fs.setCapacity(4_000);
    const view = render(room());
    await press("Enable camera");
    await screen.findByText(NO_ROOM);
    fs.setCapacity(1_000_000);
    for (const state of ["recording", "paused", "recording"] as const) {
      view.rerender(room({ state }));
      await screen.findByText("Camera ready");
      await waitFor(() => expect(screen.getAllByText(NO_ROOM)).toHaveLength(1));
    }
    expect(fills()).toBe(1);
    view.rerender(room({ state: "stopped" }));
    await held();
    expect(fills()).toBe(2);
    expect(recorders).toEqual([]);
  });

  it("is written once in a take where the camera first comes on", async () => {
    render(room({ state: "recording" }));
    await press("Enable camera");
    await take(1);
    expect(sizes()).toEqual([5_000]);
    expect(fills()).toBe(1);
  });

  it("starts no video when the take ends before it is whole", async () => {
    const view = render(room({ state: "recording" }));
    fs.inject({
      path: "",
      op: "flush",
      run: () => view.rerender(room({ state: "stopped" })),
    });
    await press("Enable camera");
    await held();
    view.rerender(room({ state: "recording", take: 1 }));
    await take(1);
    expect(fs.names("Sharecut Recordings/s1/0/p1")).not.toContain(
      "video-0.mp4",
    );
  });

  it("that a crashed page left is removed as soon as a guest's page opens", async () => {
    fs.seed("Sharecut Recordings/.audio-reserve-crashed", new Uint8Array(9));
    vi.stubGlobal("fetch", () => new Promise(() => undefined));
    render(<GuestRoomApp token="abc" />);
    await gone();
  });

  it("is not made for the host, whose video goes to the server", async () => {
    render(
      <RecordRoomLiveVideo
        snapshot={snapshot(true)}
        localParticipantId="p1"
        videoEnabled
        cameraNavigator={cameraNavigator}
        preflightAdapter={adapter}
        videoWriter={createMemoryWriterSink()}
      />,
    );
    await press("Enable camera");
    await screen.findByText("Camera ready");
    await screen.findByText(/An hour of video needs about/);
    expect(fs.log.filter((op) => op.includes("audio-reserve"))).toEqual([]);
  });
});
