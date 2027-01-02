import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations, expectOutsideLiveRegions } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import { stubViewportShell } from "../test/viewportShell";
import { GuestRoomApp } from "./GuestRoomApp";
import { roomToneClock } from "./roomTone";
import type { LocalKeeper } from "./upload/useLocalKeeper";
import type { RecordUploadProgress } from "./upload/useRecordUpload";
import type { GuestRoom } from "./useGuestRoom";
import { NO_OUTPUT } from "./useOutputDevice";

const current = vi.hoisted(() => ({ room: null as unknown }));
vi.mock("./useGuestRoom", () => ({
  useGuestRoom: () => current.room,
  useRecordBootstrap: () => {
    const room = current.room as {
      bootstrap?: unknown;
      bootError?: unknown;
    } | null;
    return {
      bootstrap: room?.bootstrap ?? null,
      failure: room?.bootError ?? null,
    };
  },
}));

const speech = vi.hoisted(() => ({ heard: false, calls: [] as unknown[][] }));
vi.mock("./useMutedSpeech", () => ({
  useMutedSpeech: (...args: unknown[]) => {
    speech.calls.push(args);
    return speech.heard;
  },
}));

const me = recordParticipant({ participant_id: "p_g", display_name: "Ava" });
const host = recordParticipant({
  participant_id: "p_host",
  role: "host",
  display_name: "Hana",
});

const idleUpload: RecordUploadProgress = {
  acked: 0,
  total: 0,
  takes: new Map(),
  remote: [],
  fileAck: false,
  notRecorded: null,
  landed: false,
  landFailed: false,
  reclaimFailed: false,
  uploading: false,
  pending: false,
  recoverable: false,
  segments: [],
  error: null,
  outage: {},
  retrying: false,
};

type Overrides = {
  bootstrap?: Partial<GuestRoom["bootstrap"]>;
  snapshot?: Partial<ReturnType<typeof recordSnapshot>>;
  me?: typeof me;
  producer?: boolean;
  connected?: boolean;
  error?: string | null;
  failure?: { code: string } | null;
  mic?: Partial<GuestRoom["mic"]>;
  output?: Partial<GuestRoom["output"]>;
  deviceId?: string;
  keeper?: Partial<GuestRoom["keeper"]>;
  upload?: Partial<RecordUploadProgress>;
  takeClipping?: GuestRoom["takeClipping"];
  takeClippings?: GuestRoom["takeClippings"];
  keeperActions?: Partial<GuestRoom["keeperActions"]>;
  left?: boolean;
  leaseFresh?: boolean;
  accessEnded?: boolean;
  removed?: boolean;
  roomTone?: Partial<GuestRoom["roomTone"]>;
  captureSettled?: boolean;
  localRecording?: boolean;
  localSegments?: number | null;
  localUnreadable?: boolean;
  local?: LocalKeeper;
  sinkError?: string | null;
};

function localKeeperOf(over: Overrides): LocalKeeper {
  const segments = over.localSegments === undefined ? 0 : over.localSegments;
  if (segments === null) {
    return over.localUnreadable ? { kind: "unreadable" } : { kind: "unknown" };
  }
  const take = (over.snapshot?.take_index ?? 0) as number;
  return {
    kind: "read",
    found: over.localRecording ?? false,
    settled: true,
    takes: new Map(
      segments > 0
        ? [
            [
              take,
              { segments, spans: [], unsent: over.localRecording ?? false },
            ],
          ]
        : [],
    ),
  };
}

function ackedTakes(segments: number, take = 0) {
  return new Map([[take, { segments, acked: true, landed: false }]]);
}

function fakeRoom(over: Overrides = {}) {
  const self = over.me ?? me;
  const room = {
    bootstrap: {
      build: { capture: true, monitor: false, upload: true },
      ...over.bootstrap,
    },
    bootError: null,
    producer: over.producer ?? false,
    episodeName: "Shot of Truth",
    snapshot: recordSnapshot({
      session_id: "room1",
      state: "recording",
      recording_ms: 1000,
      participants: [host, self],
      ...over.snapshot,
    }),
    me: self,
    send: vi.fn(() => true),
    connected: over.connected ?? true,
    linked: over.connected ?? true,
    consented: self.consented ?? null,
    declineHere: vi.fn(),
    clearDecline: vi.fn(),
    error: over.error ?? null,
    failure: over.failure ?? null,
    clearError: vi.fn(),
    accessEnded: over.accessEnded ?? false,
    inviteClosed: false,
    removed: over.removed ?? false,
    removedSend: { phase: { kind: "none" }, found: null, retry: vi.fn() },
    mic: {
      status: "granted",
      request: vi.fn(),
      retry: vi.fn(),
      stream: {} as MediaStream,
      devices: [],
      error: null,
      settingsWarning: null,
      lost: false,
      staleDeviceId: null,
      pending: false,
      promptSlow: false,
      ...over.mic,
    },
    staleMic: false,
    sink: {},
    sinkError: over.sinkError ?? null,
    storageRequired: true,
    retryStorage: vi.fn(),
    keeper: {
      recordingLocally: true,
      finalizing: false,
      error: null,
      noAudio: false,
      micCheckFailed: false,
      checkMic: vi.fn(),
      retry: vi.fn(),
      ...over.keeper,
    },
    monitor: {
      hearing: false,
      remoteCount: 0,
      error: null as string | null,
      levels: {},
      retry: vi.fn(),
    },
    output: { ...NO_OUTPUT, ...over.output },
    upload: { ...idleUpload, ...over.upload },
    takeClipping: over.takeClipping ?? null,
    takeClippings: over.takeClippings ?? {},
    keeperActions: {
      busy: false,
      downloaded: false,
      error: null,
      notice: null,
      recover: vi.fn(),
      ...over.keeperActions,
    },
    roomTone: {
      status: "idle",
      delivery: "device",
      error: null,
      captureReady: false,
      record: vi.fn(),
      clock: roomToneClock(0),
      endEarly: vi.fn(),
      cancel: vi.fn(),
      ...over.roomTone,
    },
    liveComments: {
      note: "",
      setNote: vi.fn(),
      postMarker: vi.fn(),
      postNote: vi.fn(),
      submitNote: vi.fn(),
    },
    captureSettled: over.captureSettled ?? true,
    localRecording: over.localRecording ?? false,
    local: over.local ?? localKeeperOf(over),
    recordedHere: false,
    localUnreadable: over.localUnreadable ?? false,
    name: "Ava",
    setName: vi.fn(),
    headphones: "on",
    setHeadphones: vi.fn(),
    deviceId: over.deviceId ?? "",
    setDeviceId: vi.fn(),
    producerJoined: true,
    setProducerJoined: vi.fn(),
    resumeUpload: vi.fn(),
    resumeVideo: vi.fn(),
    left: over.left ?? false,
    leaseFresh: over.leaseFresh ?? false,
    leave: vi.fn(),
  };
  current.room = room;
  return room;
}

const stopped = { state: "stopped" as const, take_index: 0 };
beforeEach(() => {
  vi.spyOn(window, "close").mockImplementation(() => undefined);
  speech.heard = false;
  speech.calls = [];
  current.room = null;
});

const leave = () => screen.getByRole("button", { name: "Leave room" });

