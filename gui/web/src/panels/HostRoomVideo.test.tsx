import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { ModelsContext } from "../models/useModels";
import type { HostRoom, RecordSnapshot } from "../record";
import { HostRoomProvider } from "../record/hostRoomContext";
import { useRecordHostStore } from "../record/hostStore";
import { concatBytes } from "../record/keeper/fmp4";
import {
  getLocalLiveVideo,
  resetLiveVideoBridge,
} from "../record/monitor/liveVideoBridge";
import { HostVideoSlot } from "../stage/hosts/HostVideoSlot";
import type { RoomPerson } from "../system/roomViewModel";
import { expectNoA11yViolations } from "../test/a11y";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import { fmp4Fragment, fmp4Init } from "../test/fmp4Boxes";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { stubViewportShell } from "../test/viewportShell";
import { HostRoomVideo } from "./HostRoomVideo";

const PROJECT = "/ep/episode.sharecut";
const GB = 1_000_000_000;
const INIT = fmp4Init();
const PART = fmp4Fragment({ startSec: 0, durationSec: 2 });
const LAST = fmp4Fragment({ startSec: 2, durationSec: 2 });
const FIRST = concatBytes(INIT, PART);
const RECORDED = "Your camera is recorded into the project in each take.";
const NEXT =
  "Your video is saved to the project and goes on the timeline next.";

type File = {
  body: Record<string, unknown>;
  bytes: number[];
  end: unknown;
};

/** The host's own server: it keeps what the page writes, and lands it once told to. */
function hostServer(free = 500 * GB) {
  const files: File[] = [];
  const state = { landed: false, refuse: null as string | null, free };
  const json = (value: unknown, status = 200, code?: string) =>
    new Response(JSON.stringify(value), {
      status,
      headers: code ? { "x-sharecut-error-code": code } : {},
    });
  const fetch = vi.fn(async (url: string, init: RequestInit = {}) => {
    const at = new URL(url, "http://studio");
    const base = "/api/record/sessions/rec-1/host-video";
    if (
      !at.pathname.startsWith(base) ||
      at.searchParams.get("path") !== PROJECT
    ) {
      return json({}, 404);
    }
    const tail = at.pathname.slice(base.length);
    if (!init.method) {
      const done = files.filter((file) => file.bytes.length > 0).length;
      return json({
        waiting: state.landed ? 0 : done,
        on_timeline: state.landed ? done : 0,
        failed: 0,
        free_bytes: state.free,
      });
    }
    if (state.refuse) return json({}, 507, state.refuse);
    if (!tail) {
      files.push({
        body: JSON.parse(init.body as string),
        bytes: [],
        end: null,
      });
      return json({ segment_index: files.length - 1 });
    }
    const file = files[Number(tail.split("/")[2])];
    if (!file) return json({}, 409, "video_upload_gone");
    if (tail.endsWith("/finish")) {
      file.end = JSON.parse(init.body as string);
    } else {
      expect(Number(at.searchParams.get("offset"))).toBe(file.bytes.length);
      file.bytes.push(...(init.body as Uint8Array));
    }
    return json({ size: file.bytes.length });
  });
  vi.stubGlobal("fetch", fetch);
  return { fetch, files, state };
}

type FakeRecorder = {
  readonly state: string;
  stop(): void;
  give(bytes: Uint8Array): void;
};

