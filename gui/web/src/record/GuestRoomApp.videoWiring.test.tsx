import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { RecordRoomLiveVideoProps } from "../panels/RecordRoomLiveVideo";
import { fmp4Fragment, fmp4Init } from "../test/fmp4Boxes";
import { urlOf } from "../test/urlOf";
import { stubViewportShell } from "../test/viewportShell";
import { GuestRoomApp } from "./GuestRoomApp";
import {
  type BrowserVideoCaptureFactories,
  createCrashableVideoStorage,
  type MediaRecorderEventLike,
} from "./index";
import { concatBytes } from "./keeper/fmp4";

const panel = vi.hoisted(() => ({
  seen: [] as unknown[],
  devices: {} as Record<string, unknown>,
}));

vi.mock("../panels/RecordRoomLiveVideo", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../panels/RecordRoomLiveVideo")>();
  return {
    RecordRoomLiveVideo: (props: RecordRoomLiveVideoProps) => {
      panel.seen.push(props);
      return <actual.RecordRoomLiveVideo {...props} {...panel.devices} />;
    },
  };
});

vi.mock("./useInputPeakDb", () => ({
  useInputPeakDb: () => ({
    levelDb: Number.NEGATIVE_INFINITY,
    peakHoldDb: Number.NEGATIVE_INFINITY,
    clipped: false,
    suspended: false,
    resume: () => undefined,
    clearClip: () => undefined,
  }),
}));

vi.mock("./monitor/useRecordMonitor", () => ({
  useRecordMonitor: () => ({ hearing: false, remoteCount: 0, error: null }),
}));

vi.mock("./keeper/graph", () => ({
  subscribeMicPcm: vi.fn(async () => ({
    stop: () => undefined,
    resume: async () => "running",
  })),
}));

vi.mock("./keeper/store", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./keeper/store")>();
  return {
    ...actual,
    createOpfsSink: vi.fn(async () => new actual.MemorySink()),
  };
});

vi.mock("../services/offlineQueue/offlineStore", () => ({
  loadRecordParticipant: vi.fn(async () => undefined),
  saveRecordParticipant: vi.fn(async () => undefined),
  clearRecordParticipant: vi.fn(async () => undefined),
}));

type Room = {
  role?: "guest" | "producer";
  upload?: boolean;
  video?: boolean;
};

const snapshot = (state: "recording" | "stopped") => ({
  session_id: "room-1",
  state,
  take_index: 0,
  recording_ms: 30_000,
  start_blockers: [],
  caps: { recorded: 4, producers: 2 },
  capabilities: ["join", "monitor", "comment", "video"],
  video_enabled: true,
  takes: [
    {
      take_index: 0,
      session_start_wall_ms: 1000,
      session_start_iso: "t",
      stopped_wall_ms: state === "stopped" ? 61_000 : null,
      pauses: [],
      consented_participant_ids: ["p_g"],
    },
  ],
  participants: [
    {
      participant_id: "p_g",
      role: "guest" as const,
      display_name: "Ava",
      connected: true,
      consented: true,
      muted: false,
      headphones_ack: true,
    },
  ],
});

let socket: { onmessage: ((ev: { data: string }) => void) | null };
const presigns: string[] = [];
const videoRequests: string[] = [];
const videoReports: unknown[] = [];

const push = (message: Record<string, unknown>) =>
  socket.onmessage?.({
    data: JSON.stringify({ plane: "record", ...message }),
  });

function stubRoom(
  { role = "guest", upload = true, video = true }: Room,
  presign: () => Promise<Response> = async () =>
    Response.json({ mode: "unavailable" }),
) {
  presigns.length = 0;
  videoRequests.length = 0;
  videoReports.length = 0;
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url = urlOf(input);
      if (url.includes("/bootstrap")) {
        return Response.json({
          mode: "record",
          kind: "record",
          token: "tok",
          role,
          session_id: "room-1",
          capabilities: ["join", "monitor", "comment", "video"],
          video_enabled: video,
          episode: { name: "Shot of Truth" },
          room: { recorded_cap: 4, producer_cap: 2 },
          build: { capture: true, monitor: true, upload },
          expires_at: null,
        });
      }
      if (url.includes("/video/segments")) {
        videoRequests.push(url);
        if (url.endsWith("/presign")) {
          presigns.push(url);
          return presign();
        }
        return Response.json({ segments: [] });
      }
      return new Response("not found", { status: 404 });
    }),
  );
  vi.stubGlobal(
    "WebSocket",
    Object.assign(
      vi.fn(function () {
        const ws = {
          readyState: 1,
          onopen: null as (() => void) | null,
          onmessage: null as ((ev: { data: string }) => void) | null,
          onclose: null,
          send: (data: string) => {
            const { command_type, payload } = JSON.parse(data);
            if (command_type === "VideoReport") videoReports.push(payload);
            if (!["Join", "Watch"].includes(command_type)) return;
            queueMicrotask(() => {
              push({ type: "Echo", participant_id: "p_g", lease: "l" });
              push({ type: "Snapshot", snapshot: snapshot("recording") });
            });
          },
          close: () => undefined,
        };
        socket = ws;
        queueMicrotask(() => ws.onopen?.());
        return ws;
      }),
      { OPEN: 1, CONNECTING: 0, CLOSING: 2, CLOSED: 3 },
    ),
  );
}

const videoProps = () => panel.seen as RecordRoomLiveVideoProps[];

