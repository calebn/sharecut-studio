import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { RecordRoomLiveVideoProps } from "../panels/RecordRoomLiveVideo";
import { RECORDING_ENDED_LABEL } from "../system/roomPhase";
import { commandLocks } from "../test/commandLocks";
import { createFakeSyncOpfs, type FakeSyncOpfs } from "../test/fakeSyncOpfs";
import { recordParticipant, recordSnapshot } from "../test/fixtures";
import { stubViewportShell } from "../test/viewportShell";
import { GuestRoomApp } from "./GuestRoomApp";
import { roomToneClock } from "./roomTone";
import type { RecordUploadProgress } from "./upload/useRecordUpload";
import { NO_OUTPUT } from "./useOutputDevice";
import type { RemovedSendPhase } from "./useRemovedSend";
import {
  NO_VIDEO_SEND,
  parkedVideoSend,
  type VideoSendSummary,
  videoCover,
} from "./videoSendStatus";

const current = vi.hoisted(() => ({
  room: null as unknown,
  report: null as ((summary: unknown) => void) | null,
  quietSend: undefined as boolean | undefined,
  hostGone: false,
}));

vi.mock("./useHostGoneWait", () => ({
  useHostGoneWait: () => current.hostGone,
}));

vi.mock("./useGuestRoom", () => ({
  useGuestRoom: () => current.room,
  useRecordBootstrap: () => ({
    bootstrap: (current.room as { bootstrap: unknown }).bootstrap,
    failure: null,
  }),
}));

vi.mock("../panels/RecordRoomLiveVideo", () => ({
  RecordRoomLiveVideo: (props: RecordRoomLiveVideoProps) => {
    current.report = props.onSendSummary as (summary: unknown) => void;
    current.quietSend = props.quietSend;
    return null;
  },
}));

// These count what the covers read of the device's storage.
vi.mock("./keeper/audioReserve", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./keeper/audioReserve")>()),
  clearLeftAudioReserves: async () => undefined,
}));

vi.mock("./videoSendStatus", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./videoSendStatus")>();
  return { ...actual, videoCover: vi.fn(actual.videoCover) };
});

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

const take = {
  take_index: 0,
  session_start_wall_ms: 1000,
  session_start_iso: "t",
  stopped_wall_ms: 61_000,
  pauses: [],
  consented_participant_ids: ["p_g"],
};

type AudioState =
  "saved" | "partly-saved" | "not-recorded" | "saving" | "failed";

type Over = {
  audio?: AudioState;
  state?: "recording" | "stopped";
  left?: boolean;
  accessEnded?: boolean;
  inviteClosed?: boolean;
  videoUploader?: object | null;
  download?: () => void;
  captureSettled?: boolean;
  error?: string;
  identity?: boolean;
  discarded?: boolean;
  removedSend?: RemovedSendPhase;
};

const actions = {
  leave: vi.fn(),
  resumeUpload: vi.fn(),
  resumeVideo: vi.fn(),
  recover: vi.fn(),
};

function removedSaved(
  over: { videoCutShort?: boolean } = {},
): RemovedSendPhase {
  return {
    kind: "saved",
    videoCutShort: false,
    videoHeld: new Set(),
    ...over,
  };
}

function audioKeeper(audio: AudioState) {
  const unsent = audio === "failed";
  const segments = audio === "not-recorded" ? 0 : 1;
  const spans = [
    { startMs: 0, durationMs: audio === "partly-saved" ? 30_000 : 60_000 },
  ];
  return {
    kind: "read" as const,
    found: unsent,
    settled: true,
    takes: new Map(segments ? [[0, { segments, spans, unsent }]] : []),
  };
}

