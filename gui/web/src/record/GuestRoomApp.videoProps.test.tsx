import { act, render, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { RecordRoomLiveVideoProps } from "../panels/RecordRoomLiveVideo";
import { urlOf } from "../test/urlOf";
import { stubViewportShell } from "../test/viewportShell";
import { GuestRoomApp } from "./GuestRoomApp";

const seen = vi.hoisted(() => [] as unknown[]);

vi.mock("../panels/RecordRoomLiveVideo", () => ({
  RecordRoomLiveVideo: (props: unknown) => {
    seen.push(props);
    return null;
  },
}));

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

const snapshot = (recordingMs: number) => ({
  session_id: "room-1",
  state: "recording" as const,
  take_index: 0,
  recording_ms: recordingMs,
  start_blockers: [],
  caps: { recorded: 4, producers: 2 },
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

const push = (message: Record<string, unknown>) =>
  socket.onmessage?.({
    data: JSON.stringify({ plane: "record", ...message }),
  });

function stubRoom(upload: boolean) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) =>
      urlOf(input).includes("/bootstrap")
        ? new Response(
            JSON.stringify({
              mode: "record",
              kind: "record",
              token: "tok",
              role: "guest",
              session_id: "room-1",
              capabilities: ["join", "monitor", "comment", "video"],
              video_enabled: true,
              episode: { name: "Shot of Truth" },
              room: { recorded_cap: 4, producer_cap: 2 },
              build: { capture: true, monitor: true, upload },
              expires_at: null,
            }),
            { status: 200 },
          )
        : new Response("not found", { status: 404 }),
    ),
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
            if (JSON.parse(data).command_type !== "Join") return;
            queueMicrotask(() => {
              push({ type: "Echo", participant_id: "p_g", lease: "l" });
              push({ type: "Snapshot", snapshot: snapshot(1000) });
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

const videoProps = () => seen as RecordRoomLiveVideoProps[];

describe("GuestRoomApp video props", () => {
  afterEach(() => {
    seen.length = 0;
    vi.unstubAllGlobals();
    window.localStorage.clear();
  });

  it("passes a received time only with the snapshot it belongs to", async () => {
    stubViewportShell("desktop");
    stubRoom(true);
    render(<GuestRoomApp token="tok" />);
    const last = () => videoProps().at(-1);
    await waitFor(() =>
      expect(last()?.snapshotReceivedAtMs).toEqual(expect.any(Number)),
    );
    const firstAt = last()?.snapshotReceivedAtMs as number;

    act(() => push({ type: "Snapshot", snapshot: snapshot(5000) }));
    await waitFor(() => {
      expect(last()?.snapshot?.recording_ms).toBe(5000);
      expect(last()?.snapshotReceivedAtMs).toEqual(expect.any(Number));
    });
    const next = videoProps().filter((p) => p.snapshot?.recording_ms === 5000);
    expect(next[0]?.snapshotReceivedAtMs ?? null).toBeNull();
    for (const props of next) {
      expect(props.snapshotReceivedAtMs ?? null).not.toBe(firstAt);
    }
    expect(last()?.keepSegmentRecords).toBe(true);
  });

  it("asks for no segment records when the build cannot upload", async () => {
    stubViewportShell("desktop");
    stubRoom(false);
    render(<GuestRoomApp token="tok" />);
    await waitFor(() => expect(videoProps().length).toBeGreaterThan(0));
    expect(videoProps().at(-1)?.keepSegmentRecords).toBe(false);
  });
});