/** A page as in WKWebView: it records MP4, and can write nothing into the browser's storage. */
function browser() {
  const track = {
    stop: vi.fn(),
    getSettings: () => ({ deviceId: "cam" }),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  };
  const stream = {
    getTracks: () => [track],
    getVideoTracks: () => [track],
  } as unknown as MediaStream;
  const recorders: FakeRecorder[] = [];
  class FakeMediaRecorder {
    static supported = true;
    static isTypeSupported = () => FakeMediaRecorder.supported;
    state = "inactive";
    given = false;
    ondataavailable: ((event: { data: unknown }) => void) | null = null;
    onerror = null;
    onstop: (() => void) | null = null;
    constructor() {
      recorders.push(this);
    }
    start() {
      this.state = "recording";
    }
    give(bytes: Uint8Array) {
      this.given = true;
      const data = {
        size: bytes.length,
        arrayBuffer: async () => bytes.slice().buffer,
      };
      this.ondataavailable?.({ data });
    }
    stop() {
      if (this.state === "inactive") return;
      this.state = "inactive";
      this.give(this.given ? LAST : FIRST);
      this.onstop?.();
    }
  }
  vi.stubGlobal("MediaRecorder", FakeMediaRecorder);
  const getDirectory = vi.fn(async () => {
    throw new DOMException("no", "SecurityError");
  });
  const define = (name: string, value: unknown) =>
    Object.defineProperty(navigator, name, { configurable: true, value });
  define("storage", { getDirectory, persist: getDirectory });
  define("mediaDevices", {
    getUserMedia: vi.fn(async () => stream),
    enumerateDevices: vi.fn(async () => []),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  });
  return { track, recorders, getDirectory, FakeMediaRecorder };
}

const host = recordParticipant({
  participant_id: "p_host",
  role: "host",
  display_name: "Host",
});
const guest = recordParticipant({ participant_id: "g1", display_name: "Bo" });

const roomIn = (
  state: RecordSnapshot["state"],
  over: Partial<RecordSnapshot> = {},
) =>
  recordSnapshot({
    session_id: "rec-1",
    state,
    take_index: 0,
    video_enabled: true,
    participants: [host, guest],
    ...over,
  });

function App({
  snapshot,
  stage = true,
  video = true,
}: {
  snapshot: RecordSnapshot | null;
  stage?: boolean;
  video?: boolean;
}) {
  const room = {
    snapshot,
    offline: false,
    upload: { uploading: false, pending: false, total: 0, fileAck: false },
    capture: { liveMedia: "mesh" },
  } as unknown as HostRoom;
  const api = modelsApi({ status: modelStatus(registryRows()) });
  return (
    <ModelsContext.Provider value={{ ...api, video }}>
      <HostRoomProvider value={room}>
        <h1>Episode</h1>
        <main>
          {stage && snapshot ? (
            <HostVideoSlot
              snapshot={snapshot}
              people={[
                {
                  id: "g1",
                  role: "guest",
                  person: { name: "Bo", colorIndex: 0 },
                  presence: "live",
                  speaking: true,
                } as RoomPerson,
              ]}
            />
          ) : null}
        </main>
        <HostRoomVideo projectPath={PROJECT} />
      </HostRoomProvider>
    </ModelsContext.Provider>
  );
}

const turnOnCamera = async () => {
  await userEvent.click(
    await screen.findByRole("button", { name: "Enable camera" }),
  );
  await screen.findByText("Camera ready");
};
const settle = () => act(() => new Promise((r) => setTimeout(r, 100)));

