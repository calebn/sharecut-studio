import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { RecordRoomLiveVideo } from "../panels/RecordRoomLiveVideo";
import { commandLocks } from "../test/commandLocks";
import { createFakeSyncOpfs, type FakeSyncOpfs } from "../test/fakeSyncOpfs";
import { stubSyncWorkers } from "../test/fakeSyncWorker";
import { GuestRoomApp } from "./GuestRoomApp";
import type { RecordSnapshot, VideoPreflightBrowserAdapter } from "./index";
import { createMemoryWriterSink } from "./keeper/videoKeeperWriterHelpers";

const GIB = 1024 * 1024 * 1024;
const flags = window as unknown as Record<string, unknown>;

const adapter: VideoPreflightBrowserAdapter = {
  isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
  probeOpfsWritable: async () => true,
  estimateStorage: async () => ({ quota: 30 * GIB, usage: GIB }),
};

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

function snapshot(consented: boolean): RecordSnapshot {
  return {
    session_id: "s1",
    state: "lobby",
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
    stubSyncWorkers(fs);
  });

  afterEach(() => {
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

  const room = (props: { consented?: boolean; take?: number } = {}) => (
    <RecordRoomLiveVideo
      snapshot={{
        ...snapshot(props.consented ?? true),
        take_index: props.take ?? 0,
      }}
      localParticipantId="p1"
      videoEnabled
      cameraNavigator={cameraNavigator}
      preflightAdapter={adapter}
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
    act(() => {
      window.dispatchEvent(new Event("pagehide"));
    });
    await gone();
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