const recorded = concatBytes(
  fmp4Init(),
  fmp4Fragment({ startSec: 0, durationSec: 2 }),
);

function fakeCamera(disk: boolean) {
  let recording = 0;
  const track = {
    stop: () => undefined,
    getSettings: () => ({ deviceId: "cam" }),
    addEventListener: () => undefined,
    removeEventListener: () => undefined,
  };
  const stream = {
    getTracks: () => [track],
    getVideoTracks: () => [track],
  } as unknown as MediaStream;
  const captureFactories: BrowserVideoCaptureFactories = {
    isMediaRecorderTypeSupported: (mime) => mime === "video/mp4",
    createMediaRecorder: () => {
      const recorder = {
        state: "inactive",
        ondataavailable: null as ((ev: MediaRecorderEventLike) => void) | null,
        onerror: null,
        onstop: null as (() => void) | null,
        start: () => {
          recorder.state = "recording";
          recording += 1;
        },
        stop: () => {
          if (recorder.state === "inactive") return;
          recorder.state = "inactive";
          recorder.ondataavailable?.({
            data: {
              size: recorded.length,
              arrayBuffer: async () => recorded.slice().buffer,
            },
          });
          recorder.onstop?.();
        },
      };
      return recorder;
    },
  };
  panel.devices = {
    captureFactories,
    storageBackend: disk ? createCrashableVideoStorage() : undefined,
    cameraNavigator: {
      mediaDevices: {
        getUserMedia: async () => stream,
        enumerateDevices: async () => [],
      },
    },
    preflightAdapter: {
      isNativeApp: () => false,
      probeWorkerMediaStreamTrackProcessor: async () => false,
      hasVideoEncoder: () => false,
      supportsWebCodecsH264: async () => true,
      isMediaRecorderTypeSupported: (mime: string) => mime === "video/mp4",
      probeOpfsWritable: async () => true,
      estimateStorage: async () => ({ quota: 2 ** 35, usage: 0 }),
      persistStorage: async () => true,
    },
  };
  return { recordings: () => recording };
}

async function recordThenStop(disk: boolean) {
  const camera = fakeCamera(disk);
  render(<GuestRoomApp token="tok" />);
  await userEvent.click(
    await screen.findByRole("button", { name: "Enable camera" }),
  );
  await waitFor(() => expect(camera.recordings()).toBe(1));
  act(() => push({ type: "Snapshot", snapshot: snapshot("stopped") }));
}

afterEach(() => {
  panel.seen.length = 0;
  panel.devices = {};
  vi.unstubAllGlobals();
  window.localStorage.clear();
});

describe("GuestRoomApp video wiring", () => {
  it("asks the host about video once a guest who can upload has joined", async () => {
    stubViewportShell("desktop");
    stubRoom({});
    render(<GuestRoomApp token="tok" />);
    await waitFor(() => expect(videoRequests).not.toEqual([]));
    expect(videoProps().at(-1)?.uploader).not.toBeNull();
  });

  it.each<[string, Room]>([
    ["video is off", { video: false }],
    ["the viewer is a producer", { role: "producer" }],
    ["the build cannot upload", { upload: false }],
  ])("sends no video request when %s", async (_name, room) => {
    stubViewportShell("desktop");
    stubRoom(room);
    render(<GuestRoomApp token="tok" />);
    if (room.role === "producer") {
      await userEvent.type(
        await screen.findByRole("textbox", { name: "Your name" }),
        "Pat",
      );
      await userEvent.click(
        await screen.findByRole("button", { name: "Join to listen" }),
      );
    }
    await waitFor(() =>
      expect(videoProps().at(-1)?.snapshot?.session_id).toBe("room-1"),
    );
    expect(videoRequests).toEqual([]);
  });

  it("tells the room that the camera is recorded, then how much video is left", async () => {
    stubViewportShell("desktop");
    stubRoom({});
    await recordThenStop(false);
    await waitFor(() =>
      expect(videoReports.at(-1)).toEqual({
        take_index: 0,
        left_bytes: recorded.length,
      }),
    );
    expect(videoReports[0]).toEqual({ take_index: 0, left_bytes: null });
  });

  it("Finish sending asks the host again for a held segment", async () => {
    stubViewportShell("desktop");
    stubRoom({});
    await recordThenStop(false);
    await waitFor(() => expect(presigns).toHaveLength(1));
    await userEvent.click(await screen.findByRole("button", { name: "Done" }));
    await userEvent.click(
      screen.getByRole("button", { name: "Finish sending" }),
    );
    await waitFor(() => expect(presigns).toHaveLength(2));
  });

  it.each([
    [true, "Some of your video is still on this device and hasn't been sent."],
    [false, "Some of your video wasn't sent and is gone."],
  ])(
    "after leaving mid-send (kept on disk: %s) says so",
    async (disk, line) => {
      stubViewportShell("desktop");
      stubRoom({}, () => new Promise<Response>(() => undefined));
      await recordThenStop(disk);
      await waitFor(() => expect(presigns).toHaveLength(1));
      await userEvent.click(
        await screen.findByRole("button", { name: "Done" }),
      );
      await userEvent.click(
        screen.getByRole("button", { name: "Leave anyway" }),
      );
      await waitFor(() => expect(document.body.textContent).toContain(line));
      expect(document.body.textContent).not.toContain("close this page");
    },
  );
});