describe("GuestRoomApp in the room", () => {
  it("holds Leave until the stopped take is file-ACK'd", () => {
    fakeRoom({
      snapshot: stopped,
      localSegments: 1,
      upload: {
        acked: 1,
        total: 3,
        uploading: true,
        takes: new Map([[0, { segments: 1, acked: false, landed: false }]]),
      },
    });
    render(<GuestRoomApp token="t" />);
    expect(leave()).toHaveAttribute("aria-disabled", "true");
    expectTip(leave(), "Your recording is still saving");
    expect(screen.getByText("Saving · 33%")).toBeInTheDocument();
  });

  it("keeps own saving progress indeterminate until both local slots count", () => {
    const base = { snapshot: stopped, localSegments: 2 };
    const upload = {
      acked: 1,
      total: 1,
      takes: new Map([[0, { segments: 1, acked: false, landed: false }]]),
      pending: true,
    };
    fakeRoom({ ...base, upload });
    const { rerender } = render(<GuestRoomApp token="t" />);
    expect(screen.getByText("Saving · 0 of 1")).toBeInTheDocument();
    expect(
      screen.getByText("Saving · 0 of 1 · keep this page open"),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("group", { name: /^Ava, you, Saving$/ }),
    ).toBeInTheDocument();
    expect(leave()).toHaveAttribute("aria-disabled", "true");
    fakeRoom({
      ...base,
      upload: {
        ...upload,
        acked: 2,
        total: 2,
        takes: new Map([[0, { segments: 2, acked: false, landed: false }]]),
      },
    });
    rerender(<GuestRoomApp token="t" />);
    expect(screen.getByText("Saving · 100%")).toBeInTheDocument();
    expect(
      screen.getByRole("group", { name: /^Ava, you, Saving 100%$/ }),
    ).toBeInTheDocument();
    expect(leave()).toHaveAttribute("aria-disabled", "true");
    fakeRoom({
      ...base,
      upload: {
        ...upload,
        acked: 2,
        total: 2,
        takes: ackedTakes(2),
        fileAck: true,
      },
    });
    rerender(<GuestRoomApp token="t" />);
    expect(screen.getByRole("button", { name: "Done" })).toBeInTheDocument();
  });

  it("holds Leave while the server has the file and the device count is not known yet", () => {
    fakeRoom({
      snapshot: stopped,
      localSegments: null,
      upload: { acked: 3, total: 3, fileAck: true },
    });
    render(<GuestRoomApp token="t" />);
    expect(
      screen.getByText("Saving · 0 of 1 · keep this page open"),
    ).toBeInTheDocument();
    expect(leave()).toHaveAttribute("aria-disabled", "true");
    expectTip(leave(), "Your recording is still saving");
  });

  it("does not hold Leave on the device count before the server has the file", () => {
    fakeRoom({
      snapshot: {
        ...stopped,
        takes: [
          {
            take_index: 0,
            session_start_wall_ms: 1000,
            session_start_iso: "t",
            stopped_wall_ms: 61_000,
            pauses: [],
            consented_participant_ids: ["p_g"],
          },
        ],
      },
      localSegments: null,
      upload: { acked: 0, total: 0, fileAck: false, uploading: false },
    });
    render(<GuestRoomApp token="t" />);
    expect(screen.getAllByText(/^Saving · /).length).toBeGreaterThan(0);
    expect(leave()).not.toHaveAttribute("aria-disabled");
  });

  describe("a guest whose device count is unreadable", () => {
    const SINK_FAILED = "This device couldn't save the recording.";
    const savedPass = {
      acked: 3,
      total: 3,
      fileAck: true,
      takes: ackedTakes(3),
    };
    const took = {
      ...stopped,
      takes: [
        {
          take_index: 0,
          session_start_wall_ms: 1000,
          session_start_iso: "t",
          stopped_wall_ms: 61_000,
          pauses: [],
          consented_participant_ids: ["p_g"],
        },
      ],
    };
    const unreadable = {
      snapshot: took,
      localSegments: null,
      localUnreadable: true,
    };

    it("reads Saved once the server has every segment, and lets Leave go", async () => {
      const room = fakeRoom({ ...unreadable, upload: savedPass });
      render(<GuestRoomApp token="t" />);
      expect(
        screen.getByText("Saved to project. You can close this page."),
      ).toBeInTheDocument();
      expect(screen.getAllByText("Saved").length).toBeGreaterThan(0);
      expect(screen.queryByText("Couldn't save")).toBeNull();
      expect(screen.queryByText("Saving stopped")).toBeNull();
      expect(
        screen.queryByRole("button", { name: "Resume saving" }),
      ).toBeNull();
      expect(screen.queryByRole("button", { name: "Leave room" })).toBeNull();
      await userEvent.click(screen.getByRole("button", { name: "Done" }));
      expect(room.leave).toHaveBeenCalledOnce();
    });

    it("keeps saving while the capture is still finishing", () => {
      fakeRoom({ ...unreadable, captureSettled: false, upload: savedPass });
      render(<GuestRoomApp token="t" />);
      expect(screen.queryByText("Couldn't save")).toBeNull();
      expect(screen.queryByText("Saving stopped")).toBeNull();
      expect(screen.queryByRole("button", { name: "Done" })).toBeNull();
      expect(
        screen.queryByText("Saved to project. You can close this page."),
      ).toBeNull();
    });

    it("raises no saving alert for an upload error once the take is saved", () => {
      fakeRoom({
        ...unreadable,
        upload: { ...savedPass, error: "Network error" },
      });
      render(<GuestRoomApp token="t" />);
      expect(screen.queryByText("Saving stopped.")).toBeNull();
      expect(screen.queryByText("Couldn't save")).toBeNull();
      expect(screen.getAllByText("Saved").length).toBeGreaterThan(0);
    });

    it("raises the saving alert for an upload error while the take is still finishing", () => {
      fakeRoom({
        ...unreadable,
        captureSettled: false,
        upload: { ...savedPass, error: "Network error" },
      });
      render(<GuestRoomApp token="t" />);
      expect(screen.getByText("Saving stopped.")).toBeInTheDocument();
    });

    it("raises no storage alert once the take is saved", () => {
      fakeRoom({ ...unreadable, sinkError: "disk", upload: savedPass });
      render(<GuestRoomApp token="t" />);
      expect(screen.queryByText(SINK_FAILED)).toBeNull();
      expect(screen.getAllByText("Saved").length).toBeGreaterThan(0);
    });

    it("keeps the storage alert for a guest whose take is not saved", () => {
      fakeRoom({
        ...unreadable,
        sinkError: "disk",
        upload: {
          ...savedPass,
          fileAck: false,
          takes: new Map([[0, { segments: 3, acked: false, landed: false }]]),
        },
      });
      render(<GuestRoomApp token="t" />);
      expect(screen.getByText(SINK_FAILED)).toBeInTheDocument();
    });

    it.each([
      ["a paused take", { snapshot: { ...took, state: "paused" as const } }],
      [
        "a take still recording",
        { snapshot: { ...took, state: "recording" as const } },
      ],
      ["a take whose capture is still finishing", { captureSettled: false }],
      ["a scan that is still pending", { localUnreadable: false }],
    ])("keeps the storage alert for %s", (_name, over) => {
      fakeRoom({
        ...unreadable,
        ...over,
        sinkError: "disk",
        upload: savedPass,
      });
      render(<GuestRoomApp token="t" />);
      expect(screen.getByText(SINK_FAILED)).toBeInTheDocument();
      expect(screen.queryAllByText("Saved")).toHaveLength(0);
    });

    it.each([
      ["a stopped take", took],
      ["a paused take", { ...took, state: "paused" as const }],
      ["a take still recording", { ...took, state: "recording" as const }],
    ])(
      "keeps the storage alert for a readable acknowledged count on %s",
      (_name, snapshot) => {
        fakeRoom({
          snapshot,
          localSegments: 3,
          sinkError: "disk",
          upload: savedPass,
        });
        render(<GuestRoomApp token="t" />);
        expect(screen.getByText(SINK_FAILED)).toBeInTheDocument();
      },
    );

    it("keeps the live copy of an unsaved guest, with no failure word and Leave released", () => {
      fakeRoom({
        ...unreadable,
        upload: { acked: 0, total: 0, fileAck: false },
      });
      render(<GuestRoomApp token="t" />);
      expect(screen.getAllByText(/^Saving · 0 of 1/).length).toBeGreaterThan(0);
      expect(screen.queryByText("Couldn't save")).toBeNull();
      expect(screen.queryByText("Saving stopped")).toBeNull();
      expect(
        screen.queryByText("Saved to project. You can close this page."),
      ).toBeNull();
      expect(leave()).not.toHaveAttribute("aria-disabled");
    });

    it("does not read an acknowledgement the pass gave without seeing a segment as saved", () => {
      fakeRoom({
        ...unreadable,
        upload: { acked: 0, total: 1, fileAck: true },
      });
      render(<GuestRoomApp token="t" />);
      expect(screen.queryByText("Couldn't save")).toBeNull();
      expect(
        screen.queryByText("Saved to project. You can close this page."),
      ).toBeNull();
    });

    it("names a stopped take without claiming it is saved to a producer", () => {
      fakeRoom({
        ...unreadable,
        producer: true,
        me: { ...me, role: "producer" },
        upload: savedPass,
      });
      render(<GuestRoomApp token="t" />);
      expect(
        screen.getByText("Recording ended.").closest(".sys-pill"),
      ).toHaveAttribute("data-state", "not-yet");
      expect(document.title).toBe("Recording ended. | Shot of Truth");
      expect(screen.queryByText("Saved")).toBeNull();
      expect(
        screen.queryByText("Saved to project. You can close this page."),
      ).toBeNull();
      expect(screen.queryByRole("button", { name: "Done" })).toBeNull();
    });

    it("leaves watch mode unaffected", () => {
      fakeRoom({
        snapshot: { ...took, state: "recording" as const },
        producer: true,
        me: { ...me, role: "producer" },
        localSegments: null,
        localUnreadable: true,
        sinkError: "disk",
        upload: { ...savedPass, error: "Network error" },
      });
      render(<GuestRoomApp token="t" />);
      expect(screen.queryAllByText("Saved")).toHaveLength(0);
      expect(screen.queryByRole("button", { name: "Done" })).toBeNull();
      expect(screen.queryByText("Saving stopped.")).toBeNull();
    });
  });

  it("holds Leave during a take and says why on press", async () => {
    const room = fakeRoom();
    render(<GuestRoomApp token="t" />);
    expect(leave()).toHaveAttribute("aria-disabled", "true");
    await userEvent.click(leave());
    expect(
      screen.getByText("You can leave after this take.", {
        selector: ".sys-dock-hint",
      }),
    ).toBeInTheDocument();
    expect(room.leave).not.toHaveBeenCalled();
  });

  it("Leave in the waiting room leaves the room", async () => {
    const room = fakeRoom({ snapshot: { state: "lobby" } });
    const { rerender } = render(<GuestRoomApp token="t" />);
    expect(leave()).not.toHaveAttribute("aria-disabled");
    await userEvent.click(leave());
    expect(room.leave).toHaveBeenCalledOnce();
    (current.room as { left: boolean }).left = true;
    rerender(<GuestRoomApp token="t" />);
    expect(
      screen.getByRole("heading", { name: "You left the room" }),
    ).toBeInTheDocument();
    expect(screen.getByText("You can close this page.")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Join again" }),
    ).toBeInTheDocument();
  });

  it("moves focus to You left the room, and to the room's title after Join again", async () => {
    fakeRoom({ snapshot: { state: "lobby" } });
    const { rerender } = render(<GuestRoomApp token="t" />);
    await userEvent.click(leave());
    (current.room as { left: boolean }).left = true;
    rerender(<GuestRoomApp token="t" />);
    expect(
      screen.getByRole("heading", { name: "You left the room" }),
    ).toHaveFocus();
    const loading = fakeRoom({ snapshot: { state: "lobby" } });
    (loading as { bootstrap: unknown }).bootstrap = null;
    await userEvent.click(screen.getByRole("button", { name: "Join again" }));
    expect(screen.getByRole("heading", { level: 1 })).toHaveFocus();
    fakeRoom({ snapshot: { state: "lobby" } });
    rerender(<GuestRoomApp token="t" />);
    expect(leave()).toBeInTheDocument();
    const title = screen.getByRole("heading", { level: 1 });
    expect(title).toHaveFocus();
    // A browser drops focus to the page when a focused element stops being
    // focusable; jsdom does not, so the attribute is what pins it here.
    expect(title).toHaveAttribute("tabindex", "-1");
  });

  it("offers Retry when the guest can't hear the room", async () => {
    const room = fakeRoom();
    room.monitor.error = "Signal lost";
    render(<GuestRoomApp token="t" />);
    expect(
      screen.getByText("You can't hear the room. Recording is fine."),
    ).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Retry" }));
    expect(room.monitor.retry).toHaveBeenCalledOnce();
  });

  it("names both local gaps after successful uploads and on the exit screen", () => {
    fakeRoom({
      snapshot: { ...stopped, take_index: 1 },
      localSegments: 1,
      keeper: { incompleteTakes: [0, 1] },
      upload: {
        acked: 6,
        total: 6,
        fileAck: true,
        landed: true,
        takes: new Map([...ackedTakes(1), ...ackedTakes(1, 1)]),
      },
    });
    const { rerender } = render(<GuestRoomApp token="t" />);
    expect(
      screen.getAllByText(
        /Some of your recording is missing from takes 1 and 2/,
      )[0],
    ).toBeVisible();
    expect(document.title).toContain("Some recording missing");
    (current.room as { left: boolean }).left = true;
    rerender(<GuestRoomApp token="t" />);
    expect(
      screen.getByText(/Part of your audio is missing from takes 1 and 2/),
    ).toBeVisible();
  });

  it("shows Part missing after a guest's entire file arrived with a capture gap", () => {
    fakeRoom({
      snapshot: stopped,
      localSegments: 1,
      keeper: { incompleteTakes: [0] },
      upload: {
        acked: 3,
        total: 3,
        fileAck: true,
        landed: true,
        takes: ackedTakes(1),
      },
    });
    const { rerender } = render(<GuestRoomApp token="t" />);
    expect(screen.getAllByText("Part missing")[0]).toBeVisible();
    expect(screen.getByRole("button", { name: "Done" })).toBeVisible();
    expect(screen.queryByText("Saved")).toBeNull();
    expect(screen.queryByText(/Saved to project/)).toBeNull();
    expect(document.title).toContain("Part of take missing");
    (current.room as { left: boolean }).left = true;
    rerender(<GuestRoomApp token="t" />);
    expect(screen.getByText("You left the room")).toBeVisible();
    expect(
      screen.getByText(/Part of your audio is missing from take 1/),
    ).toBeVisible();
    expect(screen.queryByText(/Your recording is saved/)).toBeNull();
  });

  it("tells a saved guest they can close the page, and Done leaves", async () => {
    const room = fakeRoom({
      snapshot: stopped,
      localSegments: 1,
      upload: {
        acked: 3,
        total: 3,
        fileAck: true,
        landed: true,
        takes: ackedTakes(1),
      },
    });
    render(<GuestRoomApp token="t" />);
    expect(
      screen.getByText("Saved to project. You can close this page."),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Leave room" })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(room.leave).toHaveBeenCalledOnce();
    expect(window.close).toHaveBeenCalledOnce();
  });

  it("tells a guest whose second take recorded nothing so, instead of Saved from the first take's acknowledgement", () => {
    const rostered = {
      state: "stopped" as const,
      take_index: 1,
      takes: [0, 1].map((take_index) => ({
        take_index,
        session_start_wall_ms: 1000,
        session_start_iso: "t",
        stopped_wall_ms: 61_000,
        pauses: [],
        consented_participant_ids: ["p_g"],
      })),
    };
    fakeRoom({
      snapshot: rostered,
      local: {
        kind: "read",
        found: true,
        settled: true,
        takes: new Map([
          [
            0,
            {
              segments: 1,
              spans: [{ startMs: 0, durationMs: 60_000 }],
              unsent: true,
            },
          ],
        ]),
      },
      upload: {
        acked: 3,
        total: 3,
        fileAck: false,
        landed: false,
        takes: ackedTakes(1),
      },
    });
    render(<GuestRoomApp token="t" />);
    // Shown in the dock, and spoken by the room's polite region.
    const lines = screen.getAllByText(
      "Take 2 wasn't recorded on this device. Let Hana know.",
    );
    expect(lines).toHaveLength(2);
    expect(
      lines.filter((line) => line.closest('[aria-live="polite"]')),
    ).toHaveLength(1);
    expect(
      screen.getByRole("group", { name: /^Ava, you, Not recorded$/ }),
    ).toBeVisible();
    expect(screen.queryByText(/Saved to project/)).toBeNull();
    expect(screen.queryByText(/close this page/i)).toBeNull();
    expect(document.title).toBe("Take not recorded | Shot of Truth");
  });

  it("brings the normal dock back when a later take starts", () => {
    fakeRoom({
      snapshot: stopped,
      localSegments: 1,
      upload: {
        acked: 3,
        total: 3,
        fileAck: true,
        landed: true,
        takes: ackedTakes(1),
      },
    });
    const { rerender } = render(<GuestRoomApp token="t" />);
    expect(
      screen.getByText("Saved to project. You can close this page."),
    ).toBeInTheDocument();
    fakeRoom({
      snapshot: { state: "recording", take_index: 1 },
      upload: { acked: 3, total: 3, fileAck: true, landed: true },
    });
    rerender(<GuestRoomApp token="t" />);
    expect(screen.getByRole("button", { name: "Mute" })).toBeInTheDocument();
    expect(leave()).toBeInTheDocument();
    expect(
      screen.queryByText("Saved to project. You can close this page."),
    ).toBeNull();
  });

  it("gives a saved guest Done and lets Leave go after an upload error", () => {
    fakeRoom({
      snapshot: stopped,
      localSegments: 1,
      upload: {
        acked: 3,
        total: 3,
        fileAck: true,
        landed: true,
        takes: ackedTakes(1),
      },
    });
    const { rerender } = render(<GuestRoomApp token="t" />);
    expect(screen.queryByRole("button", { name: "Leave room" })).toBeNull();
    expect(screen.getByRole("button", { name: "Done" })).toBeInTheDocument();
    expect(screen.getAllByText("Saved").length).toBeGreaterThan(0);
    fakeRoom({
      snapshot: stopped,
      upload: { acked: 1, total: 3, error: "upload failed" },
    });
    rerender(<GuestRoomApp token="t" />);
    expect(leave()).not.toHaveAttribute("aria-disabled");
    expect(screen.getByText("Saving stopped")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Resume saving" }),
    ).toBeInTheDocument();
  });

  it("offers Save a copy beside Resume saving", async () => {
    const download = vi.fn();
    fakeRoom({
      snapshot: stopped,
      upload: { acked: 1, total: 3, error: "upload failed" },
      keeperActions: { download },
    });
    render(<GuestRoomApp token="t" />);
    await userEvent.click(screen.getByRole("button", { name: "Save a copy" }));
    expect(download).toHaveBeenCalledOnce();
  });

  describe("spoken lines of the take", () => {
    const DEVICE = "Recording in full quality on this device.";
    const TAKE =
      /^Recording (started|paused|resumed|stopped|in full quality.*)$/;
    /** What the room's polite region holds of the take as the room goes through a whole one. */
    function throughATake(over: Overrides) {
      const step = (
        state: "lobby" | "recording" | "paused" | "stopped",
        recordingLocally = false,
      ) => {
        fakeRoom({
          ...over,
          snapshot: { state },
          keeper: { recordingLocally },
        });
        view.rerender(<GuestRoomApp token="t" />);
        return screen
          .queryAllByText(TAKE, { selector: '[aria-live="polite"] > p' })
          .map((line) => line.textContent);
      };
      fakeRoom({ ...over, snapshot: { state: "lobby" } });
      const view = render(<GuestRoomApp token="t" />);
      const here = !over.producer && over.me === undefined;
      return [
        step("lobby"),
        step("recording", here),
        step("paused"),
        step("recording", here),
        step("stopped"),
      ];
    }

    it("tells a guest of the pause, the resume and the stop, beside no second line", () => {
      expect(throughATake({})).toEqual([
        [],
        [DEVICE],
        ["Recording paused"],
        ["Recording resumed"],
        ["Recording stopped"],
      ]);
    });

    it("tells a producer of the start too", () => {
      const heard = throughATake({
        producer: true,
        me: { ...me, role: "producer" },
      });
      expect(heard).toEqual([
        [],
        ["Recording started"],
        ["Recording paused"],
        ["Recording resumed"],
        ["Recording stopped"],
      ]);
    });

    it("tells nothing to a guest who didn't agree to be recorded", () => {
      expect(throughATake({ me: { ...me, consented: false } }).flat()).toEqual(
        [],
      );
    });
  });

  it("shows the recovery result in the room, and still announces it", () => {
    const notice =
      "Recovered 1 partial segment. Download your full-quality recording to keep a copy.";
    fakeRoom({ snapshot: stopped, keeperActions: { notice } });
    render(<GuestRoomApp token="t" />);
    const copies = screen.getAllByText(notice);
    const shown = copies.filter((node) => !node.closest(".sr-only"));
    expect(shown).toHaveLength(1);
    expect(shown[0]).toBeVisible();
    expect(shown[0]?.closest('[role="status"]')).not.toBeNull();
    expect(copies.some((node) => node.closest("[aria-live=polite]"))).toBe(
      true,
    );
  });

  it("keeps the guest's audio gap visible after Stop without asking for a mic check", async () => {
    fakeRoom({ keeper: { incompleteTakes: [0] } });
    const view = render(<GuestRoomApp token="t" />);
    const message = "Part of your audio is missing from take 1.";
    expect(screen.getByText(message)).toBeVisible();
    fakeRoom({ snapshot: stopped, keeper: { incompleteTakes: [0] } });
    view.rerender(<GuestRoomApp token="t" />);
    expect(screen.getByText(message).closest('[role="status"]')).toBeVisible();
    expect(screen.queryByRole("button", { name: "Check mic" })).toBeNull();
    await expectNoA11yViolations(view.container);
  });

  describe("no audio", () => {
    it("shows a persistent alert with Check mic", async () => {
      const room = fakeRoom({ keeper: { noAudio: true } });
      const { container } = render(<GuestRoomApp token="t" />);
      expect(
        screen.getByText("No sound is reaching the recorder."),
      ).toBeInTheDocument();
      expect(
        screen.queryByText("Recording in full quality on this device."),
      ).not.toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: "Check mic" }));
      expect(room.keeper.checkMic).toHaveBeenCalledOnce();
      await expectNoA11yViolations(container);
    });

    it("adds what to try after a failed check, and drops it once the check passes", () => {
      const failedCopy =
        "Still no audio: unmute or reconnect your microphone, then Check mic again.";
      fakeRoom({ keeper: { noAudio: true, micCheckFailed: true } });
      const view = render(<GuestRoomApp token="t" />);
      expect(
        screen.getByText(new RegExp(failedCopy.replace(/[.:]/g, "\\$&"))),
      ).toBeVisible();
      view.unmount();
      fakeRoom({ keeper: { noAudio: true, micCheckFailed: false } });
      render(<GuestRoomApp token="t" />);
      expect(
        screen.getByText("No sound is reaching the recorder."),
      ).toBeVisible();
      expect(screen.queryByText(/Still no audio/)).toBeNull();
    });

    it("stays quiet while paused", () => {
      fakeRoom({ snapshot: { state: "paused" }, keeper: { noAudio: true } });
      render(<GuestRoomApp token="t" />);
      expect(
        screen.queryByText("No sound is reaching the recorder."),
      ).not.toBeInTheDocument();
    });

    it("yields to microphone loss", () => {
      fakeRoom({ keeper: { noAudio: true }, mic: { lost: true } });
      render(<GuestRoomApp token="t" />);
      expect(
        screen.queryByText("No sound is reaching the recorder."),
      ).not.toBeInTheDocument();
      expect(screen.getByText("Your mic stopped.")).toBeInTheDocument();
    });
  });

  it("offers microphone reconnect while local capture is lost", async () => {
    const room = fakeRoom({ mic: { lost: true } });
    render(<GuestRoomApp token="t" />);
    await userEvent.click(
      screen.getByRole("button", { name: "Reconnect mic" }),
    );
    expect(room.mic.retry).toHaveBeenCalledOnce();
  });

  it("treats a cleared stream without a lost flag as a mic problem", () => {
    fakeRoom({ mic: { stream: null, lost: false } });
    render(<GuestRoomApp token="t" />);
    expect(screen.getByText("Your mic stopped.")).toBeInTheDocument();
  });

  it("clears mic loss after Stop but keeps keeper recovery", () => {
    fakeRoom({
      snapshot: stopped,
      mic: { lost: true },
      upload: { recoverable: true, error: "partial" },
    });
    render(<GuestRoomApp token="t" />);
    expect(screen.queryByText("Your mic stopped.")).toBeNull();
    expect(
      screen.getByText("We found part of your recording."),
    ).toBeInTheDocument();
  });

  it("keeps a listening producer out of local microphone failure", () => {
    fakeRoom({
      producer: true,
      me: { ...me, role: "producer" },
      mic: { stream: null, lost: true },
      keeper: { noAudio: true, error: "x" },
    });
    render(<GuestRoomApp token="t" />);
    expect(screen.queryByText("Your mic stopped.")).toBeNull();
    expect(screen.queryByText("No sound is reaching the recorder.")).toBeNull();
    expect(screen.getByRole("button", { name: "Leave room" })).toBeEnabled();
  });

  it("says the room connection dropped, not the host, when this page's socket drops mid-take", () => {
    fakeRoom({ snapshot: { state: "recording" } });
    (current.room as { connected: boolean }).connected = false;
    render(<GuestRoomApp token="t" />);
    expect(
      screen.getByText(
        "Lost connection to the room. You're still recording on this device.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Hana dropped/)).toBeNull();
    expect(screen.getByText(/^\d+:\d{2} · Reconnecting…$/)).toBeInTheDocument();
  });

  it("stays calm while the upload is retrying on a socket that still looks open", () => {
    fakeRoom({ upload: { retrying: true } });
    render(<GuestRoomApp token="t" />);
    expect(
      screen.getByText(
        "Lost connection to the room. You're still recording on this device.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText(/^\d+:\d{2} · Reconnecting…$/)).toBeInTheDocument();
    expect(screen.queryByText("Saving stopped.")).toBeNull();
  });

  it("stays calm on a paused take without saying it is still recording", () => {
    fakeRoom({ snapshot: { state: "paused" }, upload: { retrying: true } });
    render(<GuestRoomApp token="t" />);
    expect(
      screen.getByText(
        "Lost connection to the room. Your recording is kept on this device.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText("Paused · Reconnecting…")).toBeInTheDocument();
    expect(screen.queryByText(/still recording/)).toBeNull();
    expect(screen.queryByText("Saving stopped.")).toBeNull();
  });

  it("does not say a consented guest outside the take is still recording when the socket drops", () => {
    fakeRoom({
      snapshot: {
        state: "recording",
        takes: [
          {
            take_index: 0,
            session_start_wall_ms: 1000,
            session_start_iso: "t",
            stopped_wall_ms: null,
            pauses: [],
            consented_participant_ids: ["p_other"],
          },
        ],
      },
    });
    (current.room as { connected: boolean }).connected = false;
    render(<GuestRoomApp token="t" />);
    expect(screen.queryByText(/still recording on this device/)).toBeNull();
  });

  it("names the host only when the host leaves while this guest is connected", () => {
    fakeRoom({
      snapshot: {
        state: "recording",
        participants: [{ ...host, connected: false }, me],
      },
    });
    render(<GuestRoomApp token="t" />);
    expect(
      screen.getByText("Hana dropped. You're still recording on this device."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Lost connection to the room/)).toBeNull();
  });

  it.each([
    ["in the lobby", { state: "lobby" as const }],
    ["after Stop", { state: "stopped" as const, take_index: 0 }],
  ])("says nothing about the host dropping %s", (_name, snapshot) => {
    fakeRoom({
      snapshot: {
        ...snapshot,
        participants: [{ ...host, connected: false }, me],
      },
    });
    render(<GuestRoomApp token="t" />);
    expect(screen.queryByText(/dropped/)).toBeNull();
    expect(screen.queryByText(/still recording on this device/)).toBeNull();
  });

  it("reads Reconnecting… on the guest's own tile when the socket drops while waiting", () => {
    fakeRoom({ snapshot: { state: "lobby" } });
    (current.room as { connected: boolean }).connected = false;
    render(<GuestRoomApp token="t" />);
    expect(screen.getByText("Waiting for Hana to start")).toBeInTheDocument();
    expect(screen.getByText("Reconnecting…")).toBeInTheDocument();
    expect(screen.queryByText(/Lost connection to the room/)).toBeNull();
    expect(screen.queryByText(/dropped/)).toBeNull();
  });

  it("keeps chunk counts out of live regions and speaks only segment changes", async () => {
    const segment = (saved: boolean, acked: number) => ({
      take: 0,
      segment: 1,
      state: saved ? ("saved" as const) : ("saving" as const),
      chunks: saved ? null : { acked, total: 5 },
      landFailed: false,
    });
    const first = {
      take: 0,
      segment: 0,
      state: "saved" as const,
      chunks: null,
      landFailed: false,
    };
    const spoken = (container: HTMLElement) =>
      [...container.querySelectorAll('[aria-live="polite"]')]
        .map((el) => el.textContent)
        .join("|");
    const set = (saved: boolean, acked: number) =>
      fakeRoom({
        snapshot: stopped,
        localSegments: 2,
        upload: {
          acked,
          total: 5,
          uploading: !saved,
          fileAck: saved,
          takes: new Map([[0, { segments: 2, acked: saved, landed: false }]]),
          segments: [first, segment(saved, acked)],
        },
      });
    set(false, 2);
    const { container, rerender } = render(<GuestRoomApp token="t" />);
    expectOutsideLiveRegions(container, /keep this page open/);
    const before = spoken(container);
    expect(before).toContain("Take 1 segment 2: Saving to project…");
    expect(before).not.toMatch(/chunk|\d%/);

    set(false, 3);
    rerender(<GuestRoomApp token="t" />);
    expect(spoken(container)).toBe(before);

    set(true, 5);
    rerender(<GuestRoomApp token="t" />);
    expect(spoken(container)).toContain("Take 1 segment 2: Saved to project");
    await expectNoA11yViolations(container);
  });

  it("shows You're muted only once muted speech is heard", () => {
    const stream = {} as MediaStream;
    const muted = { ...me, muted: true };
    fakeRoom({ me: muted, mic: { stream } });
    const { rerender } = render(<GuestRoomApp token="t" />);
    expect(screen.queryByText("You're muted.")).toBeNull();
    expect(speech.calls.at(-1)).toEqual([
      stream,
      { muted: true, counting: true, onAir: true },
    ]);
    speech.heard = true;
    rerender(<GuestRoomApp token="t" />);
    expect(screen.getByText("You're muted.")).toBeVisible();
  });

  it("gives a producer no mic to listen to", () => {
    fakeRoom({ producer: true, me: { ...me, role: "producer", muted: true } });
    render(<GuestRoomApp token="t" />);
    expect(speech.calls.at(-1)).toEqual([
      null,
      { muted: false, counting: true, onAir: true },
    ]);
  });

  it("badges the guest's own tile on the first clip and alerts only after the third within 30 s", () => {
    const region = (startMs: number) => ({
      segmentIndex: 0,
      startMs,
      endMs: startMs + 500,
      segmentStartMs: startMs,
    });
    const once = { takeIndex: 0, known: true, regions: [region(1000)] };
    const thrice = {
      takeIndex: 0,
      known: true,
      regions: [region(1000), region(10000), region(25000)],
    };
    const spread = {
      takeIndex: 0,
      known: true,
      regions: [region(1000), region(20000), region(40000)],
    };
    fakeRoom({ takeClipping: once });
    const { container, rerender } = render(<GuestRoomApp token="t" />);
    expect(container.querySelector(".sys-room-clip")).toHaveTextContent("1");
    expect(
      screen.queryByText("You're clipping. Move back a little."),
    ).toBeNull();
    fakeRoom({ takeClipping: spread });
    rerender(<GuestRoomApp token="t" />);
    expect(
      screen.queryByText("You're clipping. Move back a little."),
    ).toBeNull();
    fakeRoom({ takeClipping: thrice });
    rerender(<GuestRoomApp token="t" />);
    expect(
      screen.getByText("You're clipping. Move back a little."),
    ).toBeVisible();
    fakeRoom({
      producer: true,
      me: { ...me, role: "producer" },
      takeClipping: thrice,
    });
    rerender(<GuestRoomApp token="t" />);
    expect(container.querySelector(".sys-room-clip")).toBeNull();
    expect(
      screen.queryByText("You're clipping. Move back a little."),
    ).toBeNull();
  });

  describe("Devices", () => {
    const devices = [
      { deviceId: "a", label: "USB Mic", kind: "audioinput" },
      { deviceId: "b", label: "Headset", kind: "audioinput" },
    ] as MediaDeviceInfo[];

    it("opens from the guest's own tile with the mic, headphones and room tone", async () => {
      const room = fakeRoom({
        snapshot: { state: "lobby", take_index: -1 },
        mic: { devices },
      });
      room.roomTone.captureReady = true;
      const { baseElement } = render(<GuestRoomApp token="t" />);
      expect(screen.queryByRole("dialog", { name: "Devices" })).toBeNull();
      await userEvent.click(screen.getByRole("button", { name: "Devices" }));
      const dialog = await screen.findByRole("dialog", { name: "Devices" });
      await userEvent.click(
        within(dialog).getByRole("button", { name: /^Input:/ }),
      );
      await userEvent.click(
        screen.getByRole("menuitemradio", { name: "Headset" }),
      );
      expect(room.setDeviceId).toHaveBeenCalledWith("b");
      await userEvent.click(
        within(dialog).getByRole("button", {
          name: "I'm wearing headphones",
        }),
      );
      expect(room.setHeadphones).toHaveBeenCalledWith("off");
      await userEvent.click(
        within(dialog).getByRole("button", {
          name: "Record 1 minute of room tone",
        }),
      );
      expect(room.roomTone.record).toHaveBeenCalledOnce();
      await expectNoA11yViolations(baseElement);
    });

    it("draws the Speaker menu only where the browser can pick one, and applies a pick", async () => {
      fakeRoom({ mic: { devices } });
      const { unmount } = render(<GuestRoomApp token="t" />);
      await userEvent.click(screen.getByRole("button", { name: "Devices" }));
      const none = await screen.findByRole("dialog", { name: "Devices" });
      expect(
        within(none).queryByRole("combobox", { name: "Speaker" }),
      ).toBeNull();
      unmount();
      const onChange = vi.fn();
      fakeRoom({
        mic: { devices },
        output: {
          supported: true,
          devices: [{ id: "hp", label: "Headset" }],
          selectedId: "",
          onChange,
          refresh: vi.fn(),
        },
      });
      render(<GuestRoomApp token="t" />);
      await userEvent.click(screen.getByRole("button", { name: "Devices" }));
      const dialog = await screen.findByRole("dialog", { name: "Devices" });
      await userEvent.selectOptions(
        within(dialog).getByRole("combobox", { name: "Speaker" }),
        "hp",
      );
      expect(onChange).toHaveBeenCalledWith("hp");
    });

    it("locks the input menu and room tone while a take is running", async () => {
      fakeRoom({ mic: { devices } });
      render(<GuestRoomApp token="t" />);
      await userEvent.click(screen.getByRole("button", { name: "Devices" }));
      const dialog = await screen.findByRole("dialog", { name: "Devices" });
      expect(
        within(dialog).getByRole("button", { name: /^Input:/ }),
      ).toBeGated();
      const tone = within(dialog).getByRole("button", {
        name: "Record 1 minute of room tone",
      });
      expect(tone).toBeGated();
      expect(tone).toHaveAccessibleDescription(
        "Record room tone between takes.",
      );
      expect(
        within(dialog).getByText("Record room tone between takes."),
      ).toBeVisible();
    });

    it("keeps the Input menu mounted and focused while the new input opens", async () => {
      const stream = {} as MediaStream;
      fakeRoom({
        snapshot: { state: "lobby", take_index: -1 },
        mic: { devices, stream },
      });
      const { rerender } = render(<GuestRoomApp token="t" />);
      await userEvent.click(screen.getByRole("button", { name: "Devices" }));
      const dialog = await screen.findByRole("dialog", { name: "Devices" });
      const select = within(dialog).getByRole("button", { name: /^Input:/ });
      select.focus();
      fakeRoom({
        snapshot: { state: "lobby", take_index: -1 },
        mic: { devices, stream },
        deviceId: "b",
      });
      rerender(<GuestRoomApp token="t" />);
      fakeRoom({
        snapshot: { state: "lobby", take_index: -1 },
        mic: { devices, status: "idle", stream: null },
        deviceId: "b",
      });
      rerender(<GuestRoomApp token="t" />);
      const open = screen.getByRole("dialog", { name: "Devices" });
      expect(within(open).getByRole("button", { name: /^Input:/ })).toBe(
        select,
      );
      expect(select).toHaveFocus();
      expect(
        within(open).queryByRole("button", { name: "Allow microphone" }),
      ).toBeNull();
    });

    it("does not bring the Devices sheet back after the Join sheet takes over", async () => {
      fakeRoom({ snapshot: { state: "lobby", take_index: -1 } });
      const { rerender } = render(<GuestRoomApp token="t" />);
      await userEvent.click(screen.getByRole("button", { name: "Devices" }));
      await screen.findByRole("dialog", { name: "Devices" });
      fakeRoom({
        snapshot: { state: "lobby", take_index: -1 },
        me: { ...me, consented: null },
      });
      rerender(<GuestRoomApp token="t" />);
      expect(screen.queryByRole("dialog", { name: "Devices" })).toBeNull();
      fakeRoom({ snapshot: { state: "lobby", take_index: -1 } });
      rerender(<GuestRoomApp token="t" />);
      expect(screen.queryByRole("dialog", { name: "Devices" })).toBeNull();
    });

    it("gives a listening producer no device entry", () => {
      fakeRoom({ producer: true, me: { ...me, role: "producer" } });
      render(<GuestRoomApp token="t" />);
      expect(screen.queryByRole("button", { name: "Devices" })).toBeNull();
    });
  });

  describe("post-take clipping summary", () => {
    afterEach(() => vi.unstubAllGlobals());
    const takeOne = {
      take_index: 0,
      session_start_wall_ms: 1000,
      session_start_iso: "t",
      stopped_wall_ms: 61_000,
      pauses: [],
      consented_participant_ids: ["p_g"],
    };
    const clipped = {
      takeIndex: 0,
      known: true,
      regions: [
        {
          segmentIndex: 0,
          startMs: 65_000,
          endMs: 66_000,
          segmentStartMs: 65_000,
        },
        {
          segmentIndex: 0,
          startMs: 130_000,
          endMs: 131_000,
          segmentStartMs: 130_000,
        },
      ],
    };
    const stoppedTake = { ...stopped, takes: [takeOne] };
    const openTakes = async () => {
      await userEvent.click(screen.getByRole("button", { name: /^Comments/ }));
      await userEvent.click(screen.getByRole("tab", { name: "Takes" }));
    };

    it("names the guest and how many times they clipped, without a jump action", async () => {
      fakeRoom({
        snapshot: stoppedTake,
        takeClipping: clipped,
        takeClippings: { 0: clipped },
        localSegments: 1,
        upload: {
          fileAck: true,
          takes: ackedTakes(1),
          total: 1,
          acked: 1,
          segments: [
            {
              take: 0,
              segment: 0,
              state: "saved",
              chunks: null,
              landFailed: false,
            },
          ],
        },
      });
      const { container } = render(<GuestRoomApp token="t" />);
      await openTakes();
      expect(
        screen.getByText("1:00 · 1 person · Ava clipped 2 times"),
      ).toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: /Take 1/ }));
      expect(
        screen.getByText("Saved · Clipped 2 times · 1:05, 2:10"),
      ).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /Hear/ })).toBeNull();
      await expectNoA11yViolations(container);
    });

    it("keeps my clipped take Saving until its reported rolling tail is acknowledged", async () => {
      stubViewportShell("phone");
      const reported = {
        ...stoppedTake,
        takes: [{ ...takeOne, segment_reports: { p_g: 2 } }],
      };
      const ownPrefix = {
        take: 0,
        segment: 0,
        state: "saved" as const,
        chunks: null,
        landFailed: false,
      };
      const common = {
        snapshot: reported,
        takeClipping: clipped,
        takeClippings: { 0: clipped },
        localSegments: 2,
        localRecording: true,
        captureSettled: true,
      };
      fakeRoom({
        ...common,
        upload: {
          fileAck: false,
          pending: true,
          total: 1,
          acked: 1,
          takes: new Map([[0, { segments: 1, acked: false, landed: false }]]),
          segments: [ownPrefix],
        },
      });
      const { rerender } = render(<GuestRoomApp token="t" />);
      expect(
        screen.queryByRole("button", { name: "Done" }),
      ).not.toBeInTheDocument();
      await openTakes();
      await userEvent.click(screen.getByRole("button", { name: /Take 1/ }));
      const tray = screen.getByRole("list", { name: "Takes" });
      expect(within(tray).getByText("Saving", { exact: true })).toBeVisible();
      expect(within(tray).queryByText(/^Saved/)).not.toBeInTheDocument();
      expect(within(tray).queryByRole("progressbar")).not.toBeInTheDocument();
      fakeRoom({
        ...common,
        upload: {
          fileAck: false,
          uploading: true,
          total: 4,
          acked: 2,
          takes: new Map([[0, { segments: 2, acked: false, landed: false }]]),
          segments: [
            ownPrefix,
            {
              ...ownPrefix,
              segment: 1,
              state: "saving",
              chunks: { acked: 1, total: 3 },
            },
          ],
        },
      });
      rerender(<GuestRoomApp token="t" />);
      expect(within(tray).getByText("Saving 33%")).toBeVisible();
      expect(
        screen.queryByRole("button", { name: "Done" }),
      ).not.toBeInTheDocument();
      fakeRoom({
        ...common,
        upload: {
          fileAck: true,
          landed: true,
          total: 4,
          acked: 4,
          takes: ackedTakes(2),
          segments: [ownPrefix, { ...ownPrefix, segment: 1 }],
        },
      });
      rerender(<GuestRoomApp token="t" />);
      expect(
        within(tray).getByText("Saved · Clipped 2 times · 1:05, 2:10"),
      ).toBeVisible();
      expect(
        within(tray).queryByRole("button", { name: /Hear/ }),
      ).not.toBeInTheDocument();
      expect(screen.getByRole("button", { name: "Done" })).toBeVisible();
    });

    it("shows nothing for a clean take", () => {
      fakeRoom({
        snapshot: stoppedTake,
        takeClipping: { ...clipped, regions: [] },
        takeClippings: { 0: { ...clipped, regions: [] } },
      });
      render(<GuestRoomApp token="t" />);
      expect(screen.queryByRole("tab", { name: "Takes" })).toBeNull();
      expect(screen.queryByText(/clipped/)).toBeNull();
    });

    it("rebuilds from the earlier takes' stored clipping after a reload", async () => {
      fakeRoom({
        snapshot: {
          ...stopped,
          state: "recording",
          take_index: 1,
          takes: [
            takeOne,
            { ...takeOne, take_index: 1, stopped_wall_ms: null },
          ],
        },
        takeClippings: { 0: clipped },
      });
      render(<GuestRoomApp token="t" />);
      await openTakes();
      expect(screen.getByText(/Ava clipped 2 times/)).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /Take 2/ })).toBeNull();
    });

    it("gives a producer no clipping summary", () => {
      fakeRoom({
        producer: true,
        me: { ...me, role: "producer" },
        snapshot: stoppedTake,
        takeClippings: { 0: clipped },
      });
      render(<GuestRoomApp token="t" />);
      expect(screen.queryByRole("tab", { name: "Takes" })).toBeNull();
    });
  });

  it("speaks the keeper line and what a new comment says", () => {
    fakeRoom();
    const { container, rerender } = render(<GuestRoomApp token="t" />);
    const live = () => container.querySelector('.sr-only[aria-live="polite"]');
    expect(live()).toHaveTextContent(
      "Recording in full quality on this device.",
    );
    const room = current.room as {
      snapshot: ReturnType<typeof recordSnapshot>;
    };
    room.snapshot = {
      ...room.snapshot,
      participants: [
        ...room.snapshot.participants,
        recordParticipant({ participant_id: "p_n", display_name: "Nia" }),
      ],
    };
    rerender(<GuestRoomApp token="t" />);
    expect(live()).toHaveTextContent("Nia joined");
  });
});