function fakeRoom(over: Over = {}) {
  const audio = over.audio ?? "saved";
  const acked = audio === "saved" || audio === "partly-saved";
  const local = audioKeeper(audio);
  const room = {
    bootstrap: {
      build: { capture: true, monitor: false, upload: true },
      video_enabled: true,
      capabilities: ["join", "video"],
    },
    bootError: null,
    producer: false,
    episodeName: "Shot of Truth",
    snapshot: recordSnapshot({
      session_id: "room1",
      state: over.state ?? "stopped",
      take_index: 0,
      recording_ms: 60_000,
      participants: [host, me],
      takes: [{ ...take, discarded: over.discarded }],
    }),
    me,
    send: vi.fn(() => true),
    connected: true,
    consented: true,
    declineHere: vi.fn(),
    clearDecline: vi.fn(),
    error: over.error ?? null,
    failure: null,
    clearError: vi.fn(),
    accessEnded: over.accessEnded ?? false,
    inviteClosed: over.inviteClosed ?? false,
    removed: over.removedSend !== undefined,
    removedSend: {
      phase: over.removedSend ?? { kind: "none" },
      found: null,
      retry: vi.fn(),
    },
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
    },
    staleMic: false,
    sink: {},
    sinkError: null,
    storageRequired: true,
    retryStorage: vi.fn(),
    keeper: {
      recordingLocally: over.state === "recording",
      finalizing: false,
      error: null,
      noAudio: false,
      micCheckFailed: false,
      checkMic: vi.fn(),
      retry: vi.fn(),
    },
    monitor: {
      hearing: false,
      remoteCount: 0,
      error: null,
      levels: {},
      retry: vi.fn(),
    },
    output: NO_OUTPUT,
    upload: {
      ...idleUpload,
      ...(acked
        ? {
            acked: 1,
            total: 1,
            fileAck: true,
            landed: true,
            takes: new Map([[0, { segments: 1, acked: true, landed: true }]]),
          }
        : {}),
      ...(audio === "saving"
        ? { total: 3, acked: 1, uploading: true, pending: true }
        : {}),
      ...(audio === "failed"
        ? { total: 3, acked: 1, error: "upload failed" }
        : {}),
    },
    takeClipping: null,
    takeClippings: {},
    keeperActions: {
      busy: false,
      downloaded: false,
      error: null,
      notice: null,
      recover: actions.recover,
      download: over.download,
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
    },
    liveComments: {
      note: "",
      setNote: vi.fn(),
      postMarker: vi.fn(),
      postNote: vi.fn(),
      submitNote: vi.fn(),
    },
    captureSettled: over.captureSettled ?? true,
    localRecording: audio === "failed",
    local,
    recordedHere: false,
    localUnreadable: false,
    name: "Ava",
    setName: vi.fn(),
    headphones: "on",
    setHeadphones: vi.fn(),
    deviceId: "",
    setDeviceId: vi.fn(),
    producerJoined: false,
    setProducerJoined: vi.fn(),
    resumeUpload: actions.resumeUpload,
    resumeVideo: actions.resumeVideo,
    videoUploader: over.videoUploader === undefined ? {} : over.videoUploader,
    left: over.left ?? false,
    keeperIdentity: over.identity
      ? { sessionId: "room1", participantId: "p_g", takeIndex: 0 }
      : null,
    leaseFresh: false,
    leave: actions.leave,
  };
  current.room = room;
  return room;
}

function summary(over: Partial<VideoSendSummary>): VideoSendSummary {
  return { ...NO_VIDEO_SEND, ...over };
}

const unsent = { unsentCount: 1, percent: 40, onDevice: true };

const SUMMARIES = {
  never: null,
  checking: summary({ phase: "checking" }),
  sending: summary({ phase: "sending", ...unsent }),
  waiting: summary({ phase: "waiting", reason: "audio", ...unsent }),
  open: summary({ phase: "sending", reason: "open", ...unsent }),
  held: summary({ phase: "held", reason: "other", ...unsent }),
  stopped: summary({ phase: "stopped", ...unsent }),
  gone: summary({
    phase: "held",
    reason: "gone",
    ...unsent,
    pageOnly: true,
    onDevice: false,
  }),
  none: NO_VIDEO_SEND,
  discarded: summary({ phase: "stopped", reason: "discarded" }),
  sent: summary({ phase: "sent" }),
};

const noBucket = summary({ phase: "held", reason: "no_bucket", ...unsent });

const SAFE = new Set(["none", "discarded", "sent"]);
const CLAIMS = /close this page|Saved to project/;

const report = (next: VideoSendSummary | null) => {
  if (next) act(() => current.report?.(next));
};

