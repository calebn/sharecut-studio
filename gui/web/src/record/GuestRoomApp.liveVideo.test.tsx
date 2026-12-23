import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import { stubViewportShell } from "../test/viewportShell";
import { GuestRoomApp } from "./GuestRoomApp";

const uploadOverride = vi.hoisted(() => ({
  value: null as null | {
    uploading: boolean;
    pending: boolean;
    total?: number;
    fileAck?: boolean;
  },
}));

vi.mock("./upload/useRecordUpload", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("./upload/useRecordUpload")>();
  return {
    ...actual,
    useRecordUpload: (
      ...args: Parameters<typeof actual.useRecordUpload>
    ): ReturnType<typeof actual.useRecordUpload> => {
      const result = actual.useRecordUpload(...args);
      if (!uploadOverride.value) return result;
      return {
        ...result,
        uploading: uploadOverride.value.uploading,
        pending: uploadOverride.value.pending,
        ...(uploadOverride.value.total !== undefined
          ? { total: uploadOverride.value.total }
          : {}),
        ...(uploadOverride.value.fileAck !== undefined
          ? { fileAck: uploadOverride.value.fileAck }
          : {}),
      };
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

const BASE_BOOTSTRAP = {
  mode: "record",
  kind: "record",
  token: "guest-tok",
  role: "guest",
  session_id: "room-vid-1",
  capabilities: ["join", "monitor", "comment"],
  episode: { name: "Shot of Truth" },
  room: { recorded_cap: 4, producer_cap: 2 },
  build: { capture: true, monitor: true, upload: false },
  expires_at: null,
};

const BASE_SNAPSHOT = {
  session_id: "room-vid-1",
  state: "recording" as const,
  take_index: 0,
  recording_ms: 1200,
  start_blockers: [],
  caps: { recorded: 4, producers: 2 },
  participants: [
    {
      participant_id: "p_host",
      role: "host" as const,
      display_name: "Host",
      connected: true,
      consented: true,
      muted: false,
      headphones_ack: true,
    },
    {
      participant_id: "p_g",
      role: "guest" as const,
      display_name: "Ava",
      connected: true,
      consented: true,
      muted: false,
      headphones_ack: true,
    },
    {
      participant_id: "p_drop",
      role: "guest" as const,
      display_name: "Dropped Peer",
      connected: false,
      consented: true,
      muted: false,
      headphones_ack: true,
    },
  ],
};

class LiveVideoSocket {
  static OPEN = 1;
  readyState = LiveVideoSocket.OPEN;
  onopen: (() => void) | null = null;
  onmessage: ((ev: { data: string }) => void) | null = null;
  onclose: ((ev: { code: number }) => void) | null = null;
  sent: string[] = [];

  send(data: string) {
    this.sent.push(data);
    const msg = JSON.parse(data) as { command_type?: string };
    if (msg.command_type !== "Join") return;
    queueMicrotask(() => {
      this.onmessage?.({
        data: JSON.stringify({
          plane: "record",
          type: "Echo",
          participant_id: "p_g",
          lease: "lease-1",
        }),
      });
      this.onmessage?.({
        data: JSON.stringify({
          plane: "record",
          type: "Snapshot",
          snapshot: BASE_SNAPSHOT,
        }),
      });
    });
  }

  close() {}
}

function stubRoom(
  bootstrap: Record<string, unknown>,
  snapshotOverride: Record<string, unknown> = BASE_SNAPSHOT,
) {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (input: RequestInfo | URL) => {
      const url =
        typeof input === "string"
          ? input
          : input instanceof URL
            ? input.href
            : input.url;
      if (url.includes("/bootstrap")) {
        return new Response(JSON.stringify(bootstrap), { status: 200 });
      }
      return new Response("not found", { status: 404 });
    }),
  );
  const ctor = Object.assign(
    vi.fn(function () {
      const ws = new LiveVideoSocket();
      const origSend = ws.send.bind(ws);
      ws.send = (data: string) => {
        const msg = JSON.parse(data) as { command_type?: string };
        if (msg.command_type !== "Join") return;
        if (snapshotOverride === BASE_SNAPSHOT) {
          origSend(data);
          return;
        }
        queueMicrotask(() => {
          ws.onmessage?.({
            data: JSON.stringify({
              plane: "record",
              type: "Echo",
              participant_id: "p_g",
              lease: "lease-1",
            }),
          });
          ws.onmessage?.({
            data: JSON.stringify({
              plane: "record",
              type: "Snapshot",
              snapshot: snapshotOverride,
            }),
          });
        });
      };
      queueMicrotask(() => ws.onopen?.());
      return ws;
    }),
    { OPEN: 1, CONNECTING: 0, CLOSING: 2, CLOSED: 3 },
  );
  vi.stubGlobal("WebSocket", ctor);
}

describe("GuestRoomApp live video wiring (VID-16 Slice 2)", () => {
  beforeEach(() => {
    stubViewportShell("desktop");
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.useRealTimers();
    uploadOverride.value = null;
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    window.localStorage.clear();
  });

  it("renders zero live video UI and performs zero video storage reads when capability or PODCAST_VIDEO is off", async () => {
    const getItemSpy = vi.spyOn(Storage.prototype, "getItem");
    const setItemSpy = vi.spyOn(Storage.prototype, "setItem");

    // Even if snapshot carries video_enabled: true, missing "video" in bootstrap.capabilities blocks video.
    stubRoom(
      { ...BASE_BOOTSTRAP, video_enabled: true },
      { ...BASE_SNAPSHOT, video_enabled: true },
    );
    const { unmount } = render(
      <GuestRoomApp token="guest-tok-cap-off" videoEnabled={true} />,
    );
    await screen.findByText("Shot of Truth");
    expect(
      screen.queryByRole("region", { name: "Live room video" }),
    ).toBeNull();
    expect(
      getItemSpy.mock.calls.filter(([k]) =>
        String(k).startsWith("sharecut:record-live-video-mode:"),
      ),
    ).toEqual([]);
    expect(
      setItemSpy.mock.calls.filter(([k]) =>
        String(k).startsWith("sharecut:record-live-video-mode:"),
      ),
    ).toEqual([]);
    unmount();

    stubRoom({
      ...BASE_BOOTSTRAP,
      capabilities: ["join", "monitor", "comment", "video"],
      video_enabled: false,
    });
    render(<GuestRoomApp token="guest-tok-flag-off" />);
    await screen.findByText("Shot of Truth");
    expect(
      screen.queryByRole("region", { name: "Live room video" }),
    ).toBeNull();
    expect(
      getItemSpy.mock.calls.filter(([k]) =>
        String(k).startsWith("sharecut:record-live-video-mode:"),
      ),
    ).toEqual([]);
  });

  it("mounts RecordLiveVideoPanel, keeps disconnected peers audio-only, toggles local camera mode, and passes axe", async () => {
    stubRoom({
      ...BASE_BOOTSTRAP,
      capabilities: ["join", "monitor", "comment", "video"],
      video_enabled: true,
    });
    const { container } = render(<GuestRoomApp token="guest-tok" />);

    const videoSection = await screen.findByRole("region", {
      name: "Live room video",
    });
    expect(videoSection).toBeTruthy();
    expect(screen.getByText("360p15")).toBeTruthy();
    expect(screen.getByText("Camera off")).toBeTruthy();
    expect(screen.getByRole("button", { name: "Enable camera" })).toBeTruthy();

    await expectNoA11yViolations(container);

    const user = userEvent.setup();
    await user.click(screen.getByRole("radio", { name: "Audio only" }));
    await waitFor(() => {
      expect(
        window.localStorage.getItem(
          "sharecut:record-live-video-mode:session:room-vid-1:p_g",
        ),
      ).toBe("audio_only");
    });
  });

  it("keeps live video on while the room socket is only silent", async () => {
    stubRoom({
      ...BASE_BOOTSTRAP,
      capabilities: ["join", "monitor", "comment", "video"],
      video_enabled: true,
    });
    render(<GuestRoomApp token="guest-tok-quiet" />);
    expect(await screen.findByText("360p15")).toBeTruthy();
    const socket = vi.mocked(WebSocket).mock.results[0]
      ?.value as LiveVideoSocket;
    vi.useFakeTimers();
    await act(async () => {
      socket.onmessage?.({
        data: JSON.stringify({ plane: "record", type: "Keepalive" }),
      });
    });
    await act(() => vi.advanceTimersByTimeAsync(11_000));
    expect(screen.getAllByText(/Reconnecting…$/).length).toBeGreaterThan(0);
    expect(screen.getByText("360p15")).toBeTruthy();
  });

  it("forwards guest audio upload activity into RecordRoomLiveVideo for S13 priority", async () => {
    uploadOverride.value = { uploading: true, pending: false };
    stubRoom({
      ...BASE_BOOTSTRAP,
      capabilities: ["join", "monitor", "comment", "video"],
      video_enabled: true,
    });
    const { container } = render(<GuestRoomApp token="guest-tok-upload" />);

    expect(
      await screen.findByRole("region", { name: "Live room video" }),
    ).toBeTruthy();
    expect(await screen.findByText("Audio upload priority")).toBeTruthy();

    await expectNoA11yViolations(container);
  });

  it("does not trigger Audio upload priority from bare pending when total === 0", async () => {
    uploadOverride.value = {
      uploading: false,
      pending: true,
      total: 0,
      fileAck: false,
    };
    stubRoom({
      ...BASE_BOOTSTRAP,
      capabilities: ["join", "monitor", "comment", "video"],
      video_enabled: true,
    });
    render(<GuestRoomApp token="guest-tok-bare-pending" />);

    expect(
      await screen.findByRole("region", { name: "Live room video" }),
    ).toBeTruthy();
    expect(screen.queryByText("Audio upload priority")).toBeNull();
  });

  it("shows video-aware JoinSheet consent copy only when both PODCAST_VIDEO and room video capability are enabled", async () => {
    const waitingUnconsented = {
      ...BASE_SNAPSHOT,
      state: "lobby" as const,
      participants: BASE_SNAPSHOT.participants.map((p) =>
        p.participant_id === "p_g" ? { ...p, consented: null } : p,
      ),
    };

    // 1. Video-capable room: video consent copy + Details, passes axe.
    stubRoom(
      {
        ...BASE_BOOTSTRAP,
        capabilities: ["join", "monitor", "comment", "video"],
        video_enabled: true,
      },
      waitingUnconsented,
    );
    const { container, unmount } = render(
      <GuestRoomApp token="guest-tok-consent-video" />,
    );
    expect(
      await screen.findByText(
        /Your audio and camera \(when on\) are recorded in full quality on this device/,
      ),
    ).toBeInTheDocument();
    const user = userEvent.setup();
    await user.click(screen.getByRole("button", { name: "Details" }));
    expect(
      screen.getByText(
        /Your audio and camera video \(when your camera is on\) are saved on this device first/,
      ),
    ).toBeInTheDocument();
    await expectNoA11yViolations(container);
    unmount();

    // 2. Missing "video" capability: keeps exact audio-only consent copy.
    stubRoom(
      {
        ...BASE_BOOTSTRAP,
        capabilities: ["join", "monitor", "comment"],
        video_enabled: true,
      },
      waitingUnconsented,
    );
    const capOff = render(
      <GuestRoomApp token="guest-tok-consent-cap-off" videoEnabled={true} />,
    );
    expect(
      await screen.findByText(
        /You'll be recorded in full quality on this device/,
      ),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Details" }));
    expect(
      screen.getByText(/Your audio is saved on this device first/),
    ).toBeInTheDocument();
    capOff.unmount();

    // 3. PODCAST_VIDEO disabled: keeps exact audio-only consent copy.
    stubRoom(
      {
        ...BASE_BOOTSTRAP,
        capabilities: ["join", "monitor", "comment", "video"],
        video_enabled: false,
      },
      waitingUnconsented,
    );
    render(<GuestRoomApp token="guest-tok-consent-flag-off" />);
    expect(
      await screen.findByText(
        /You'll be recorded in full quality on this device/,
      ),
    ).toBeInTheDocument();
  });
});