describe("HostRoomVideo", () => {
  beforeEach(() => {
    stubViewportShell("desktop");
    useRecordHostStore.setState(useRecordHostStore.getInitialState(), true);
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    vi.useRealTimers();
    resetLiveVideoBridge();
    window.localStorage.clear();
    for (const name of ["storage", "mediaDevices"]) {
      Reflect.deleteProperty(navigator, name);
    }
  });

  it("writes the host's camera into the project while it records, and nothing into the browser", async () => {
    const { recorders, getDirectory } = browser();
    const server = hostServer();
    const { container, rerender, unmount } = render(
      <App snapshot={roomIn("lobby")} />,
    );
    await turnOnCamera();
    expect(await screen.findByText(RECORDED)).toBeTruthy();
    expect(screen.getByText("Speaking")).toBeTruthy();
    rerender(<App snapshot={roomIn("recording", { recording_ms: 5000 })} />);
    await waitFor(() => expect(recorders).toHaveLength(1));
    expect(getLocalLiveVideo()?.track).toBeTruthy();

    // It is there before the take is over.
    recorders[0]?.give(FIRST);
    await waitFor(() => expect(server.files[0]?.bytes).toEqual([...FIRST]));
    expect(server.files[0]?.body).toMatchObject({
      take_index: 0,
      rung_id: "1080p30",
    });
    expect(server.files[0]?.body.start_session_sec).toBeGreaterThanOrEqual(5);
    expect(screen.getByText(RECORDED)).toBeTruthy();
    expect(useRecordHostStore.getState().hostVideo.saving).toBe(true);
    const leaves = () =>
      window.dispatchEvent(new Event("beforeunload", { cancelable: true }));
    expect(leaves()).toBe(false);
    await expectNoA11yViolations(container);

    rerender(<App snapshot={roomIn("stopped")} />);
    expect(await screen.findByText(NEXT)).toBeTruthy();
    expect(server.files).toHaveLength(1);
    expect(server.files[0]?.bytes).toEqual([...FIRST, ...LAST]);
    expect(server.files[0]?.end).toEqual({
      byte_length: FIRST.length + LAST.length,
      duration_sec: 4,
    });
    expect(useRecordHostStore.getState().hostVideo.saving).toBe(false);
    expect(leaves()).toBe(true);
    expect(getDirectory).not.toHaveBeenCalled();
    expect(screen.queryByText(/on this device|in this browser/)).toBeNull();
    expect(
      screen.queryByRole("region", { name: "Browser video keeper" }),
    ).toBeNull();

    // After a reload it reads the same, until the server has landed it.
    unmount();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    render(<App snapshot={roomIn("stopped")} />);
    expect(await screen.findByText(NEXT)).toBeTruthy();
    server.state.landed = true;
    await act(() => vi.advanceTimersByTimeAsync(5000));
    expect(screen.getByText("Your video is on the timeline.")).toBeTruthy();
    const asked = server.fetch.mock.calls.length;
    await act(() => vi.advanceTimersByTimeAsync(60_000));
    expect(server.fetch).toHaveBeenCalledTimes(asked);
  });

  it("goes on recording while another stage is open, and tells that the camera is on", async () => {
    const { track, recorders } = browser();
    const server = hostServer();
    const { rerender, unmount } = render(
      <App snapshot={roomIn("recording")} />,
    );
    expect(useRecordHostStore.getState().cameraOn).toBe(false);
    await turnOnCamera();
    await waitFor(() => expect(recorders).toHaveLength(1));
    rerender(<App snapshot={roomIn("recording")} stage={false} />);
    await settle();
    expect(
      screen.queryByRole("region", { name: "Live room video" }),
    ).toBeNull();
    expect(track.stop).not.toHaveBeenCalled();
    expect(getLocalLiveVideo()?.track).toBe(track);
    expect(useRecordHostStore.getState().cameraOn).toBe(true);
    recorders[0]?.give(FIRST);
    await waitFor(() => expect(server.files[0]?.bytes).not.toEqual([]));

    rerender(<App snapshot={roomIn("recording")} />);
    await userEvent.click(
      await screen.findByRole("button", { name: "Turn off camera" }),
    );
    await waitFor(() => expect(server.files[0]?.end).toBeTruthy());
    expect(track.stop).toHaveBeenCalled();
    expect(useRecordHostStore.getState().cameraOn).toBe(false);
    await turnOnCamera();
    await waitFor(() => expect(recorders).toHaveLength(2));
    // The room ends: the end of the video still arrives.
    unmount();
    expect(useRecordHostStore.getState().cameraOn).toBe(false);
    await waitFor(() => expect(server.files[1]?.end).toBeTruthy());
  });

  it("stops the video on a full disk, keeps the live picture and tries again after a pause", async () => {
    const { recorders } = browser();
    const server = hostServer();
    const { rerender, unmount } = render(
      <App snapshot={roomIn("recording")} />,
    );
    await turnOnCamera();
    await waitFor(() => expect(recorders).toHaveLength(1));
    server.state.refuse = "disk_full";
    recorders[0]?.give(FIRST);
    const why =
      /^Your video stopped recording, because this computer is almost out of space\./;
    expect(await screen.findByText(why)).toBeTruthy();
    await settle();
    expect(getLocalLiveVideo()?.track).toBeTruthy();
    expect(recorders).toHaveLength(1);
    expect(recorders[0]?.state).toBe("inactive");

    rerender(<App snapshot={roomIn("paused")} />);
    await settle();
    expect(screen.getByText(why)).toBeTruthy();
    server.state.refuse = null;
    rerender(<App snapshot={roomIn("recording")} />);
    await waitFor(() => expect(recorders).toHaveLength(2));
    recorders[1]?.give(FIRST);
    expect(await screen.findByText(RECORDED)).toBeTruthy();
    expect(screen.queryByText(why)).toBeNull();
    unmount();
    await waitFor(() => expect(server.files.at(-1)?.end).toBeTruthy());
  });

  it.each<[string, Partial<RecordSnapshot>, boolean]>([
    ["leaves the camera off", {}, false],
    [
      "declined their own recording",
      { participants: [{ ...host, consented: false }, guest] },
      true,
    ],
  ])("records nothing when the host %s", async (_name, over, camera) => {
    const { recorders } = browser();
    const server = hostServer();
    const { rerender } = render(<App snapshot={roomIn("lobby", over)} />);
    if (camera) await turnOnCamera();
    else await screen.findByRole("button", { name: "Enable camera" });
    rerender(<App snapshot={roomIn("recording", over)} />);
    await settle();
    expect(screen.queryByText(RECORDED)).toBeNull();
    expect(screen.queryAllByText(/^You're not being recorded/)).toHaveLength(
      camera ? 1 : 0,
    );
    rerender(<App snapshot={roomIn("stopped", over)} />);
    await settle();
    expect(recorders).toEqual([]);
    expect(server.files).toEqual([]);
  });

  it.each([
    ["video is off", { video: false, snapshot: roomIn("lobby") }],
    [
      "the room is audio only",
      { snapshot: roomIn("lobby", { video_enabled: false }) },
    ],
    ["there is no room", { snapshot: null }],
  ])("is not there when %s", async (_name, props) => {
    browser();
    const server = hostServer();
    render(<App {...props} />);
    await settle();
    expect(screen.queryByRole("region")).toBeNull();
    expect(server.fetch).not.toHaveBeenCalled();
  });

  it("goes by the disk of the project", async () => {
    const { recorders } = browser();
    const server = hostServer(6 * GB);
    const { rerender } = render(<App snapshot={roomIn("lobby")} />);
    await turnOnCamera();
    expect(
      await screen.findByText(
        /^An hour with your camera on .* it has 6\.0 GB\./,
      ),
    ).toBeTruthy();
    server.state.free = GB / 2;
    rerender(<App snapshot={roomIn("recording")} />);
    expect(
      await screen.findByText(
        /^This computer is almost out of space, so your camera isn't recorded\./,
      ),
    ).toBeTruthy();
    expect(recorders).toEqual([]);
  });

  it("says that a discarded take has no video", async () => {
    browser();
    hostServer();
    const takes = [{ take_index: 0, discarded: true }];
    const over = { takes } as unknown as Partial<RecordSnapshot>;
    render(<App snapshot={roomIn("stopped", over)} />);
    expect(await screen.findByText(/^You discarded this take/)).toBeTruthy();
  });

  it("says that an app that can't record video records only the sound, and keeps the live picture", async () => {
    const { FakeMediaRecorder, recorders } = browser();
    FakeMediaRecorder.supported = false;
    hostServer();
    const { rerender } = render(<App snapshot={roomIn("lobby")} />);
    await turnOnCamera();
    rerender(<App snapshot={roomIn("recording")} />);
    await settle();
    expect(
      screen.getAllByText(/record your camera, so only your audio is recorded/),
    ).toHaveLength(1);
    expect(recorders).toEqual([]);
    expect(getLocalLiveVideo()?.track).toBeTruthy();
  });

  it("records in the desktop app's web view like in a browser", async () => {
    vi.stubGlobal("__TAURI_INTERNALS__", {});
    const { recorders } = browser();
    const server = hostServer();
    const { unmount } = render(<App snapshot={roomIn("recording")} />);
    await turnOnCamera();
    await waitFor(() => expect(recorders).toHaveLength(1));
    unmount();
    await waitFor(() => expect(server.files[0]?.end).toBeTruthy());
  });
});