describe("GuestRoomApp Leave holds", () => {
  const rostered = {
    ...stopped,
    takes: [
      {
        take_index: 0,
        session_start_wall_ms: 1000,
        session_start_iso: "t",
        stopped_wall_ms: 61_000,
        pauses: [],
        consented_participant_ids: ["p_g"],
      },
    ],
  };

  it("lets Leave go while the saving line has no upload behind it", () => {
    fakeRoom({ snapshot: rostered, localSegments: 1 });
    render(<GuestRoomApp token="t" />);
    expect(screen.getAllByText(/Saving · 0 of 1/).length).toBeGreaterThan(0);
    expect(leave()).not.toHaveAttribute("aria-disabled");
  });

  it("holds Leave until capture has finished, even after an upload error", () => {
    fakeRoom({
      snapshot: rostered,
      upload: { acked: 1, total: 3, error: "upload failed" },
      captureSettled: false,
    });
    render(<GuestRoomApp token="t" />);
    expect(leave()).toHaveAttribute("aria-disabled", "true");
    expectTip(leave(), "Your recording is still finishing");
  });

  it("holds Leave while room tone records on this device", () => {
    fakeRoom({
      snapshot: { state: "lobby" },
      roomTone: { status: "capturing" },
    });
    render(<GuestRoomApp token="t" />);
    expect(leave()).toHaveAttribute("aria-disabled", "true");
    expectTip(leave(), "Finish or cancel the room tone first");
  });
});