const app = () => <GuestRoomApp token="t" />;

function mount(over: Over = {}, video: VideoSendSummary | null = null) {
  fakeRoom(over);
  const view = render(app());
  report(video);
  const change = (next: Over) => {
    fakeRoom(next);
    view.rerender(app());
  };
  return { ...view, change };
}

const page = () => `${document.title}\n${document.body.textContent ?? ""}`;
const pill = () =>
  document.querySelector(".sys-room-view-header .sys-pill-text")?.textContent;
const dockLine = () => document.querySelector(".sys-dock-status")?.textContent;
const ownTile = () =>
  screen.getByRole("group", { name: /^Ava/ }).getAttribute("aria-label");
const leaveButton = () => screen.getByRole("button", { name: "Leave room" });
const done = () => screen.getByRole("button", { name: "Done" });
const dialog = () => screen.queryByRole("dialog");
const press = (name: string) =>
  userEvent.click(screen.getByRole("button", { name }));

function unloadAsks(): boolean {
  const event = new Event("beforeunload", { cancelable: true });
  window.dispatchEvent(event);
  return event.defaultPrevented;
}

beforeEach(() => {
  stubViewportShell("desktop");
  vi.spyOn(window, "close").mockImplementation(() => undefined);
  current.report = null;
  current.hostGone = false;
  for (const action of Object.values(actions)) action.mockClear();
  vi.mocked(videoCover).mockClear();
});

afterEach(() => {
  vi.restoreAllMocks();
});

const names = Object.keys(SUMMARIES) as (keyof typeof SUMMARIES)[];