describe("GuestRoomApp after Leave", () => {
  const failedSave = {
    snapshot: {
      ...stopped,
      takes: [
        {
          take_index: 0,
          session_start_wall_ms: 1000,
          session_start_iso: "t",
          stopped_wall_ms: 61_000,
          pauses: [],
          consented_participant_ids: ["p_g"],
        },
      ],
    },
    upload: { acked: 1, total: 3, error: "upload failed" },
    left: true,
  };

  it("keeps Save my recording after a rejoin reset consent while a save failed", async () => {
    const download = vi.fn();
    fakeRoom({
      ...failedSave,
      me: { ...me, consented: null },
      localRecording: true,
      keeperActions: { download },
    });
    render(<GuestRoomApp token="t" />);
    expect(
      screen.getByRole("heading", {
        name: "Your recording didn't finish saving",
      }),
    ).toBeInTheDocument();
    expect(screen.queryByText("You can close this page.")).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Save my recording" }),
    );
    expect(download).toHaveBeenCalledOnce();
  });

  it("offers Join again on the unsent cover when the cached lease is fresh", async () => {
    const download = vi.fn();
    fakeRoom({
      ...failedSave,
      me: { ...me, consented: null },
      localRecording: true,
      leaseFresh: true,
      keeperActions: { download },
    });
    render(<GuestRoomApp token="t" />);
    expect(
      screen.getByRole("heading", {
        name: "Your recording didn't finish saving",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Or join again from this page\./),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Join again" }),
    ).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Save my recording" }),
    );
    expect(download).toHaveBeenCalledOnce();
  });

  it("offers no Join again on the unsent cover until the lease is known to be fresh", () => {
    fakeRoom({
      ...failedSave,
      me: { ...me, consented: null },
      localRecording: true,
      leaseFresh: false,
      keeperActions: { download: vi.fn() },
    });
    render(<GuestRoomApp token="t" />);
    expect(screen.queryByRole("button", { name: "Join again" })).toBeNull();
    expect(screen.queryByText(/join again/i)).toBeNull();
  });

  it("offers no Join again to a guest the host removed while they were away", () => {
    fakeRoom({
      ...failedSave,
      me: { ...me, consented: null },
      localRecording: true,
      leaseFresh: true,
      accessEnded: true,
      keeperActions: { download: vi.fn() },
    });
    render(<GuestRoomApp token="t" />);
    expect(
      screen.getByRole("button", { name: "Save my recording" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Join again" })).toBeNull();
  });

  it("offers a removed guest no recovery link, which the host cannot make", () => {
    const over = {
      me: { ...me, consented: null },
      localRecording: true,
      accessEnded: true,
      keeperActions: { download: vi.fn() },
    };
    fakeRoom(over);
    const { unmount } = render(<GuestRoomApp token="t" />);
    expect(screen.getByText(/fresh recovery link/)).toBeInTheDocument();
    unmount();

    fakeRoom({ ...over, removed: true });
    render(<GuestRoomApp token="t" />);
    expect(screen.queryByText(/fresh recovery link/)).toBeNull();
    expect(
      screen.getByRole("button", { name: "Save my recording" }),
    ).toBeInTheDocument();
  });

  it("holds Join again with the other actions while a save runs", () => {
    fakeRoom({
      ...failedSave,
      me: { ...me, consented: null },
      localRecording: true,
      leaseFresh: true,
      keeperActions: {
        download: vi.fn(),
        recover: vi.fn(),
        busy: true,
        running: "recover",
      },
    });
    render(<GuestRoomApp token="t" />);
    expect(screen.getByRole("button", { name: "Join again" })).toHaveAttribute(
      "aria-disabled",
      "true",
    );
  });

  it("never says a guest can close the page while capture is still finishing", () => {
    fakeRoom({ ...failedSave, captureSettled: false, localRecording: true });
    render(<GuestRoomApp token="t" />);
    expect(
      screen.getByText(
        "Finishing your full-quality recording… Keep this page open.",
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/close this page/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Join again" })).toBeNull();
  });

  it("tells a producer who left they can close the page", () => {
    fakeRoom({
      producer: true,
      me: { ...me, role: "producer" },
      snapshot: { ...stopped, takes: failedSave.snapshot.takes },
      left: true,
    });
    render(<GuestRoomApp token="t" />);
    expect(screen.getByText("You can close this page.")).toBeInTheDocument();
  });
});

describe("GuestRoomApp Join sheet on a stopped take", () => {
  const roster = {
    ...stopped,
    takes: [
      {
        take_index: 0,
        session_start_wall_ms: 1000,
        session_start_iso: "t",
        stopped_wall_ms: 61_000,
        pauses: [],
        consented_participant_ids: ["p_g"],
      },
    ],
  };
  const joinSheet = () =>
    screen.queryByRole("button", { name: "Join and record" });

  it("holds the Join sheet while the device scan for a take this guest was on is not read yet", () => {
    fakeRoom({
      snapshot: roster,
      me: { ...me, consented: null },
      localSegments: null,
    });
    render(<GuestRoomApp token="t" />);
    expect(joinSheet()).toBeNull();
  });

  it("shows the Join sheet once the scan finds nothing on the device", () => {
    fakeRoom({
      snapshot: roster,
      me: { ...me, consented: null },
      localSegments: 0,
    });
    render(<GuestRoomApp token="t" />);
    expect(joinSheet()).not.toBeNull();
  });

  it("shows the Join sheet when the device cannot be read", () => {
    fakeRoom({
      snapshot: roster,
      me: { ...me, consented: null },
      localSegments: null,
      localUnreadable: true,
    });
    render(<GuestRoomApp token="t" />);
    expect(joinSheet()).not.toBeNull();
  });

  it("shows the Join sheet at once for a guest who was not on the take", () => {
    fakeRoom({
      snapshot: { ...roster, takes: [] },
      me: { ...me, consented: null },
      localSegments: null,
    });
    render(<GuestRoomApp token="t" />);
    expect(joinSheet()).not.toBeNull();
  });
});

describe("GuestRoomApp dock outside the saving phase", () => {
  const SAVING = /Saving · \d+%/;
  const open = { acked: 3, total: 3, fileAck: false, uploading: false };
  const dock = () => ({
    mute: screen.queryByRole("button", { name: /^(Mute|Unmute)/ }),
    comment: screen.queryByRole("button", { name: /^Comment$/ }),
    notes: screen.queryByRole("button", { name: /^Comments/ }),
  });
  const expectControls = () => {
    const { mute, comment, notes } = dock();
    expect(mute).toBeInTheDocument();
    expect(comment).toBeInTheDocument();
    expect(notes).toBeInTheDocument();
    expect(screen.queryByText(SAVING)).toBeNull();
  };

  it("keeps the controls after pause and resume with segment 1 open", () => {
    fakeRoom({ snapshot: { state: "recording" }, upload: open });
    render(<GuestRoomApp token="t" />);
    expectControls();
    expect(screen.getByRole("button", { name: /^Mute/ })).toBeInTheDocument();
  });

  it("shows Unmute and the other controls when muted after resume", () => {
    fakeRoom({
      snapshot: { state: "recording" },
      me: { ...me, muted: true },
      upload: open,
    });
    render(<GuestRoomApp token="t" />);
    expectControls();
    expect(screen.getByRole("button", { name: /^Unmute/ })).toBeInTheDocument();
  });

  it.each([
    ["segment 0 acked", true],
    ["segment 0 not yet acked", false],
  ])("keeps the controls while paused with %s", (_label, fileAck) => {
    fakeRoom({ snapshot: { state: "paused" }, upload: { ...open, fileAck } });
    render(<GuestRoomApp token="t" />);
    expectControls();
  });

  it("shows the full saving line and hides the controls after Stop", () => {
    fakeRoom({
      snapshot: stopped,
      localSegments: 1,
      upload: {
        acked: 1,
        total: 3,
        uploading: true,
        takes: new Map([[0, { segments: 1, acked: false, landed: false }]]),
      },
    });
    render(<GuestRoomApp token="t" />);
    expect(
      screen.getByText("Saving · 33% · keep this page open"),
    ).toBeInTheDocument();
    const { mute, comment, notes } = dock();
    expect(mute).toBeNull();
    expect(comment).toBeNull();
    expect(notes).toBeNull();
    expect(leave()).toHaveAttribute("aria-disabled", "true");
  });

  it("swaps the saving line for the saved line, Done and Comments once the stopped take is file-ACK'd", () => {
    fakeRoom({
      snapshot: stopped,
      localSegments: 1,
      upload: {
        acked: 3,
        total: 3,
        fileAck: true,
        landed: true,
        takes: ackedTakes(1),
      },
    });
    render(<GuestRoomApp token="t" />);
    expect(screen.queryByText(SAVING)).toBeNull();
    expect(
      screen.getByText("Saved to project. You can close this page."),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Done" })).toBeInTheDocument();
    expect(dock().notes).toBeInTheDocument();
    expect(dock().mute).toBeNull();
  });

  it("shows no saving line in the lobby with a leftover upload", () => {
    fakeRoom({
      snapshot: { state: "lobby" },
      upload: { acked: 1, total: 3, fileAck: false },
    });
    render(<GuestRoomApp token="t" />);
    expect(screen.queryByText(SAVING)).toBeNull();
    expect(dock().notes).toBeInTheDocument();
  });

  it.each(["recording", "paused", "stopped"] as const)(
    "never shows the saving line to a producer while %s",
    (state) => {
      fakeRoom({
        producer: true,
        me: { ...me, role: "producer" },
        snapshot: { state },
        upload: { acked: 1, total: 3, uploading: true },
      });
      render(<GuestRoomApp token="t" />);
      expect(screen.queryByText(SAVING)).toBeNull();
      expect(dock().notes).toBeInTheDocument();
      if (state !== "stopped") expect(dock().comment).toBeInTheDocument();
    },
  );

  it("keeps the controls on a stuck partial take and offers Finish saving", () => {
    fakeRoom({
      snapshot: stopped,
      upload: { acked: 1, total: 3, recoverable: true },
    });
    render(<GuestRoomApp token="t" />);
    expect(screen.queryByText(SAVING)).toBeNull();
    expect(screen.queryByText("Saving stopped")).toBeNull();
    expect(screen.queryByText("Couldn't save")).toBeNull();
    expect(dock().notes).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Finish saving" }),
    ).toBeInTheDocument();
  });

  it("keeps the controls after an upload error", () => {
    fakeRoom({
      snapshot: stopped,
      upload: { acked: 1, total: 3, error: "x" },
    });
    render(<GuestRoomApp token="t" />);
    expect(screen.queryByText(SAVING)).toBeNull();
    expect(dock().notes).toBeInTheDocument();
    expect(screen.getByText("Saving stopped")).toBeInTheDocument();
  });
});

describe("GuestRoomApp when the host is gone mid-take", () => {
  const hostGone = {
    state: "recording" as const,
    participants: [{ ...host, connected: false }, me],
  };
  const hostBack = { state: "recording" as const, participants: [host, me] };
  const WARNING =
    "Leaving stops recording on this device. Keep this page open so it can reach the host.";
  const wait = (ms: number) =>
    act(() => {
      vi.advanceTimersByTime(ms);
    });
  type Room = ReturnType<typeof fakeRoom>;
  const show = (
    room: Room,
    snapshot: Partial<Room["snapshot"]>,
    connected = true,
  ) => {
    room.snapshot = { ...room.snapshot, ...snapshot };
    room.connected = connected;
  };

  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("lets Leave through after a minute, with the warning, and leaves on one press", () => {
    const room = fakeRoom({ snapshot: hostGone, captureSettled: false });
    render(<GuestRoomApp token="t" />);
    wait(59_000);
    expect(leave()).toHaveAttribute("aria-disabled", "true");
    expectTip(leave(), "You can leave after this take.");
    wait(1000);
    expect(leave()).not.toHaveAttribute("aria-disabled");
    expectTip(leave(), WARNING);
    expect(leave()).toHaveAccessibleDescription(WARNING);
    act(() => leave().click());
    expect(room.leave).toHaveBeenCalledOnce();
  });

  it("holds Leave again when the host returns, and waits a full minute after the next drop", () => {
    const room = fakeRoom({ snapshot: hostGone, captureSettled: false });
    const { rerender } = render(<GuestRoomApp token="t" />);
    wait(30_000);
    show(room, hostBack);
    rerender(<GuestRoomApp token="t" />);
    wait(40_000);
    expect(leave()).toHaveAttribute("aria-disabled", "true");
    show(room, hostGone);
    rerender(<GuestRoomApp token="t" />);
    wait(59_000);
    expect(leave()).toHaveAttribute("aria-disabled", "true");
    wait(1000);
    expect(leave()).not.toHaveAttribute("aria-disabled");
  });

  it("starts the wait over when this page's own connection drops", () => {
    const room = fakeRoom({ snapshot: hostGone, captureSettled: false });
    const { rerender } = render(<GuestRoomApp token="t" />);
    wait(50_000);
    show(room, {}, false);
    rerender(<GuestRoomApp token="t" />);
    wait(30_000);
    expect(leave()).toHaveAttribute("aria-disabled", "true");
    show(room, {}, true);
    rerender(<GuestRoomApp token="t" />);
    wait(59_000);
    expect(leave()).toHaveAttribute("aria-disabled", "true");
    wait(1000);
    expect(leave()).not.toHaveAttribute("aria-disabled");
  });

  it("opens Leave on a paused take too", () => {
    fakeRoom({
      snapshot: { ...hostGone, state: "paused" },
      captureSettled: false,
    });
    render(<GuestRoomApp token="t" />);
    wait(60_000);
    expect(leave()).not.toHaveAttribute("aria-disabled");
  });

  it("does not open Leave for a live host", () => {
    fakeRoom({ snapshot: hostBack, captureSettled: false });
    render(<GuestRoomApp token="t" />);
    wait(5 * 60_000);
    expect(leave()).toHaveAttribute("aria-disabled", "true");
  });
});

describe("GuestRoomApp offline alerts", () => {
  const SAVING_STOPPED = "Saving stopped.";
  const CONNECTION =
    "Lost connection to the room. You're still recording on this device.";

  it("shows only the connection alert when the socket drops mid-take", () => {
    const room = fakeRoom({ upload: { retrying: true } });
    room.connected = false;
    render(<GuestRoomApp token="t" />);
    expect(screen.getByText(CONNECTION)).toBeInTheDocument();
    expect(screen.queryByText(SAVING_STOPPED)).toBeNull();
    expect(screen.queryByText(/^\+\d/)).toBeNull();
  });

  it("shows the real failure once the connection is back", () => {
    const room = fakeRoom({ upload: { error: "Network error" } });
    room.connected = false;
    const { rerender } = render(<GuestRoomApp token="t" />);
    room.connected = true;
    rerender(<GuestRoomApp token="t" />);
    expect(screen.getByText(SAVING_STOPPED)).toBeInTheDocument();
    expect(screen.queryByText(CONNECTION)).toBeNull();
  });

  it("keeps the failure on a paused take, which raises no connection alert", () => {
    const room = fakeRoom({
      snapshot: { state: "paused" },
      upload: { error: "Network error" },
    });
    room.connected = false;
    render(<GuestRoomApp token="t" />);
    expect(screen.getByText(SAVING_STOPPED)).toBeInTheDocument();
    expect(screen.queryByText(CONNECTION)).toBeNull();
  });

  it("tells a saved guest nothing when the connection drops", () => {
    const room = fakeRoom({
      snapshot: stopped,
      localSegments: 1,
      upload: {
        acked: 1,
        total: 1,
        fileAck: true,
        takes: ackedTakes(1),
        landed: true,
        error: "Network error",
      },
    });
    room.connected = false;
    render(<GuestRoomApp token="t" />);
    expect(
      screen.getByText("Saved to project. You can close this page."),
    ).toBeInTheDocument();
    expect(screen.queryByText(SAVING_STOPPED)).toBeNull();
  });

  it("still says saving stopped after Stop when the upload is not acknowledged", () => {
    const room = fakeRoom({
      snapshot: stopped,
      localSegments: 1,
      upload: { acked: 0, total: 1, error: "Network error" },
    });
    room.connected = false;
    render(<GuestRoomApp token="t" />);
    expect(screen.getByText(SAVING_STOPPED)).toBeInTheDocument();
  });
});

describe("GuestRoomApp Leave unsent-segments dialog and ended-link recovery notice", () => {
  it("intercepts Leave at Stop with unsent local segments and offers Finish sending, Save a local copy, and Leave and finish later", async () => {
    const download = vi.fn();
    const room = fakeRoom({
      snapshot: stopped,
      localRecording: true,
      localSegments: 1,
      upload: { acked: 1, total: 3, error: "upload failed" },
      keeperActions: { download },
    });
    const { baseElement } = render(<GuestRoomApp token="t" />);

    await userEvent.click(leave());
    expect(room.leave).not.toHaveBeenCalled();

    const dialog = screen.getByRole("dialog", { name: "Recordings to send" });
    expect(dialog).toBeInTheDocument();
    expect(
      within(dialog).getByText(
        "Part of your recording is still on this device. The host doesn’t have it yet.",
      ),
    ).toBeInTheDocument();
    await expectNoA11yViolations(baseElement);

    await userEvent.click(
      within(dialog).getByRole("button", { name: "Save a local copy" }),
    );
    expect(download).toHaveBeenCalledOnce();

    await userEvent.click(
      within(dialog).getByRole("button", { name: "Finish sending" }),
    );
    expect(room.resumeUpload).toHaveBeenCalledOnce();
    expect(room.leave).not.toHaveBeenCalled();
    expect(screen.queryByRole("dialog")).toBeNull();

    await userEvent.click(leave());
    const dialogAgain = screen.getByRole("dialog", {
      name: "Recordings to send",
    });
    await userEvent.click(
      within(dialogAgain).getByRole("button", {
        name: "Leave and finish later",
      }),
    );
    expect(room.leave).toHaveBeenCalledOnce();
  });

  it("does not show the unsent dialog when all segments are acknowledged, declined, or for a producer", async () => {
    const declined = fakeRoom({
      snapshot: stopped,
      me: { ...me, consented: false },
      localRecording: true,
      localSegments: 1,
      upload: { acked: 0, total: 1, error: "upload failed" },
    });
    const view = render(<GuestRoomApp token="t" />);
    await userEvent.click(leave());
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(declined.leave).toHaveBeenCalledOnce();
    view.unmount();

    const producer = fakeRoom({
      producer: true,
      me: { ...me, role: "producer" },
      snapshot: stopped,
      localRecording: true,
      localSegments: 1,
    });
    render(<GuestRoomApp token="t" />);
    await userEvent.click(leave());
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(producer.leave).toHaveBeenCalledOnce();
  });

  it("shows persistent Recordings to send notice with recovery link steps on an ended link with unsent OPFS audio", () => {
    const download = vi.fn();
    fakeRoom({
      snapshot: stopped,
      accessEnded: true,
      localRecording: true,
      localSegments: 1,
      upload: { acked: 0, total: 2, error: "upload failed" },
      keeperActions: { download },
    });
    render(<GuestRoomApp token="t" />);
    expect(
      screen.getByRole("heading", { name: "Recordings to send" }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/fresh recovery link.*same browser and device/i),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Save my recording" }),
    ).toBeInTheDocument();
  });

  it("posts the text a guest typed", async () => {
    const room = fakeRoom({ producer: false });
    render(<GuestRoomApp token="t" />);
    await userEvent.click(screen.getByRole("button", { name: "Comments" }));
    await userEvent.type(screen.getByLabelText("Add a comment"), "Guest note");
    await userEvent.click(screen.getByRole("button", { name: "Post" }));
    expect(room.liveComments.postNote).toHaveBeenCalledWith("Guest note");
  });
});