describe("GuestRoomApp never says the page can close over unsent video", () => {
  it.each(names)("in the room and its tab: %s", (name) => {
    mount({}, SUMMARIES[name]);
    expect(CLAIMS.test(page())).toBe(SAFE.has(name));
    if (SAFE.has(name)) {
      expect(ownTile()).toMatch(/saved/i);
      expect(done()).toBeInTheDocument();
      return;
    }
    expect(ownTile()).not.toMatch(/saved/i);
    expect(pill()).not.toBe("Saved");
    const sending = ["sending", "waiting", "open"].includes(name);
    expect(document.title).toBe(
      `${sending ? "Saving to project…" : RECORDING_ENDED_LABEL} | Shot of Truth`,
    );
  });

  it("shows the video percent on the dock and the own tile while sending", () => {
    mount({}, SUMMARIES.sending);
    expect(dockLine()).toBe("Saving video · 40% · keep this page open");
    expect(ownTile()).toContain("40%");
    expect(screen.queryByRole("button", { name: "Mute" })).toBeNull();
  });

  it.each([
    ["held", SUMMARIES.held, "Video not sent yet · keep this page open"],
    ["gone", SUMMARIES.gone, undefined],
    ["no bucket", noBucket, "Video not sent · still on this device"],
    ["stopped", SUMMARIES.stopped, "Video couldn't be sent · let Hana know"],
    ["checking", SUMMARIES.checking, undefined],
  ])("words the dock while video is %s", (_, video, line) => {
    mount({}, video);
    expect(dockLine()).toBe(line);
  });

  const announced = () =>
    [...document.querySelectorAll('[aria-live="polite"]')]
      .map((region) => region.textContent)
      .join(" ");

  it.each([
    ["held", SUMMARIES.held, "Video not sent yet · keep this page open"],
    ["no bucket", noBucket, "Video not sent · still on this device"],
    ["stopped", SUMMARIES.stopped, "Video couldn't be sent · let Hana know"],
  ])("announces the dock line when video is %s", (_, video, line) => {
    mount({}, SUMMARIES.sending);
    expect(announced()).not.toMatch(/video/i);
    report(video);
    expect(announced()).toContain(line);
  });

  const exposed = (line: string) =>
    [...document.body.querySelectorAll("*")].filter(
      (node) =>
        node.childElementCount === 0 &&
        node.textContent === line &&
        !node.closest('[aria-hidden="true"]'),
    );

  it.each([
    ["held", SUMMARIES.held, "Video not sent yet · keep this page open"],
    ["no bucket", noBucket, "Video not sent · still on this device"],
    ["stopped", SUMMARIES.stopped, "Video couldn't be sent · let Hana know"],
    [
      "sent with a piece not in the project",
      summary({ phase: "sent", unplacedCount: 1 }),
      "Video not in the project yet · still on this device",
    ],
  ])(
    "gives screen readers the dock line once when video is %s",
    (_, video, line) => {
      mount({}, SUMMARIES.sending);
      report(video);
      expect(dockLine()).toBe(line);
      expect(exposed(line)).toHaveLength(1);
      expect(current.quietSend).toBe(true);
    },
  );

  it("leaves the sending line and the panel's own status alone", () => {
    mount({}, SUMMARIES.sending);
    expect(exposed("Saving video · 40% · keep this page open")).toHaveLength(1);
    expect(current.quietSend).toBe(false);
  });

  const spokenLines = () => [
    ...document.querySelectorAll('[aria-live="polite"].sr-only p'),
  ];
  const videoLines = () =>
    spokenLines().filter((node) => /video/i.test(node.textContent ?? ""));
  const UNPLACED = "Video not in the project yet · still on this device";
  const marked = (over: Partial<VideoSendSummary>) =>
    summary({ ...unsent, unplacedCount: 1, ...over });

  it.each(["sending", "waiting"] as const)(
    "announces a piece not in the project once, never the percent, while %s",
    (phase) => {
      mount({}, SUMMARIES.sending);
      report(marked({ phase }));
      const [first] = videoLines();
      expect(videoLines().map((node) => node.textContent)).toEqual([UNPLACED]);
      report(marked({ phase, percent: 41 }));
      expect(dockLine()).toBe("Saving video · 41% · keep this page open");
      expect(videoLines()).toEqual([first]);
      expect(announced()).not.toContain("%");
    },
  );

  it("keeps the not-in-project announcement through the other video lines", () => {
    mount({}, marked({ phase: "sending" }));
    const [first] = videoLines();
    report(marked({ phase: "held", reason: "other" }));
    expect(videoLines()).toContain(first);
    expect(first?.textContent).toBe(UNPLACED);
    expect(announced()).toContain("Video not sent yet · keep this page open");
    report(marked({ phase: "stopped", reason: "discarded" }));
    expect(videoLines()).toEqual([first]);
    report(marked({ phase: "sent", unsentCount: 0 }));
    expect(videoLines()).toEqual([first]);
    expect(first?.textContent).toBe(UNPLACED);
  });

  it("does not announce a piece not in the project over the audio line", () => {
    mount({ audio: "saving" }, marked({ phase: "sending" }));
    expect(announced()).not.toMatch(/video/i);
  });

  it.each([
    ["saving", "Saving · 0 of 1 · keep this page open"],
    ["partly-saved", /Part of take 1 is missing/],
    ["not-recorded", /wasn't recorded on this device/],
  ] as const)("keeps the audio line while audio is %s", (audio, line) => {
    mount({ audio }, SUMMARIES.held);
    expect(dockLine()).toMatch(line);
    expect(dockLine()).not.toMatch(/video/i);
  });

  const covers: [string, Over][] = [
    ["left", { left: true }],
    ["session ended", { accessEnded: true }],
    ["invite closed", { accessEnded: true, inviteClosed: true }],
  ];

  describe.each(covers)("on the %s cover", (kind, over) => {
    it.each(names)("with video %s", (name) => {
      const video = SUMMARIES[name];
      const view = mount({}, video);
      view.change(over);
      report(video && parkedVideoSend(video));
      expect(page()).not.toContain("Saved to project");
      if (!SAFE.has(name)) {
        expect(page()).not.toContain("close this page");
        expect(page()).toMatch(/video/);
      }
      if (kind === "left" && SAFE.has(name)) {
        expect(page()).toContain("close this page");
      }
      if (kind === "invite closed") {
        expect(page()).toContain("Ask for a new link.");
      }
      for (const [cover] of vi.mocked(videoCover).mock.calls) {
        expect(typeof cover.children).toBe("string");
      }
    });
  });

  it("leads with the saved audio only when the audio is all saved", () => {
    const lead = "Your audio is saved to Hana's project.";
    const view = mount({}, SUMMARIES.held);
    view.change({ left: true });
    expect(page()).toContain(lead);
    for (const audio of ["partly-saved", "not-recorded"] as const) {
      view.change({ left: true, audio });
      expect(page()).not.toContain(lead);
      expect(page()).toContain("Some of your video is still on this device");
      expect(page()).not.toContain("close this page");
    }
    view.change({ left: true, captureSettled: false });
    expect(page()).not.toContain(lead);
  });

  it("says nothing about video on a cover that makes no claim about the recording", () => {
    const view = mount({}, SUMMARIES.held);
    view.change({ error: "room_full" });
    expect(page()).toContain("The room is full");
    expect(page()).not.toMatch(/video/);
  });

  it("changes nothing for a page that sends no video", () => {
    mount({ videoUploader: null });
    expect(
      screen.getByText("Saved to project. You can close this page."),
    ).toBeInTheDocument();
  });
});

const AUDIO_TEXT =
  "Part of your recording is still on this device. The host doesn’t have it yet.";
const PAGE_ONLY =
  "Some of your video is only on this page. It will be lost if you leave.";
const VIDEO_TEXT =
  "Some of your video is still on this device. The host doesn’t have it yet.";

const pageOnly = summary({ phase: "sending", pageOnly: true, ...unsent });

describe("GuestRoomApp Leave with video to send", () => {
  it("lets Leave go while only video sends, and asks first", async () => {
    mount({ download: vi.fn() }, SUMMARIES.sending);
    expect(leaveButton()).not.toHaveAttribute("aria-disabled");
    await userEvent.click(leaveButton());
    expect(dialog()).toHaveAccessibleDescription(VIDEO_TEXT);
    expect(
      screen.queryByRole("button", { name: "Save a local copy" }),
    ).toBeNull();
    await press("Leave anyway");
    expect(actions.leave).toHaveBeenCalledOnce();
  });

  it("holds Leave while the audio is still saving", () => {
    mount({ audio: "saving" }, SUMMARIES.sending);
    expect(leaveButton()).toHaveAttribute("aria-disabled", "true");
  });

  it("says page-only video will be lost", async () => {
    mount({}, pageOnly);
    await userEvent.click(leaveButton());
    expect(dialog()).toHaveAccessibleDescription(PAGE_ONLY);
    expect(
      screen.getByRole("button", { name: "Leave anyway" }),
    ).toBeInTheDocument();
  });

  it("Finish sending closes the dialog and wakes the video", async () => {
    mount({}, SUMMARIES.sending);
    await userEvent.click(leaveButton());
    await press("Finish sending");
    expect(dialog()).toBeNull();
    expect(actions.resumeVideo).toHaveBeenCalledOnce();
    expect(actions.resumeUpload).not.toHaveBeenCalled();
    expect(actions.leave).not.toHaveBeenCalled();
  });

  it("asks once when both are unsent, about the audio first", async () => {
    mount({ audio: "failed" }, pageOnly);
    await userEvent.click(leaveButton());
    expect(screen.getAllByRole("dialog")).toHaveLength(1);
    expect(dialog()).toHaveAccessibleDescription(`${AUDIO_TEXT} ${PAGE_ONLY}`);
    expect(
      screen.getByRole("button", { name: "Leave anyway" }),
    ).toBeInTheDocument();
  });

  it("asks on air about page-only video once the host is long gone", async () => {
    current.hostGone = true;
    mount({ state: "recording" }, pageOnly);
    await userEvent.click(leaveButton());
    expect(dialog()).toHaveAccessibleDescription(PAGE_ONLY);
  });

  it("does not ask on air about video that is on disk", async () => {
    current.hostGone = true;
    mount({ state: "recording" }, SUMMARIES.sending);
    await userEvent.click(leaveButton());
    expect(dialog()).toBeNull();
  });

  it("turns into the video prompt when the audio finishes while it is open", async () => {
    const view = mount({ audio: "failed" }, SUMMARIES.sending);
    await userEvent.click(leaveButton());
    expect(dialog()).toHaveAccessibleDescription(AUDIO_TEXT);
    expect(
      screen.getByRole("button", { name: "Leave and finish later" }),
    ).toBeInTheDocument();
    view.change({});
    expect(dialog()).toHaveAccessibleDescription(VIDEO_TEXT);
    await press("Finish sending");
    expect(actions.recover).not.toHaveBeenCalled();
    expect(actions.resumeVideo).toHaveBeenCalledOnce();
  });

  it("asks before leaving while video is held on the device", async () => {
    mount({}, SUMMARIES.held);
    await userEvent.click(leaveButton());
    expect(dialog()).toHaveAccessibleDescription(VIDEO_TEXT);
    expect(actions.leave).not.toHaveBeenCalled();
    await press("Finish sending");
    expect(actions.resumeVideo).toHaveBeenCalledOnce();
  });

  it("does not reopen by itself when video stops asking and then sends again", async () => {
    mount({}, SUMMARIES.sending);
    await userEvent.click(leaveButton());
    report(noBucket);
    expect(dialog()).toBeNull();
    report(SUMMARIES.sending);
    expect(dialog()).toBeNull();
  });

  it.each([
    ["checking", SUMMARIES.checking],
    ["held with no bucket", noBucket],
    ["stopped", SUMMARIES.stopped],
    ["sent", SUMMARIES.sent],
    ["never", SUMMARIES.never],
  ])("does not ask when video is %s", async (name, video) => {
    mount({}, video);
    const exit = SAFE.has(name) ? done() : leaveButton();
    await userEvent.click(exit);
    expect(dialog()).toBeNull();
    expect(actions.leave).toHaveBeenCalledOnce();
  });
});

describe("GuestRoomApp Done with video to send", () => {
  describe.each(["partly-saved", "not-recorded"] as const)(
    "after a %s take",
    (audio) => {
      it("asks while video sends", async () => {
        mount({ audio }, SUMMARIES.sending);
        await userEvent.click(done());
        expect(dialog()).toHaveAccessibleDescription(VIDEO_TEXT);
        expect(actions.leave).not.toHaveBeenCalled();
        expect(window.close).not.toHaveBeenCalled();
      });

      it("asks while video is held on the device", async () => {
        mount({ audio }, SUMMARIES.held);
        await userEvent.click(done());
        expect(dialog()).toHaveAccessibleDescription(VIDEO_TEXT);
        expect(window.close).not.toHaveBeenCalled();
      });

      it("leaves without closing the window while the host takes no video", async () => {
        mount({ audio }, noBucket);
        await userEvent.click(done());
        expect(actions.leave).toHaveBeenCalledOnce();
        expect(window.close).not.toHaveBeenCalled();
      });

      it.each(["sent", "discarded"] as const)(
        "closes once video is %s",
        async (name) => {
          mount({ audio }, SUMMARIES[name]);
          await userEvent.click(done());
          expect(window.close).toHaveBeenCalledOnce();
        },
      );
    },
  );
});

describe("GuestRoomApp beforeunload for video", () => {
  it("asks while video sends or is held, and stops when Finish sending cannot help", () => {
    mount({}, SUMMARIES.sending);
    expect(unloadAsks()).toBe(true);
    report(SUMMARIES.held);
    expect(unloadAsks()).toBe(true);
    report(noBucket);
    expect(unloadAsks()).toBe(false);
  });

  it("leaves a take in progress to the audio keeper", () => {
    mount({ state: "recording" }, SUMMARIES.sending);
    expect(unloadAsks()).toBe(false);
  });

  it("asks nothing after the guest left", () => {
    const view = mount({}, pageOnly);
    view.change({ left: true });
    report(parkedVideoSend(pageOnly));
    expect(unloadAsks()).toBe(false);
  });

  it("asks nothing after the guest left with video held", () => {
    const view = mount({}, SUMMARIES.held);
    view.change({ left: true });
    report(parkedVideoSend(SUMMARIES.held!));
    expect(unloadAsks()).toBe(false);
  });
});

const PIECE = "Sharecut Recordings/room1/0/p_g/video-0";

function seedPiece(fs: FakeSyncOpfs, state: "open" | "sealed" | "sent") {
  fs.seed(`${PIECE}.mp4`, new Uint8Array(8));
  fs.seed(
    `${PIECE}.json`,
    new TextEncoder().encode(
      JSON.stringify({
        v: 1,
        take: 0,
        segment: 0,
        rung: "1080p30",
        startSec: 0,
        state,
        ...(state === "open"
          ? {}
          : { bytes: 8, durationSec: 2, sha256: "a".repeat(64) }),
        ...(state === "sent" ? { atMs: 1 } : {}),
      }),
    ),
  );
}

describe("GuestRoomApp offers a copy of unsent video on the covers", () => {
  const HEADING = "Unsent video on this device (1 part)";

  function device(state: "open" | "sealed" | "sent" | null) {
    const fs = createFakeSyncOpfs();
    if (state) seedPiece(fs, state);
    const locks = commandLocks();
    const getDirectory = vi.fn(async () => fs.root);
    Object.defineProperties(navigator, {
      storage: { configurable: true, value: { getDirectory } },
      locks: { configurable: true, value: locks },
    });
    return { fs, locks, getDirectory };
  }

  afterEach(() => {
    Reflect.deleteProperty(navigator, "storage");
    Reflect.deleteProperty(navigator, "locks");
  });

  async function cover(over: Over, video: VideoSendSummary) {
    const view = mount({ identity: true }, video);
    view.change({ identity: true, ...over });
    report(parkedVideoSend(video));
    await act(async () => {});
    return view;
  }

  it("lists the video on a removed guest's reloaded page, which never heard from the send queue", async () => {
    device("sealed");
    mount({
      accessEnded: true,
      identity: true,
      removedSend: removedSaved({ videoCutShort: true }),
    });

    expect(
      await screen.findByRole("button", {
        name: "Save a copy of take 1, part 1",
      }),
    ).toBeInTheDocument();
    expect(page()).toContain(
      "Saved to project, except the end of your video, which is still on this device.",
    );
    expect(page()).not.toContain("couldn't check");
  });

  it.each([
    ["the room sends no video", "saved", null, true],
    ["their video was all sent", "saved", summary({ phase: "sent" }), true],
    ["their video has not been sent", "saved", SUMMARIES.held, false],
    ["their video is not checked yet", "saved", SUMMARIES.checking, false],
    ["part of a take is missing", "partly-saved", SUMMARIES.never, false],
    ["the host discarded the take", "saved", SUMMARIES.never, false, true],
    ["their audio did not all arrive", "failed", SUMMARIES.never, false],
  ] as const)(
    "says a refused guest's recording is saved only when %s",
    async (_when, audio, video, says, discarded: boolean = false) => {
      device(null);
      const closed = {
        accessEnded: true,
        identity: true,
        audio,
        videoUploader: video ? {} : null,
        discarded,
        removedSend: {
          kind: "closed" as const,
          refused: true,
          takes: null,
          audio: false,
          unreadable: false,
        },
      };
      // The video send reports while the room is up, then the guest is removed.
      const open = {
        discarded,
        identity: true,
        audio,
        videoUploader: closed.videoUploader,
      };
      const view = mount(open, video);
      view.change(open);
      if (video) report(parkedVideoSend(video));
      view.change(closed);
      await act(async () => {});

      expect(page()).toContain(
        "Hana isn't accepting more recordings from you.",
      );
      expect(
        page().includes("Your recording is saved to Hana's project."),
      ).toBe(says);
    },
  );

  it("offers a video copy to a removed guest the host refused", async () => {
    device("sealed");
    mount({
      accessEnded: true,
      identity: true,
      removedSend: {
        kind: "closed",
        refused: true,
        takes: null,
        audio: false,
        unreadable: false,
      },
    });

    expect(
      await screen.findByRole("button", {
        name: "Save a copy of take 1, part 1",
      }),
    ).toBeInTheDocument();
    expect(page()).toContain("Hana isn't accepting more recordings from you.");
  });

  it("lists no part the removed send put on the host whole", async () => {
    const h = device("sealed");
    mount({
      accessEnded: true,
      identity: true,
      removedSend: {
        kind: "unsent",
        videoUnsent: false,
        videoHeld: new Set(["0:0"]),
        audio: true,
      },
    });

    await vi.waitFor(() => expect(h.getDirectory).toHaveBeenCalled());
    await act(async () => {});
    expect(screen.queryByText(HEADING)).toBeNull();
  });

  it.each([
    ["left", { left: true }],
    ["session ended", { accessEnded: true }],
  ])("on the %s cover", async (_, over) => {
    device("sealed");
    await cover(over, SUMMARIES.held!);

    expect(
      await screen.findByRole("heading", { name: HEADING }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Save a copy of take 1, part 1" }),
    ).toBeInTheDocument();
  });

  it.each(["sent", "discarded", "none"] as const)(
    "reads nothing when video is %s",
    async (name) => {
      const h = device("sealed");
      await cover({ left: true }, SUMMARIES[name]!);

      expect(h.getDirectory).not.toHaveBeenCalled();
      expect(screen.queryByText(HEADING)).toBeNull();
    },
  );

  it("shows nothing when the device holds no unsent piece", async () => {
    const h = device(null);
    await cover({ left: true }, SUMMARIES.gone!);

    await vi.waitFor(() => expect(h.getDirectory).toHaveBeenCalled());
    expect(screen.queryByText(HEADING)).toBeNull();
    expect(screen.queryByText(/We couldn't read/)).toBeNull();
  });

  const UNREAD = "We couldn't read all the video on this device.";
  const refusal = () => new DOMException("refused", "SecurityError");

  it.each([
    ["left", { left: true }],
    ["session ended", { accessEnded: true }],
  ])("on the %s cover says refused storage was not read", async (_, over) => {
    const h = device("sealed");
    h.getDirectory.mockRejectedValueOnce(refusal());
    await cover(over, SUMMARIES.held!);

    expect(await screen.findByText(UNREAD)).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Check again" }));

    expect(
      await screen.findByRole("heading", { name: HEADING }),
    ).toBeInTheDocument();
    expect(screen.queryByText(UNREAD)).toBeNull();
  });

  it("says refused storage was not read when the send was never checked", async () => {
    const h = device(null);
    h.getDirectory.mockRejectedValue(refusal());
    await cover({ accessEnded: true }, SUMMARIES.checking!);

    expect(await screen.findByText(UNREAD)).toBeInTheDocument();
  });

  it("says nothing about refused storage when video is only on the page", async () => {
    const h = device(null);
    h.getDirectory.mockRejectedValue(refusal());
    await cover({ left: true }, SUMMARIES.gone!);

    await vi.waitFor(() => expect(h.getDirectory).toHaveBeenCalled());
    expect(screen.queryByText(UNREAD)).toBeNull();
  });

  it("says nothing in a browser without device storage", async () => {
    Object.defineProperty(navigator, "storage", {
      configurable: true,
      value: {},
    });
    await cover({ left: true }, SUMMARIES.held!);

    expect(screen.queryByText(UNREAD)).toBeNull();
  });

  it("waits for a part still being written, then offers it", async () => {
    const h = device("open");
    let release: () => void = () => undefined;
    void h.locks.request(
      "sharecut-video:room1:0:p_g:0",
      () => new Promise<void>((done) => (release = done)),
    );
    await cover({ left: true }, SUMMARIES.held!);
    expect(await screen.findByText("Finishing this part…")).toBeInTheDocument();

    release();

    expect(
      await screen.findByRole(
        "button",
        { name: "Save a copy of take 1, part 1" },
        { timeout: 4000 },
      ),
    ).toBeInTheDocument();
  });
});

describe("a removed guest's cover with video on the device", () => {
  it("takes the removed send's word over the room's video summary", () => {
    const view = mount({}, SUMMARIES.held);
    view.change({ accessEnded: true, removedSend: removedSaved() });

    expect(page()).toContain("Saved to project. You can close this page.");
    expect(page()).not.toContain("hasn't been sent");
  });

  it("shows the sending line alone while the removed send runs", () => {
    const view = mount({}, SUMMARIES.held);
    view.change({
      audio: "saving",
      accessEnded: true,
      removedSend: { kind: "sending", percent: 40 },
    });

    expect(page()).toContain("Saving · 40% · keep this page open");
    expect(page()).not.toContain("hasn't been sent");
  });
});
