import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ComponentProps } from "react";
import { StrictMode } from "react";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  onTestFinished,
  vi,
} from "vitest";
import {
  addTrackCommand,
  fetchProjectStorage,
  landHostRecordSession,
  loadHostRecordFeed,
  loadHostRecordSessions,
  loadHostRecordState,
  mintRecordRecoveryLink,
  postHostRecordCommand,
  revokeRecordRecoveryLink,
  setRecordSessionNameCommand,
} from "../../api";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { refreshDocumentProject } from "../../document/applyDocumentUpdate";
import { sourceMapOf } from "../../edit/pickupTarget";
import { answerQuestion, useAskStore } from "../../feedback/ask";
import { useDawKeymapListener } from "../../keymap/listener";
import { TAKE_REASON } from "../../record/deviceSheet";
import { HostRoomProvider } from "../../record/hostRoomContext";
import { useRecordHostStore } from "../../record/hostStore";
import {
  createOpfsSink,
  keeperMetaPath,
  MemorySink,
  OpfsUnavailableError,
  parseKeeperMeta,
} from "../../record/keeper/store";
import { MIC_DENIED_COPY, MIC_RETRY_LABEL } from "../../record/micPermission";
import { ROOM_TONE_ASKED_TOAST } from "../../record/roomToneAsk";
import {
  RECORD_ROOM_RECONNECTING_COPY,
  ROOM_TONE_PROMPT_COPY,
  storageLowCopy,
} from "../../record/types";
import { type HostRoomCapture, useHostRoom } from "../../record/useHostRoom";
import { shareProjectKey } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { first } from "../../test/at";
import {
  minimalProject,
  recordParticipant,
  recordSnapshot,
  sessionSuggestionView,
} from "../../test/fixtures";
import { seedPendingKeeper } from "../../test/keepers";
import { localPanel, storagePanel } from "../../test/storageFixtures";
import { stubViewportShell } from "../../test/viewportShell";
import { HISTORY_ROOT_ID } from "../../types/project";
import { BUSY_REASON } from "../../ui/disabledReason";
import { takeAutoRoom, writeOpenIntent } from "../../utils/openIntent";
import { toastCopy } from "../../utils/toastCatalog";
import { FrameAlerts } from "../frame/FrameAlerts";
import { storedItem } from "./inboxStoryData";
import { RecordStage } from "./RecordStage";
import { confirmRemovePerson } from "./recordStageConfirms";
import { StageHost } from "./StageHost";
import { Flow, type ShareFlow } from "./shareFlowContext";

const { exec, roomTone } = vi.hoisted(() => ({
  exec: vi.fn(async () => ({ status: "ok" as const })),
  roomTone: {
    status: "idle" as string,
    error: null as string | null,
    ready: false,
    captureReady: true,
    record: vi.fn(),
    skip: vi.fn(),
    retry: vi.fn(),
  },
}));

vi.mock("../../commands/execute", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../commands/execute")>();
  return { ...actual, execute: exec };
});

vi.mock("../../record/useRoomToneCapture", () => ({
  useRoomToneCapture: () => ({
    status: roomTone.status,
    error: roomTone.error,
    ready: roomTone.ready,
    captureReady: roomTone.captureReady,
    record: roomTone.record,
    recordMissingBed: vi.fn(),
    skip: roomTone.skip,
    retry: roomTone.retry,
  }),
}));

vi.mock("../../record/useInputPeakDb", () => ({
  useInputPeakDb: () => ({
    levelDb: Number.NEGATIVE_INFINITY,
    peakHoldDb: Number.NEGATIVE_INFINITY,
    clipped: false,
    suspended: false,
    resume: () => undefined,
    clearClip: () => undefined,
  }),
}));

const send = vi.fn();

vi.mock("../../record/hostWire", () => ({
  sendRecordHostCommand: (...args: unknown[]) => send(...args),
}));

const postTransport = vi.fn();
const refuse = vi.fn();

vi.mock("../../record/hostTransport", () => ({
  submitHostRecordTransport: (...args: unknown[]) => postTransport(...args),
}));

vi.mock("../../record/keeper/store", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../record/keeper/store")>();
  return {
    ...actual,
    createOpfsSink: vi.fn(async () => new actual.MemorySink()),
  };
});

const uploadStatus = vi.fn(async () => ({ segments: [] as Array<unknown> }));

vi.mock("../../document/applyDocumentUpdate", () => ({
  refreshDocumentProject: vi.fn(async () => undefined),
}));

vi.mock("../../api", () => ({
  loadHostRecordState: vi.fn(async () => null),
  fetchProjectStorage: vi.fn(),
  addTrackCommand: vi.fn(),
  setRecordSessionNameCommand: vi.fn(),
  loadHostRecordSessions: vi.fn(async () => []),
  loadHostRecordFeed: vi.fn(),
  mintRecordRecoveryLink: vi.fn(),
  revokeRecordRecoveryLink: vi.fn(async () => undefined),
  landHostRecordSession: vi.fn(async () => ({ clips: [], conflicts: [] })),
  revokeHostRoom: vi.fn(async () => undefined),
  postHostRecordCommand: vi.fn(),
  refuseRemovedAudio: (...args: unknown[]) => refuse(...args),
  hostRecordUploadTransport: () => ({
    status: () => uploadStatus(),
    put: async () => ({
      acked: true,
      take_index: 0,
      participant_id: "p_host",
      segment_index: 0,
      part_seq: 0,
      file_ack: false,
    }),
  }),
}));

const hostPerson = () =>
  recordParticipant({
    participant_id: "p_host",
    role: "host",
    display_name: "Host",
  });

const avaGuest = () =>
  recordParticipant({
    participant_id: "p_g",
    role: "guest",
    display_name: "Ava",
  });

const lobby = recordSnapshot({
  session_id: "room1",
  state: "lobby",
  take_index: -1,
  recording_ms: 0,
  start_blockers: [],
});

function KeymapProbe() {
  useDawKeymapListener();
  return null;
}

function Harness({ capture = {} }: { capture?: HostRoomCapture }) {
  const room = useHostRoom(capture, { hydrate: true });
  return (
    <HostRoomProvider value={room}>
      <KeymapProbe />
      <main>
        <FrameAlerts>
          <RecordStage />
        </FrameAlerts>
      </main>
    </HostRoomProvider>
  );
}

const setTargetCalls = () =>
  exec.mock.calls.filter((call: unknown[]) => call[0] === "record.setTarget");

const mount = (capture: HostRoomCapture = {}) =>
  render(<Harness capture={capture} />);

const setRoom = (patch: Partial<ReturnType<typeof recordSnapshot>> = {}) =>
  useRecordHostStore.getState().setSnapshot({ ...lobby, ...patch });

const record = () => screen.getByRole("button", { name: "Record" });

async function openMore() {
  await userEvent.click(screen.getByRole("button", { name: "More" }));
  return screen.findByRole("dialog", { name: "More" });
}

async function openDevices() {
  const more = await openMore();
  await userEvent.click(within(more).getByRole("button", { name: "Devices…" }));
  return screen.findByRole("dialog", { name: "Devices" });
}

beforeEach(() => {
  stubViewportShell("desktop");
  clearRegisteredCommands();
  registerDawCommands();
  send.mockReset();
  exec.mockReset();
  exec.mockResolvedValue({ status: "ok" });
  postTransport.mockReset();
  uploadStatus.mockReset();
  uploadStatus.mockResolvedValue({ segments: [] });
  vi.mocked(loadHostRecordSessions).mockReset();
  vi.mocked(loadHostRecordSessions).mockResolvedValue([]);
  vi.mocked(loadHostRecordFeed).mockImplementation(async (path) => ({
    sessions: await loadHostRecordSessions(path),
    inboxOther: [],
    inboxCheckedAt: null,
  }));
  vi.mocked(mintRecordRecoveryLink).mockReset();
  vi.mocked(revokeRecordRecoveryLink).mockReset();
  vi.mocked(revokeRecordRecoveryLink).mockResolvedValue(undefined);
  vi.mocked(landHostRecordSession).mockReset();
  vi.mocked(landHostRecordSession).mockResolvedValue({
    clips: [],
    conflicts: [],
    roomToneAsks: [],
  });
  vi.mocked(refreshDocumentProject).mockReset();
  vi.mocked(refreshDocumentProject).mockResolvedValue(minimalProject());
  vi.mocked(addTrackCommand).mockReset();
  vi.mocked(fetchProjectStorage).mockReset();
  vi.mocked(fetchProjectStorage).mockResolvedValue(localPanel());
  vi.mocked(setRecordSessionNameCommand).mockReset();
  vi.mocked(loadHostRecordState).mockReset();
  vi.mocked(loadHostRecordState).mockImplementation(
    async () => useRecordHostStore.getState().snapshot,
  );
  roomTone.status = "idle";
  roomTone.error = null;
  roomTone.ready = false;
  roomTone.captureReady = true;
  roomTone.record.mockReset();
  vi.mocked(createOpfsSink).mockReset();
  vi.mocked(createOpfsSink).mockResolvedValue(new MemorySink());
  useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
  useDawStore.setState({ stage: "record" });
  const store = useRecordHostStore.getState();
  store.setSnapshot(null);
  store.setTransportError(null);
  store.setConnected(true);
  store.setCaptureHealth(null);
  store.setKeeperStorage(null, null);
  store.resetConnection();
  store.setTakeClipping(null);
  store.setPeerLevels({});
});

afterEach(() => {
  useRecordHostStore.getState().resetConnection();
  Reflect.deleteProperty(navigator, "storage");
  clearRegisteredCommands();
});

describe("Record stage host phone Comments sheet (#4660)", () => {
  const comment = (id: string, author: string, body = `say ${id}`) => ({
    id,
    take_index: 0,
    recording_ms: 4000,
    pressed_wall_ms: 0,
    author,
    body,
  });
  const peek = () =>
    document.querySelector(".sys-room-view-peek") as HTMLElement;
  const badge = () => document.querySelector(".sys-dock-badge--inline");
  const sheet = () =>
    screen.queryByRole("dialog", { name: "Comments and takes" });
  const recording = (comments: ReturnType<typeof comment>[] = []) => ({
    participants: [hostPerson(), avaGuest()],
    state: "recording" as const,
    take_index: 0,
    comments,
  });

  it("starts collapsed to the peek bar during a live take on a phone", async () => {
    stubViewportShell("phone");
    setRoom(recording());
    mount();
    await waitFor(() => expect(peek()).toBeInTheDocument());
    expect(sheet()).toBeNull();
    expect(peek()).toHaveAttribute("aria-expanded", "false");
    expect(document.documentElement).not.toHaveAttribute("data-room-sheet");
  });

  it("keeps the sheet open before the take on a phone, and collapses it when the take starts", async () => {
    stubViewportShell("phone");
    setRoom({ participants: [hostPerson(), avaGuest()] });
    mount();
    await waitFor(() => expect(sheet()).toBeVisible());
    act(() => setRoom({ ...recording(), server_time_ns: 9 }));
    await waitFor(() => expect(sheet()).toBeNull());
    expect(peek()).toHaveAttribute("aria-expanded", "false");
  });

  it("labels the host's dock on a phone, and leaves the desktop dock bare", async () => {
    stubViewportShell("phone");
    setRoom(recording());
    const { unmount } = mount();
    await waitFor(() => expect(peek()).toBeInTheDocument());
    const dock = document.querySelector(".sys-dock") as HTMLElement;
    expect(dock).toHaveAttribute("data-labelled");
    const words = [...dock.querySelectorAll(".sys-dock-label")].map(
      (label) => label.textContent,
    );
    expect(words).toEqual(["Mute", "Comment", "Pause", "More"]);
    expect(dock.querySelector(".sys-record-hint")).toHaveTextContent(
      "Hold to stop",
    );
    unmount();
  });

  it("guard: the desktop host's dock stays unlabelled", async () => {
    setRoom(recording());
    mount();
    await waitFor(() =>
      expect(
        screen.getByRole("complementary", { name: "Comments and takes" }),
      ).toBeVisible(),
    );
    const dock = document.querySelector(".sys-dock") as HTMLElement;
    expect(dock).not.toHaveAttribute("data-labelled");
    expect(dock.querySelector(".sys-dock-label")).toBeNull();
  });

  it("guard: keeps the open Comments rail on a desktop host during a take", async () => {
    setRoom(recording());
    mount();
    await waitFor(() =>
      expect(
        screen.getByRole("complementary", { name: "Comments and takes" }),
      ).toBeVisible(),
    );
    expect(peek()).toBeNull();
  });

  it("badges a guest's comment, not the host's own, and announces nothing", async () => {
    stubViewportShell("phone");
    const announce = vi.fn();
    const original = useDawStore.getState().announceStatus;
    useDawStore.setState({ announceStatus: announce });
    onTestFinished(() => useDawStore.setState({ announceStatus: original }));
    setRoom(recording([comment("c1", "p_g", "before")]));
    mount();
    await waitFor(() => expect(peek()).toBeInTheDocument());
    expect(badge()).toBeNull();
    announce.mockClear();
    act(() =>
      setRoom({
        ...recording([
          comment("c1", "p_g", "before"),
          comment("c2", "p_host", "mine"),
          comment("c3", "p_g", "Marker"),
        ]),
        server_time_ns: 10,
      }),
    );
    expect(badge()).toBeNull();
    act(() =>
      setRoom({
        ...recording([
          comment("c1", "p_g", "before"),
          comment("c2", "p_host", "mine"),
          comment("c3", "p_g", "Marker"),
          comment("c4", "p_g", "a real note"),
        ]),
        server_time_ns: 11,
      }),
    );
    expect(badge()).toHaveTextContent("1");
    expect(peek()).toHaveAccessibleName(/1 ?unread$/);
    expect(announce).not.toHaveBeenCalled();
  });

  it("does not count the comments already in the room when the snapshot drops and returns", async () => {
    stubViewportShell("phone");
    const existing = [1, 2, 3, 4, 5].map((n) => comment(`c${n}`, "p_g"));
    setRoom(recording(existing));
    mount();
    await waitFor(() => expect(peek()).toBeInTheDocument());
    act(() => useRecordHostStore.getState().setSnapshot(null));
    await waitFor(() => expect(peek()).toBeNull());
    act(() => setRoom({ ...recording(existing), server_time_ns: 20 }));
    await waitFor(() => expect(peek()).toBeInTheDocument());
    expect(badge()).toBeNull();
    act(() =>
      setRoom({
        ...recording([...existing, comment("c6", "p_g")]),
        server_time_ns: 21,
      }),
    );
    expect(badge()).toHaveTextContent("1");
  });
  it("guard: a dropped snapshot is not a new room, so the count of the returning room is kept", async () => {
    stubViewportShell("phone");
    const existing = [1, 2, 3].map((n) => comment(`c${n}`, "p_g"));
    setRoom(recording(existing));
    mount();
    await waitFor(() => expect(peek()).toBeInTheDocument());
    act(() => useRecordHostStore.getState().setSnapshot(null));
    await waitFor(() => expect(peek()).toBeNull());
    act(() =>
      setRoom({
        ...recording([...existing, comment("c4", "p_g")]),
        server_time_ns: 50,
      }),
    );
    await waitFor(() => expect(peek()).toBeInTheDocument());
    expect(badge()).toHaveTextContent("1");
  });

  it("guard: the first room after a mount with no snapshot adopts the store", async () => {
    stubViewportShell("phone");
    useRecordHostStore.getState().setSnapshot(null);
    mount();
    act(() => setRoom(recording([comment("c1", "p_g")])));
    await waitFor(() => expect(peek()).toBeInTheDocument());
    expect(badge()).toBeNull();
    act(() =>
      setRoom({
        ...recording([comment("c1", "p_g"), comment("c2", "p_g")]),
        server_time_ns: 60,
      }),
    );
    expect(badge()).toHaveTextContent("1");
  });

  it("starts the count afresh when the session id changes to a new room", async () => {
    stubViewportShell("phone");
    const existing = [1, 2, 3].map((n) => comment(`c${n}`, "p_g"));
    setRoom(recording([comment("old", "p_g")]));
    mount();
    await waitFor(() => expect(peek()).toBeInTheDocument());
    act(() =>
      setRoom({
        ...recording(existing),
        session_id: "room2",
        server_time_ns: 30,
      }),
    );
    expect(badge()).toBeNull();
    act(() =>
      setRoom({
        ...recording([...existing, comment("c4", "p_g")]),
        session_id: "room2",
        server_time_ns: 31,
      }),
    );
    expect(badge()).toHaveTextContent("1");
  });

  // Reads the DOM insertions of one synchronous act, so a badge that shows for
  // a frame and is then removed still fails the test.
  const switchRoomBadgeInserts = async (strict = false) => {
    stubViewportShell("phone");
    setRoom(recording([comment("old", "p_g")]));
    if (strict) {
      render(
        <StrictMode>
          <Harness capture={{}} />
        </StrictMode>,
      );
    } else {
      mount();
    }
    await waitFor(() => expect(peek()).toBeInTheDocument());
    const inserted: string[] = [];
    const watch = new MutationObserver(() => {});
    watch.observe(document.body, { childList: true, subtree: true });
    act(() =>
      setRoom({
        ...recording([1, 2, 3].map((n) => comment(`n${n}`, "p_g"))),
        session_id: "room2",
        server_time_ns: 40,
      }),
    );
    for (const record of watch.takeRecords()) {
      for (const node of record.addedNodes) {
        if (
          node instanceof Element &&
          (node.matches(".sys-dock-badge--inline") ||
            node.querySelector(".sys-dock-badge--inline"))
        ) {
          inserted.push(node.outerHTML);
        }
      }
    }
    watch.disconnect();
    return inserted;
  };

  it("never commits a badge for the new room's comments while switching rooms", async () => {
    expect(await switchRoomBadgeInserts()).toEqual([]);
    expect(badge()).toBeNull();
  });

  it("never commits that badge under StrictMode either", async () => {
    expect(await switchRoomBadgeInserts(true)).toEqual([]);
    expect(badge()).toBeNull();
  });
});

describe("Record stage", () => {
  it("mounts inside the shell without its own heading or landmarks", async () => {
    setRoom({ participants: [hostPerson(), avaGuest()] });
    const { baseElement } = mount();
    await waitFor(() => expect(record()).toBeEnabled());
    expect(screen.queryByRole("heading", { level: 1 })).toBeNull();
    expect(screen.getAllByRole("main")).toHaveLength(1);
    expect(screen.queryByRole("contentinfo")).toBeNull();
    expect(
      screen.getByRole("group", { name: "Recording controls" }),
    ).toBeVisible();
    await expectNoA11yViolations(baseElement);
  });

  it("marks a guest who said they are not wearing headphones on their tile", async () => {
    setRoom({
      participants: [
        hostPerson(),
        avaGuest(),
        recordParticipant({
          participant_id: "p_b",
          display_name: "Bea",
          headphones_ack: false,
        }),
      ],
    });
    mount();
    await waitFor(() => expect(record()).toBeEnabled());
    expect(
      screen.getByRole("group", { name: /^Bea.*not wearing headphones/ }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("group", { name: /^Ava/ }),
    ).not.toHaveAccessibleName(/not wearing headphones/);
  });

  it("removes a guest from the tile menu after a confirm, and keeps them on Keep", async () => {
    setRoom({ participants: [hostPerson(), avaGuest()] });
    mount();
    await waitFor(() => expect(record()).toBeEnabled());
    expect(
      screen.queryByRole("button", { name: /Options for Host/ }),
    ).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Options for Ava" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Remove from room" }),
    );
    const asked = useAskStore.getState().pending;
    expect(asked?.question.title).toBe("Remove Ava from the room?");
    expect(asked?.question.message).toContain(
      "What they recorded before this can still reach the project",
    );
    answerQuestion(asked?.id as number, false);
    await waitFor(() => expect(useAskStore.getState().pending).toBeNull());
    expect(send).not.toHaveBeenCalledWith(
      "RemoveParticipant",
      expect.anything(),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Options for Ava" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Remove from room" }),
    );
    const confirm = useAskStore.getState().pending;
    expect(confirm).not.toBeNull();
    answerQuestion(confirm?.id as number, true);
    await waitFor(() =>
      expect(send).toHaveBeenCalledWith("RemoveParticipant", {
        participant_id: avaGuest().participant_id,
      }),
    );
  });

  it.each([
    [
      "succeeds",
      "ShareCut won't accept any more audio from Ava in this recording session.",
    ],
    [
      "fails",
      "Removed Ava, but couldn't confirm that their recordings were stopped.",
    ],
    ["is not removed", "Couldn't confirm that Ava was removed"],
  ])(
    "with the checkbox ticked, refuses after the removal and says when it %s",
    async (outcome, said) => {
      setRoom({ participants: [hostPerson(), avaGuest()] });
      mount();
      await waitFor(() => expect(record()).toBeEnabled());
      const order: string[] = [];
      vi.mocked(postHostRecordCommand).mockImplementation(async () => {
        order.push("remove");
        if (outcome === "is not removed") throw new Error("offline");
        const room = useRecordHostStore.getState().snapshot;
        if (!room) throw new Error("no room");
        return room;
      });
      refuse.mockReset();
      refuse.mockImplementation(async () => {
        order.push("refuse");
        if (outcome === "fails") throw new Error("busy");
      });
      act(() => confirmRemovePerson("p_a", "Ava"));
      const asked = useAskStore.getState().pending;
      expect(asked?.question.option?.label).toBe(
        "Also stop adding recordings they already made",
      );
      expect(asked?.question.option?.hint).toBe(
        "Audio still uploading or in temporary storage won't be added. Anything already in the episode, or already received from their page, stays, but their room tone is added only if a take of theirs is kept. You can't undo this.",
      );
      await act(async () => answerQuestion(asked?.id as number, "with-option"));
      await waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toContain(said),
      );
      expect(order).toEqual(
        outcome === "is not removed" ? ["remove"] : ["remove", "refuse"],
      );
      expect(send).not.toHaveBeenCalledWith(
        "RemoveParticipant",
        expect.anything(),
      );
    },
  );

  it("offers no checkbox on a share page, where refusing audio is not allowed", () => {
    useDawStore.setState({ projectPath: shareProjectKey("tok") });
    act(() => confirmRemovePerson("p_a", "Ava"));
    const asked = useAskStore.getState().pending;
    expect(asked?.question.option).toBeUndefined();
    expect(asked?.question.message).not.toContain("unless you stop");
    answerQuestion(asked?.id as number, false);
  });

  it.each([
    [1, "Someone with the producer link is looking in"],
    [3, "3 people with the producer link are looking in"],
  ])(
    "shows %i looking in on the host page, and nothing for none",
    async (watchers, text) => {
      setRoom({ participants: [hostPerson(), avaGuest()] });
      mount();
      await waitFor(() => expect(record()).toBeEnabled());
      expect(document.querySelector(".sys-room-looking-in")).toBeNull();
      act(() =>
        setRoom({
          participants: [hostPerson(), avaGuest()],
          watchers,
          server_time_ns: 5,
        }),
      );
      await waitFor(() =>
        expect(
          document.querySelector(".sys-room-looking-in"),
        ).toHaveTextContent(text),
      );
      act(() =>
        setRoom({
          participants: [hostPerson(), avaGuest()],
          watchers: 0,
          server_time_ns: 6,
        }),
      );
      await waitFor(() =>
        expect(document.querySelector(".sys-room-looking-in")).toBeNull(),
      );
    },
  );

  it.each([-1, 2.5, 100, "2"])(
    "shows no looking-in line for a count that is not a count: %s",
    async (bad) => {
      setRoom({ participants: [hostPerson(), avaGuest()] });
      mount();
      await waitFor(() => expect(record()).toBeEnabled());
      act(() =>
        setRoom({
          participants: [hostPerson(), avaGuest()],
          watchers: bad as unknown as number,
          server_time_ns: 5,
        }),
      );
      expect(document.querySelector(".sys-room-looking-in")).toBeNull();
    },
  );

  it("announces the first looking-in arrival to the host once, politely, in the lobby only", async () => {
    setRoom({ participants: [hostPerson(), avaGuest()], watchers: 0 });
    mount();
    await waitFor(() => expect(record()).toBeEnabled());
    const line = "Someone with the producer link is looking in";
    const polite = () =>
      [...document.querySelectorAll("[aria-live='polite'] .sr-only")].map(
        (el) => el.textContent,
      );
    expect(polite()).not.toContain(line);
    act(() =>
      setRoom({
        participants: [hostPerson(), avaGuest()],
        state: "recording",
        take_index: 0,
        watchers: 1,
        server_time_ns: 5,
      }),
    );
    expect(polite()).not.toContain(line);
    act(() =>
      setRoom({
        participants: [hostPerson(), avaGuest()],
        state: "lobby",
        take_index: 0,
        watchers: 0,
        server_time_ns: 6,
      }),
    );
    act(() =>
      setRoom({
        participants: [hostPerson(), avaGuest()],
        state: "lobby",
        take_index: 0,
        watchers: 1,
        server_time_ns: 7,
      }),
    );
    expect(polite()).toContain(line);
  });

  it("shows a guest's video coming in without reading its growing amount aloud", () => {
    const guest = avaGuest();
    setRoom({ participants: [hostPerson(), guest] });
    mount();
    const arrived = (bytes: number) =>
      act(() =>
        useRecordHostStore.getState().setVideoArrivals([
          {
            participantId: guest.participant_id,
            bytes,
            state: "arriving",
            diskFull: false,
            again: false,
          },
        ]),
      );
    arrived(1_200_000_000);
    const row = screen.getByText(
      "Ava's video is coming in, 1.2 GB so far. Keep this page open.",
    );
    expect(row.closest("[aria-live]")).toHaveAttribute("aria-live", "off");
    const spoken = screen.getByText(
      "Ava's video is coming in. Keep this page open.",
    );
    expect(spoken).toHaveClass("sr-only");
    arrived(1_300_000_000);
    expect(screen.getByText(/1\.3 GB so far/)).toBeInTheDocument();
    expect(spoken).toBeInTheDocument();
    act(() => useRecordHostStore.getState().setVideoArrivals([]));
    expect(screen.queryByText(/video is coming in/)).toBeNull();
  });

  it("announces the first arrival in each room to the host and drops the note when nobody is looking in", async () => {
    setRoom({ participants: [hostPerson(), avaGuest()], watchers: 0 });
    mount();
    await waitFor(() => expect(record()).toBeEnabled());
    const line = "Someone with the producer link is looking in";
    const polite = () =>
      [...document.querySelectorAll("[aria-live='polite'] .sr-only")].map(
        (el) => el.textContent,
      );
    const room = (session_id: string, watchers: number, ns: number) =>
      act(() =>
        setRoom({
          participants: [hostPerson(), avaGuest()],
          session_id,
          watchers,
          server_time_ns: ns,
        }),
      );
    room("room1", 1, 5);
    expect(polite()).toContain(line);
    room("room1", 0, 6);
    expect(polite()).not.toContain(line);
    room("room2", 0, 7);
    expect(polite()).not.toContain(line);
    room("room2", 1, 8);
    expect(polite()).toContain(line);
  });

  it("changes the polite region again for a second room that opens at one, straight after a first", async () => {
    setRoom({ participants: [hostPerson(), avaGuest()], watchers: 0 });
    mount();
    await waitFor(() => expect(record()).toBeEnabled());
    const region = document.querySelector(
      ".stage-host-record-notices",
    ) as Element;
    const room = (session_id: string, watchers: number, ns: number) =>
      act(() =>
        setRoom({
          participants: [hostPerson(), avaGuest()],
          session_id,
          watchers,
          server_time_ns: ns,
        }),
      );
    room("room1", 0, 4);
    room("room1", 1, 5);
    const added: string[] = [];
    const watch = new MutationObserver((records) => {
      for (const record of records) {
        for (const node of record.addedNodes) {
          if (node.textContent?.includes("looking in")) {
            added.push(node.textContent);
          }
        }
      }
    });
    watch.observe(region, { childList: true, subtree: true });
    room("room2", 1, 6);
    await Promise.resolve();
    watch.disconnect();
    expect(added).toEqual(["Someone with the producer link is looking in"]);
    added.length = 0;
    const again = new MutationObserver((records) => {
      for (const record of records) {
        for (const node of record.addedNodes)
          added.push(node.textContent ?? "");
      }
    });
    again.observe(region, { childList: true, subtree: true });
    room("room2", 3, 7);
    await Promise.resolve();
    again.disconnect();
    expect(added).toEqual([]);
  });

  describe("who joins or leaves", () => {
    const patProducer = () =>
      recordParticipant({
        participant_id: "p_p",
        role: "producer",
        display_name: "Pat",
      });
    const samGuest = () =>
      recordParticipant({
        participant_id: "p_s",
        role: "guest",
        display_name: "Sam",
      });
    const polite = () =>
      [...document.querySelectorAll("[aria-live='polite'] .sr-only")].map(
        (el) => el.textContent ?? "",
      );

    it("tells the host when a producer drops, and never names the host", async () => {
      setRoom({ participants: [hostPerson(), avaGuest(), patProducer()] });
      mount();
      await waitFor(() => expect(record()).toBeEnabled());
      expect(polite().filter((text) => /joined|left/.test(text))).toEqual([]);
      act(() =>
        setRoom({
          participants: [
            hostPerson(),
            avaGuest(),
            { ...patProducer(), connected: false },
          ],
          server_time_ns: 5,
        }),
      );
      expect(polite()).toContain("Pat left");
      expect(polite().some((text) => text.includes("Host"))).toBe(false);
    });

    it("tells the host when a guest joins during a take", async () => {
      setRoom({
        participants: [hostPerson(), avaGuest()],
        state: "recording",
        take_index: 0,
      });
      mount();
      await waitFor(() =>
        expect(
          document.querySelector(".stage-host-record-notices"),
        ).not.toBeNull(),
      );
      act(() =>
        setRoom({
          participants: [hostPerson(), avaGuest(), samGuest()],
          state: "recording",
          take_index: 0,
          server_time_ns: 5,
        }),
      );
      expect(polite()).toContain("Sam joined");
    });

    it("gives a looking-in rise and a leave in one snapshot one note each", async () => {
      setRoom({
        participants: [hostPerson(), avaGuest(), patProducer()],
        watchers: 0,
      });
      mount();
      await waitFor(() => expect(record()).toBeEnabled());
      act(() =>
        setRoom({
          participants: [hostPerson(), avaGuest()],
          watchers: 1,
          server_time_ns: 5,
        }),
      );
      const line = "Someone with the producer link is looking in";
      expect(polite().filter((text) => text === line)).toHaveLength(1);
      expect(polite().filter((text) => text === "Pat left")).toHaveLength(1);
    });
  });

  describe("who declined or left", () => {
    const jonGuest = () =>
      recordParticipant({
        participant_id: "p_jon",
        role: "guest",
        display_name: "Jon",
      });
    const annekeGuest = () =>
      recordParticipant({
        participant_id: "p_anneke",
        role: "guest",
        display_name: "Anneke",
      });

    it("shows an inline notice when a declined guest frees an Invite slot, without using RoomAlert or adding a tile, and clears on Dismiss", async () => {
      setRoom({
        participants: [hostPerson(), { ...jonGuest(), consented: null }],
        server_time_ns: 1,
      });
      const { baseElement } = mount();
      await waitFor(() => expect(screen.getByText("Jon")).toBeInTheDocument());
      expect(screen.getAllByRole("button", { name: /^Invite/ })).toHaveLength(
        2,
      );

      act(() =>
        setRoom({
          participants: [hostPerson(), { ...jonGuest(), consented: false }],
          server_time_ns: 2,
        }),
      );

      const strip = document.querySelector(
        ".stage-host-record-notices",
      ) as HTMLElement;
      expect(within(strip).getByText("Jon declined")).toBeVisible();
      expect(screen.queryByRole("alert")).toBeNull();
      expect(screen.getAllByRole("button", { name: /^Invite/ })).toHaveLength(
        3,
      );
      await expectNoA11yViolations(baseElement);

      await userEvent.click(
        within(strip).getByRole("button", { name: "Dismiss Jon declined" }),
      );
      expect(within(strip).queryByText("Jon declined")).toBeNull();

      // Still gone on a later snapshot: stays dismissed.
      act(() =>
        setRoom({
          participants: [
            hostPerson(),
            { ...jonGuest(), consented: false, connected: false },
          ],
          server_time_ns: 3,
        }),
      );
      expect(within(strip).queryByText("Jon declined")).toBeNull();
    });

    it("clears the notice when the person rejoins on the same id or a fresh tab", async () => {
      setRoom({
        participants: [hostPerson(), jonGuest(), annekeGuest()],
        server_time_ns: 1,
      });
      mount();
      await waitFor(() => expect(record()).toBeEnabled());

      act(() =>
        setRoom({
          participants: [
            hostPerson(),
            { ...jonGuest(), consented: false },
            { ...annekeGuest(), connected: false },
          ],
          server_time_ns: 2,
        }),
      );
      const strip = document.querySelector(
        ".stage-host-record-notices",
      ) as HTMLElement;
      expect(within(strip).getByText("Jon declined")).toBeVisible();
      expect(within(strip).getByText("Anneke left")).toBeVisible();

      // Jon accepts on same id; Anneke rejoins in a new tab with a new participant_id.
      act(() =>
        setRoom({
          participants: [
            hostPerson(),
            { ...jonGuest(), consented: true },
            { ...annekeGuest(), connected: false },
            recordParticipant({
              participant_id: "p_anneke_new",
              role: "guest",
              display_name: "Anneke",
              consented: null,
            }),
          ],
          server_time_ns: 3,
        }),
      );
      expect(within(strip).queryByText("Jon declined")).toBeNull();
      expect(within(strip).queryByText("Anneke left")).toBeNull();
    });

    it("does not duplicate a pre-take guest leave in sr-only notes, even on Dismiss or take start, while keeping mid-take drops on their tile", async () => {
      setRoom({
        participants: [hostPerson(), annekeGuest()],
        server_time_ns: 1,
      });
      mount();
      await waitFor(() => expect(record()).toBeEnabled());

      act(() =>
        setRoom({
          participants: [hostPerson(), { ...annekeGuest(), connected: false }],
          server_time_ns: 2,
        }),
      );
      const strip = document.querySelector(
        ".stage-host-record-notices",
      ) as HTMLElement;
      expect(within(strip).getByText("Anneke left")).toBeVisible();
      const srTexts = () =>
        [...strip.querySelectorAll(".sr-only")].map((el) => el.textContent);
      expect(srTexts()).not.toContain("Anneke left");

      // Dismissing does not resurrect the sr-only duplicate.
      await userEvent.click(
        within(strip).getByRole("button", { name: "Dismiss Anneke left" }),
      );
      expect(within(strip).queryByText("Anneke left")).toBeNull();
      expect(srTexts()).not.toContain("Anneke left");

      // Starting a take does not re-announce the earlier pre-take leave either.
      act(() =>
        setRoom({
          participants: [
            hostPerson(),
            { ...annekeGuest(), connected: false },
            jonGuest(),
          ],
          state: "recording",
          take_index: 0,
          server_time_ns: 3,
        }),
      );
      expect(srTexts()).not.toContain("Anneke left");

      // Dropping during a take keeps Jon's tile (no inline notice) and still announces via sr-only.
      act(() =>
        setRoom({
          participants: [
            hostPerson(),
            { ...annekeGuest(), connected: false },
            { ...jonGuest(), connected: false },
          ],
          state: "recording",
          take_index: 0,
          server_time_ns: 4,
        }),
      );
      expect(strip.querySelectorAll(".stage-host-note")).toHaveLength(0);
      expect(srTexts()).toContain("Jon left");
    });

    it("keeps a dismissed notice cleared across RecordStage remounts", async () => {
      setRoom({
        participants: [hostPerson(), { ...jonGuest(), consented: false }],
        server_time_ns: 1,
      });
      const first = mount();
      const strip = document.querySelector(
        ".stage-host-record-notices",
      ) as HTMLElement;
      expect(within(strip).getByText("Jon declined")).toBeVisible();
      await userEvent.click(
        within(strip).getByRole("button", { name: "Dismiss Jon declined" }),
      );
      expect(within(strip).queryByText("Jon declined")).toBeNull();
      first.unmount();

      mount();
      const remountedStrip = document.querySelector(
        ".stage-host-record-notices",
      ) as HTMLElement;
      expect(within(remountedStrip).queryByText("Jon declined")).toBeNull();
    });
  });

  it("does not make a host alone in the room wait for a guest", async () => {
    setRoom({ participants: [hostPerson()] });
    const { baseElement } = mount();
    await waitFor(() => expect(record()).toBeEnabled());
    expect(record()).not.toHaveAccessibleDescription(/guest/i);
    await expectNoA11yViolations(baseElement);
  });

  it("disables Record with Joining the room while nobody recorded is in", async () => {
    setRoom({ participants: [], start_blockers: [{ code: "no_recorder" }] });
    mount();
    await waitFor(() =>
      expect(record()).toHaveAccessibleDescription("Joining the room."),
    );
    expect(record()).toBeGated();
  });

  describe("with a guest who has not joined", () => {
    const pendingGuest = (id: string, name: string) =>
      recordParticipant({
        participant_id: id,
        role: "guest",
        display_name: name,
        consented: null,
      });
    const row = (id: string, name: string) => ({
      code: "consent_pending" as const,
      participant_id: id,
      display_name: name,
    });
    const waiting = (
      extra: Partial<ReturnType<typeof recordSnapshot>> = {},
    ) => ({
      participants: [hostPerson(), pendingGuest("p_ben", "Ben")],
      start_blockers: [row("p_ben", "Ben")],
      pre_roll_enabled: false,
      ...extra,
    });
    const starts = () =>
      postTransport.mock.calls.filter((call: unknown[]) => call[0] === "Start");
    const prompt = () =>
      screen.queryByRole("group", {
        name: /haven't joined|hasn't joined|hasn't rejoined/,
      });

    beforeEach(() => {
      useRecordHostStore.getState().setStartPromptOpen(false);
      exec.mockImplementation((async (
        id: string,
        args: Record<string, unknown> = {},
        opts?: { skipWhen?: boolean },
      ) => {
        if (id === "record.start" || id === "room.take") {
          const actual = await vi.importActual<
            typeof import("../../commands/execute")
          >("../../commands/execute");
          return actual.execute(id, args, opts);
        }
        return { status: "ok" as const };
      }) as never);
    });

    afterEach(() => {
      useRecordHostStore.getState().setStartPromptOpen(false);
    });

    it("leaves Record enabled and says who in its description", async () => {
      setRoom(waiting());
      mount();
      await waitFor(() => expect(record()).toBeEnabled());
      expect(record()).toHaveAccessibleDescription(
        "Ben hasn't joined and won't be recorded.",
      );
      expect(prompt()).toBeNull();
    });

    it("opens the prompt from the Record button and sends no Start", async () => {
      setRoom(waiting());
      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Record" }),
      );
      const group = await screen.findByRole("group", {
        name: "Ben hasn't joined and won't be recorded.",
      });
      expect(within(group).getByRole("button", { name: "Wait" })).toHaveFocus();
      expect(starts()).toHaveLength(0);
    });

    it("opens the prompt from R, and a second R does nothing", async () => {
      setRoom(waiting());
      mount();
      await screen.findByRole("button", { name: "Record" });
      await userEvent.keyboard("r");
      await screen.findByRole("group", {
        name: "Ben hasn't joined and won't be recorded.",
      });
      const recordStarts = () =>
        exec.mock.calls.filter((call: unknown[]) => call[0] === "record.start")
          .length;
      expect(recordStarts()).toBe(1);
      await userEvent.keyboard("r");
      expect(starts()).toHaveLength(0);
      expect(prompt()).not.toBeNull();
    });

    it("starts without exactly the person shown, then closes", async () => {
      postTransport.mockResolvedValue(undefined);
      setRoom(waiting());
      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Record" }),
      );
      await userEvent.click(
        await screen.findByRole("button", { name: "Start without Ben" }),
      );
      await waitFor(() => expect(starts()).toHaveLength(1));
      expect(starts()[0]).toEqual([
        "Start",
        { expected_take_index: -1, without: ["p_ben"] },
      ]);
      expect(exec).toHaveBeenCalledWith(
        "record.start",
        { without: ["p_ben"] },
        expect.anything(),
      );
      expect(prompt()).toBeNull();
    });

    it("Wait and Escape close it without a Start and return focus to Record", async () => {
      setRoom(waiting());
      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Record" }),
      );
      await userEvent.click(
        await screen.findByRole("button", { name: "Wait" }),
      );
      expect(prompt()).toBeNull();
      expect(record()).toHaveFocus();
      await userEvent.click(record());
      await screen.findByRole("group", { name: /hasn't joined/ });
      await userEvent.keyboard("{Escape}");
      await waitFor(() => expect(prompt()).toBeNull());
      expect(starts()).toHaveLength(0);
    });

    it("updates the names in place when someone else arrives, and keeps focus off the action", async () => {
      setRoom(waiting());
      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Record" }),
      );
      (
        await screen.findByRole("button", { name: "Start without Ben" })
      ).focus();
      act(() =>
        setRoom(
          waiting({
            participants: [
              hostPerson(),
              pendingGuest("p_ben", "Ben"),
              pendingGuest("p_cy", "Cy"),
            ],
            start_blockers: [row("p_ben", "Ben"), row("p_cy", "Cy")],
            server_time_ns: 5,
          }),
        ),
      );
      const group = await screen.findByRole("group", {
        name: "Ben and Cy haven't joined and won't be recorded.",
      });
      expect(
        within(group).getByRole("button", { name: "Start without Ben and Cy" }),
      ).toBeInTheDocument();
      expect(within(group).getByRole("button", { name: "Wait" })).toHaveFocus();
      expect(starts()).toHaveLength(0);
    });

    it("closes without starting when everyone has joined", async () => {
      setRoom(waiting());
      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Record" }),
      );
      await screen.findByRole("group", { name: /hasn't joined/ });
      act(() =>
        setRoom({
          participants: [hostPerson(), avaGuest()],
          start_blockers: [],
          pre_roll_enabled: false,
          server_time_ns: 6,
        }),
      );
      await waitFor(() => expect(prompt()).toBeNull());
      expect(starts()).toHaveLength(0);
    });

    it("keeps Record disabled with the mic-off reason when nobody has accepted", async () => {
      setRoom(
        waiting({
          participants: [
            recordParticipant({
              participant_id: "p_host",
              role: "host",
              display_name: "Host",
              consented: false,
            }),
            pendingGuest("p_ben", "Ben"),
          ],
        }),
      );
      mount();
      await waitFor(() => expect(record()).toBeGated());
      expect(record()).toHaveAccessibleDescription(
        "Your mic is off. Start is available when a guest has accepted.",
      );
    });

    it("closes a prompt that a local blocker hid, and does not reopen it when the blocker clears", async () => {
      setRoom(waiting());
      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Record" }),
      );
      await screen.findByRole("group", { name: /hasn't joined/ });
      const micOff = (consented: boolean, tick: number) =>
        waiting({
          participants: [
            recordParticipant({
              participant_id: "p_host",
              role: "host",
              display_name: "Host",
              consented,
            }),
            pendingGuest("p_ben", "Ben"),
          ],
          server_time_ns: tick,
        });
      act(() => setRoom(micOff(false, 5)));
      await waitFor(() => expect(prompt()).toBeNull());
      act(() => setRoom(micOff(true, 6)));
      await waitFor(() => expect(record()).toBeEnabled());
      expect(prompt()).toBeNull();
      expect(useRecordHostStore.getState().startPromptOpen).toBe(false);
    });

    const stoppedTake = (over: Record<string, unknown> = {}) =>
      waiting({
        state: "stopped",
        take_index: 0,
        takes: [
          {
            take_index: 0,
            consented_participant_ids: ["p_host"],
            session_start_wall_ms: 0,
            session_start_iso: "2026-07-23T00:00:00Z",
            pauses: [],
          },
        ],
        ...over,
      });

    it("refuses a prompt while the dock shows Saving, and keeps the phone Comments sheet", async () => {
      stubViewportShell("phone");
      setRoom(stoppedTake());
      mount();
      await screen.findAllByText(/^Saving · 0 of 1/);
      await userEvent.keyboard("r");
      await waitFor(() =>
        expect(
          exec.mock.calls.filter(
            (call: unknown[]) => call[0] === "record.start",
          ),
        ).toHaveLength(1),
      );
      await waitFor(() =>
        expect(useRecordHostStore.getState().startPromptOpen).toBe(false),
      );
      expect(prompt()).toBeNull();
      expect(document.querySelector(".sys-room-comments--yield")).toBeNull();
      expect(starts()).toHaveLength(0);
    });

    it("closes a prompt asked for from elsewhere during Saving, and does not reopen it", async () => {
      setRoom(stoppedTake());
      mount();
      await screen.findAllByText(/^Saving · 0 of 1/);
      act(() => useRecordHostStore.getState().setStartPromptOpen(true));
      expect(useRecordHostStore.getState().startPromptOpen).toBe(false);
      act(() => setRoom(waiting({ server_time_ns: 7 })));
      await waitFor(() => expect(record()).toBeEnabled());
      expect(prompt()).toBeNull();
    });

    it("keeps focus on Record after Start without is confirmed from the keyboard", async () => {
      let release = () => {};
      postTransport.mockReturnValue(
        new Promise<void>((resolve) => {
          release = resolve;
        }),
      );
      setRoom(waiting());
      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Record" }),
      );
      (
        await screen.findByRole("button", { name: "Start without Ben" })
      ).focus();
      await userEvent.keyboard("{Enter}");
      await waitFor(() => expect(starts()).toHaveLength(1));
      expect(record()).toBeGated();
      await act(async () => release());
      await waitFor(() => expect(record()).toHaveFocus());
    });

    it("closes an open prompt when the host leaves the Record stage", async () => {
      setRoom(waiting());
      const view = mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Record" }),
      );
      await screen.findByRole("group", { name: /hasn't joined/ });
      act(() => useDawStore.setState({ stage: "edit" }));
      view.unmount();
      expect(useRecordHostStore.getState().startPromptOpen).toBe(false);
    });
  });

  it("makes the first room and opens Invite when Home sent the host here", async () => {
    writeOpenIntent("/tmp/p.json", { autoRoom: true });
    mount();
    await waitFor(() =>
      expect(exec).toHaveBeenCalledWith(
        "record.createRoom",
        {},
        { skipWhen: true },
      ),
    );
    await waitFor(() =>
      expect(exec).toHaveBeenCalledWith(
        "share.manage",
        { at: "record" },
        { skipWhen: true },
      ),
    );
    expect(takeAutoRoom("/tmp/p.json")).toBe(false);
  });

  it("does not make a room on its own without Home's intent", async () => {
    mount();
    await screen.findByRole("button", { name: "Create record room" });
    expect(exec).not.toHaveBeenCalledWith(
      "record.createRoom",
      expect.anything(),
      expect.anything(),
    );
  });

  it("creates a record room in place when none exists", async () => {
    const { baseElement } = mount();
    const create = await screen.findByRole("button", {
      name: "Create record room",
    });
    expect(screen.getByText("No record room yet")).toBeInTheDocument();
    expect(
      screen.queryByRole("group", { name: "Recording controls" }),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Record" }),
    ).not.toBeInTheDocument();
    exec.mockImplementationOnce(async () => {
      useDawStore
        .getState()
        .announceStatus("Record room created and guest link copied");
      useRecordHostStore.getState().setSnapshot(lobby);
      return { status: "ok" as const };
    });
    await userEvent.click(create);
    expect(exec).toHaveBeenCalledWith(
      "record.createRoom",
      {},
      { skipWhen: true },
    );
    await waitFor(() => expect(record()).toBeVisible());
    await expectNoA11yViolations(baseElement);
  });

  describe("previous session summary", () => {
    const ended = {
      session_id: "old",
      number: 1,
      planned_number: 1,
      name: null,
      state: "ended" as const,
      target_kind: null,
      takes: [{ take_index: 0, recording_ms: 61_000 }],
      participants: [
        {
          participant_id: "p_g",
          display_name: "Ava",
          role: "guest" as const,
          track_id: null,
          recovery_status: "received" as const,
          missing_takes: [],
          landed_takes: [0],
          land_failed_takes: [],
          conflict_reason: null,
          recovery_link: null,
        },
      ],
      landed: true,
      ended_at: "2026-10-25T12:00:00Z",
    };

    it("shows the card above Start Session 2 when no room is open", async () => {
      vi.mocked(loadHostRecordSessions).mockResolvedValue([ended]);
      const { baseElement } = mount();
      const card = await screen.findByRole("region", {
        name: "Session 1 · Sun 25 Oct",
      });
      expect(within(card).getByRole("listitem").textContent).toBe(
        "Ava → to New track Received",
      );
      expect(within(card).getByText("1 person · 1 take · 1:01")).toBeVisible();
      const create = screen.getByRole("button", { name: "Start Session 2" });
      expect(
        card.compareDocumentPosition(create) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
      await expectNoA11yViolations(baseElement);
    });

    const lost = (failed_sec: number) => ({
      ...ended,
      participants: [
        {
          ...first(ended.participants),
          video: {
            saved_sec: 0,
            arriving_sec: 0,
            sending_sec: 0,
            held: [],
            not_agreed_sec: 0,
            unfinished_sec: 0,
            failed_sec,
            refused: [],
            unused: [],
          },
        },
      ],
    });
    const newer = {
      ...ended,
      session_id: "newer",
      number: 2,
      planned_number: 2,
      ended_at: "2026-10-26T12:00:00Z",
    };
    const olderName = "Session 1 · Sun 25 Oct";
    const newerName = "Session 2 · Mon 26 Oct";
    const dismissName = `Dismiss video notice from ${olderName}`;

    it("keeps an older card whose video is missing until it is dismissed, and again when more goes missing", async () => {
      localStorage.clear();
      useDawStore.getState().hydrate("/tmp/loss.json", minimalProject());
      vi.mocked(loadHostRecordSessions).mockResolvedValue([lost(60), newer]);
      const view = mount();
      const dismiss = await screen.findByRole("button", { name: dismissName });
      expect(
        screen.queryByRole("button", { name: /Dismiss .*Session 2/ }),
      ).not.toBeInTheDocument();
      await expectNoA11yViolations(view.baseElement);
      await userEvent.click(dismiss);
      expect(
        screen.queryByRole("region", { name: olderName }),
      ).not.toBeInTheDocument();
      expect(screen.getByRole("region", { name: newerName })).toHaveFocus();
      view.unmount();

      vi.mocked(loadHostRecordSessions).mockResolvedValue([lost(61), newer]);
      const same = mount();
      await screen.findByRole("region", { name: newerName });
      expect(
        screen.queryByRole("region", { name: olderName }),
      ).not.toBeInTheDocument();
      same.unmount();

      vi.mocked(loadHostRecordSessions).mockResolvedValue([lost(62), newer]);
      mount();
      expect(
        await screen.findByRole("button", { name: dismissName }),
      ).toBeInTheDocument();
    });

    it("offers no Dismiss on the newest card, which shows anyway", async () => {
      localStorage.clear();
      useDawStore.getState().hydrate("/tmp/loss.json", minimalProject());
      vi.mocked(loadHostRecordSessions).mockResolvedValue([lost(60)]);
      mount();
      await screen.findByRole("region", { name: olderName });
      expect(
        screen.queryByRole("button", { name: /Dismiss/ }),
      ).not.toBeInTheDocument();
    });

    it("moves all of a participant's session clips to the picked track in one command", async () => {
      const base = minimalProject();
      const row = (id: string, track: string, source: string, start: number) =>
        ({
          id,
          track_id: track,
          source_id: source,
          timeline_start: start,
        }) as never;
      useDawStore.getState().hydrate("/tmp/p.json", {
        ...base,
        tracks: [
          { id: "t_ava", label: "Ava" },
          { id: "t_host", label: "Host" },
        ] as never,
        clips: {
          clip_count: 4,
          tracks: {
            t_ava: [
              row("c1", "t_ava", "rec-old-0-p_g-x", 1.25),
              row("c2", "t_ava", "rec-old-1-p_g-x", 30),
              row("c3", "t_ava", "rec-older-0-p_g-x", 2),
            ],
            t_host: [row("c4", "t_host", "rec-old-0-p_host-x", 1.25)],
          },
        },
      });
      vi.mocked(loadHostRecordSessions).mockResolvedValue([
        {
          ...ended,
          participants: [{ ...first(ended.participants), track_id: "t_ava" }],
        },
      ]);
      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Track for Ava: Ava" }),
      );
      await userEvent.click(
        screen.getByRole("menuitemradio", { name: "Host" }),
      );
      expect(exec).toHaveBeenCalledWith(
        "edit.moveClips",
        {
          clips: [
            { clip_id: "c1", timeline_start: 1.25, track_id: "t_host" },
            { clip_id: "c2", timeline_start: 30, track_id: "t_host" },
          ],
          timesHeadId: HISTORY_ROOT_ID,
        },
        { skipWhen: true },
      );
      expect(loadHostRecordSessions).toHaveBeenCalledTimes(1);
    });

    const seedClips = (avaTrack: string, otherTrack = "t_host") => {
      const row = (id: string, track: string, source: string) =>
        ({
          id,
          track_id: track,
          source_id: source,
          timeline_start: 0,
        }) as never;
      useDawStore.getState().hydrate("/tmp/p.json", {
        ...minimalProject(),
        tracks: [
          { id: "t_ava", label: "Ava" },
          { id: "t_host", label: "Host" },
        ] as never,
        clips: {
          clip_count: 2,
          tracks: {
            [otherTrack]: [row("c2", otherTrack, "rec-other-0-p_g-x")],
            [avaTrack]: [
              ...(avaTrack === otherTrack
                ? [row("c2", otherTrack, "rec-other-0-p_g-x")]
                : []),
              row("c1", avaTrack, "rec-old-0-p_g-x"),
            ],
          },
        },
      });
    };

    it("re-reads the card when the session's clips change track elsewhere, such as Undo", async () => {
      seedClips("t_ava", "t_host");
      vi.mocked(loadHostRecordSessions).mockResolvedValueOnce([
        {
          ...ended,
          participants: [{ ...first(ended.participants), track_id: "t_ava" }],
        },
      ]);
      mount();
      const card = await screen.findByRole("region", { name: /^Session 1/ });
      expect(within(card).getByRole("listitem").textContent).toContain("Ava");
      vi.mocked(loadHostRecordSessions).mockResolvedValue([
        {
          ...ended,
          participants: [{ ...first(ended.participants), track_id: "t_host" }],
        },
      ]);
      act(() => seedClips("t_host", "t_ava"));
      await waitFor(() =>
        expect(loadHostRecordSessions).toHaveBeenCalledTimes(2),
      );
      await waitFor(() =>
        expect(
          screen.getByRole("region", { name: /^Session 1/ }).textContent,
        ).toContain("Host"),
      );
    });

    it("does not re-read the card when unrelated clips change", async () => {
      seedClips("t_ava", "t_host");
      vi.mocked(loadHostRecordSessions).mockResolvedValue([
        {
          ...ended,
          participants: [{ ...first(ended.participants), track_id: "t_ava" }],
        },
      ]);
      mount();
      await screen.findByRole("region", { name: /^Session 1/ });
      act(() => seedClips("t_ava", "t_ava"));
      await new Promise((r) => setTimeout(r, 50));
      expect(loadHostRecordSessions).toHaveBeenCalledTimes(1);
    });

    it("announces why a track change failed and leaves the card alone", async () => {
      useDawStore.getState().hydrate("/tmp/p.json", {
        ...minimalProject(),
        tracks: [
          { id: "t_ava", label: "Ava" },
          { id: "t_host", label: "Host" },
        ] as never,
        clips: {
          clip_count: 1,
          tracks: {
            t_ava: [
              {
                id: "c1",
                track_id: "t_ava",
                source_id: "rec-old-0-p_g-x",
                timeline_start: 0,
              } as never,
            ],
          },
        },
      });
      exec.mockResolvedValue({
        status: "disabled",
        reason: "Edits not allowed",
      } as never);
      vi.mocked(loadHostRecordSessions).mockResolvedValue([
        {
          ...ended,
          participants: [{ ...first(ended.participants), track_id: "t_ava" }],
        },
      ]);
      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Track for Ava: Ava" }),
      );
      await userEvent.click(
        screen.getByRole("menuitemradio", { name: "Host" }),
      );
      await waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Could not change the track: Edits not allowed",
        ),
      );
      expect(loadHostRecordSessions).toHaveBeenCalledTimes(1);
    });

    const handoffProject = () => {
      const row = (id: string, track: string, source: string, start: number) =>
        ({
          id,
          track_id: track,
          source_id: source,
          timeline_start: start,
        }) as never;
      useDawStore.getState().hydrate("/tmp/p.json", {
        ...minimalProject(),
        tracks: [{ id: "t_ava", label: "Ava" }] as never,
        clips: {
          clip_count: 4,
          tracks: {
            t_ava: [
              row("c1", "t_ava", "rec-old-1-p_g-x", 42.5),
              row("c2", "t_ava", "rec-old-0-p_g-x", 12.25),
              row("c3", "t_ava", "rec-older-0-p_g-x", 1),
            ],
          },
        },
      });
    };
    const withAva = (over: object = {}) =>
      vi.mocked(loadHostRecordSessions).mockResolvedValue([
        {
          ...ended,
          participants: [{ ...first(ended.participants), track_id: "t_ava" }],
          ...over,
        },
      ]);

    it("Edit Session 1 opens Edit, seeks to the session start and selects its clips", async () => {
      handoffProject();
      withAva();
      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Edit Session 1" }),
      );
      await waitFor(() =>
        expect(useDawStore.getState().selection).toEqual({
          kind: "clip",
          id: "c2",
          trackId: "t_ava",
          ids: ["c2", "c1"],
        }),
      );
      const ids = (exec.mock.calls as unknown[][]).map((c) => c[0]);
      expect(ids).toEqual(["stage.edit", "transport.seek"]);
      expect(exec).toHaveBeenNthCalledWith(
        2,
        "transport.seek",
        { sec: 12.25 },
        { skipWhen: true },
      );
    });

    it("offers no Edit button without clips or before landing", async () => {
      useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
      withAva();
      const { unmount } = mount();
      await screen.findByRole("region", { name: /^Session 1/ });
      expect(
        screen.queryByRole("button", { name: /^Edit session/i }),
      ).not.toBeInTheDocument();
      unmount();
      handoffProject();
      withAva({ landed: false });
      mount();
      await screen.findByRole("region", { name: /^Session 1/ });
      expect(
        screen.queryByRole("button", { name: /^Edit session/i }),
      ).not.toBeInTheDocument();
    });

    describe("Review pickup", () => {
      const staged = { landed: false, number: null, target_kind: "insert" };
      const suggested = (sessionId: string) => {
        useDawStore.getState().hydrate("/tmp/p.json", {
          ...minimalProject(),
          session_suggestions: [
            sessionSuggestionView({ id: "ss-9", session_id: sessionId }),
          ],
        });
      };

      it("opens Review on the session's pickup instead of Edit", async () => {
        suggested("old");
        withAva(staged);
        mount();
        expect(
          screen.queryByRole("button", { name: /^Edit session/i }),
        ).not.toBeInTheDocument();
        await userEvent.click(
          await screen.findByRole("button", { name: "Review pickup" }),
        );
        expect(useDawStore.getState().pendingReviewItem).toBe("session:ss-9");
        expect(exec).toHaveBeenCalledWith(
          "stage.review",
          { section: "queue" },
          { skipWhen: true },
        );
      });

      it("clears the request when Review does not open", async () => {
        suggested("old");
        withAva(staged);
        exec.mockImplementationOnce(async () => ({
          status: "disabled" as never,
        }));
        mount();
        await userEvent.click(
          await screen.findByRole("button", { name: "Review pickup" }),
        );
        await waitFor(() =>
          expect(useDawStore.getState().pendingReviewItem).toBeNull(),
        );
      });

      it("ignores a suggestion for another session", async () => {
        suggested("other");
        withAva(staged);
        mount();
        await screen.findByRole("region", { name: /^Last session/ });
        expect(
          screen.queryByRole("button", { name: "Review pickup" }),
        ).not.toBeInTheDocument();
      });

      it("shows Edit when no suggestion is pending", async () => {
        handoffProject();
        withAva();
        mount();
        expect(
          await screen.findByRole("button", { name: "Edit Session 1" }),
        ).toBeInTheDocument();
        expect(
          screen.queryByRole("button", { name: "Review pickup" }),
        ).not.toBeInTheDocument();
      });
    });

    it("New track makes a track named for the person, then moves their clips there keeping starts", async () => {
      handoffProject();
      withAva();
      vi.mocked(addTrackCommand).mockResolvedValue({});
      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Track for Ava: Ava" }),
      );
      const items = screen.getAllByRole("menuitemradio");
      expect(items.map((i) => i.textContent)).toEqual(["Ava"]);
      await userEvent.click(
        screen.getByRole("menuitem", { name: "New track" }),
      );
      await waitFor(() =>
        expect(exec).toHaveBeenCalledWith(
          "edit.moveClips",
          {
            clips: [
              { clip_id: "c1", timeline_start: 42.5, track_id: "ava" },
              { clip_id: "c2", timeline_start: 12.25, track_id: "ava" },
            ],
            timesHeadId: HISTORY_ROOT_ID,
          },
          { skipWhen: true },
        ),
      );
      expect(addTrackCommand).toHaveBeenCalledWith("/tmp/p.json", {
        track_id: "ava",
        label: "Ava",
        speaker: "Ava",
      });
    });

    it("gives the new track a unique id when the name's slug is taken", async () => {
      handoffProject();
      const project = useDawStore.getState().project;
      act(() =>
        useDawStore.getState().hydrate("/tmp/p.json", {
          ...project!,
          tracks: [
            { id: "t_ava", label: "Ava" },
            { id: "ava", label: "Other" },
          ] as never,
        }),
      );
      withAva();
      vi.mocked(addTrackCommand).mockResolvedValue({});
      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Track for Ava: Ava" }),
      );
      await userEvent.click(
        screen.getByRole("menuitem", { name: "New track" }),
      );
      await waitFor(() =>
        expect(exec).toHaveBeenCalledWith(
          "edit.moveClips",
          expect.objectContaining({
            clips: expect.arrayContaining([
              expect.objectContaining({ track_id: "ava_2" }),
            ]),
          }),
          { skipWhen: true },
        ),
      );
      expect(addTrackCommand).toHaveBeenCalledWith("/tmp/p.json", {
        track_id: "ava_2",
        label: "Ava",
        speaker: "Ava",
      });
    });

    it("does not seek or select when Edit cannot open", async () => {
      handoffProject();
      withAva();
      useDawStore.getState().setSelection(null, null);
      exec.mockResolvedValue({ status: "disabled", reason: "No" } as never);
      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Edit Session 1" }),
      );
      await waitFor(() =>
        expect(exec).toHaveBeenCalledWith("stage.edit", {}, { skipWhen: true }),
      );
      expect(exec).toHaveBeenCalledTimes(1);
      expect(useDawStore.getState().selection).toBeNull();
    });

    it("announces a failed move after New track and leaves the empty track", async () => {
      handoffProject();
      withAva();
      vi.mocked(addTrackCommand).mockResolvedValue({});
      exec.mockResolvedValue({
        status: "disabled",
        reason: "Unknown clip or track",
      } as never);
      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Track for Ava: Ava" }),
      );
      await userEvent.click(
        screen.getByRole("menuitem", { name: "New track" }),
      );
      await waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Could not change the track: Unknown clip or track",
        ),
      );
      expect(addTrackCommand).toHaveBeenCalledTimes(1);
    });

    it("announces when the track itself cannot be made and moves nothing", async () => {
      handoffProject();
      withAva();
      vi.mocked(addTrackCommand).mockRejectedValue(new Error("Server down"));
      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Track for Ava: Ava" }),
      );
      await userEvent.click(
        screen.getByRole("menuitem", { name: "New track" }),
      );
      await waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Could not change the track: Server down",
        ),
      );
      expect(exec).not.toHaveBeenCalledWith(
        "edit.moveClips",
        expect.anything(),
        expect.anything(),
      );
    });

    it("renames the session: sends its id and the name, then reads the sessions again", async () => {
      withAva();
      vi.mocked(setRecordSessionNameCommand).mockResolvedValue({});
      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Rename session" }),
      );
      await userEvent.type(
        screen.getByRole("textbox", { name: "Session name" }),
        "Cold open{Enter}",
      );
      await waitFor(() =>
        expect(setRecordSessionNameCommand).toHaveBeenCalledWith(
          "/tmp/p.json",
          "old",
          "Cold open",
        ),
      );
      await waitFor(() =>
        expect(loadHostRecordSessions).toHaveBeenCalledTimes(2),
      );
    });

    it("shows the saved name as the heading", async () => {
      withAva({ name: "Cold open" });
      mount();
      expect(
        await screen.findByRole("region", { name: "Cold open" }),
      ).toBeInTheDocument();
    });

    it("re-reads the card when the history head moves (undo or redo of a rename), not for other state", async () => {
      handoffProject();
      withAva({ name: "Cold open" });
      mount();
      await screen.findByRole("region", { name: "Cold open" });
      expect(loadHostRecordSessions).toHaveBeenCalledTimes(1);
      const project = useDawStore.getState().project!;
      act(() =>
        useDawStore.getState().hydrate("/tmp/p.json", {
          ...project,
          meta: { ...project.meta, name: "Other" },
        }),
      );
      expect(loadHostRecordSessions).toHaveBeenCalledTimes(1);
      withAva({ name: null });
      act(() =>
        useDawStore.getState().hydrate("/tmp/p.json", {
          ...project,
          history: { ...project.history, head_id: "h-undo" } as never,
        }),
      );
      await waitFor(() =>
        expect(loadHostRecordSessions).toHaveBeenCalledTimes(2),
      );
      expect(
        await screen.findByRole("region", { name: "Session 1 · Sun 25 Oct" }),
      ).toBeInTheDocument();
    });

    it("announces a failed rename and does not read the sessions again", async () => {
      withAva();
      vi.mocked(setRecordSessionNameCommand).mockRejectedValue(
        new Error("no landed record session: old"),
      );
      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Rename session" }),
      );
      await userEvent.type(
        screen.getByRole("textbox", { name: "Session name" }),
        "Cold open{Enter}",
      );
      await waitFor(() =>
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Could not rename the session: no landed record session: old",
        ),
      );
      expect(loadHostRecordSessions).toHaveBeenCalledTimes(1);
    });

    it("keeps Create record room when the last session has no number", async () => {
      vi.mocked(loadHostRecordSessions).mockResolvedValue([
        { ...ended, number: null },
      ]);
      mount();
      await screen.findByRole("region", { name: /^Last session/ });
      expect(
        screen.getByRole("button", { name: "Create record room" }),
      ).toBeInTheDocument();
    });

    it("shows no card while a room is open", async () => {
      vi.mocked(loadHostRecordSessions).mockResolvedValue([ended]);
      setRoom();
      mount();
      await waitFor(() => expect(record()).toBeVisible());
      expect(
        screen.queryByRole("region", { name: /Session 1/ }),
      ).not.toBeInTheDocument();
    });

    it("keeps only the empty state when the fetch fails", async () => {
      vi.mocked(loadHostRecordSessions).mockRejectedValue(new Error("down"));
      mount();
      expect(
        await screen.findByRole("button", { name: "Create record room" }),
      ).toBeInTheDocument();
      await waitFor(() => expect(loadHostRecordSessions).toHaveBeenCalled());
      expect(screen.queryByText(/Session 1/)).not.toBeInTheDocument();
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    });

    it("keeps an incomplete older session visible even when a newer session ended or a new room is open", async () => {
      const incompleteOlder = {
        ...ended,
        session_id: "s1",
        number: 1,
        participants: [
          {
            ...first(ended.participants),
            recovery_status: "incomplete" as const,
            missing_takes: [0],
            landed_takes: [],
          },
        ],
      };
      const newerComplete = {
        ...ended,
        session_id: "s2",
        number: 2,
        planned_number: 2,
      };
      vi.mocked(loadHostRecordSessions).mockResolvedValue([
        incompleteOlder,
        newerComplete,
      ]);
      const { unmount } = mount();
      expect(
        await screen.findByRole("region", { name: /^Session 1/ }),
      ).toBeVisible();
      expect(screen.getByRole("region", { name: /^Session 2/ })).toBeVisible();
      expect(
        screen.getByRole("button", { name: "Start Session 3" }),
      ).toBeVisible();
      unmount();

      // Still visible when a newer room is open.
      setRoom();
      mount();
      await waitFor(() => expect(record()).toBeVisible());
      expect(
        await screen.findByRole("region", { name: /^Session 1/ }),
      ).toBeVisible();
      expect(
        screen.queryByRole("region", { name: /^Session 2/ }),
      ).not.toBeInTheDocument();
    });

    it("keeps the card that says a removed guest was stopped, under a new room", async () => {
      const older = (audio: "can_refuse" | "refused") => ({
        ...ended,
        session_id: "stopped",
        removed_people: [
          {
            participant_id: "p_noor",
            display_name: "Noor",
            recorded_until: [],
            video: null,
            audio,
            inbox:
              audio === "refused"
                ? []
                : [storedItem({ envelope_id: "d", session_id: "stopped" })],
          },
        ],
      });
      vi.mocked(loadHostRecordSessions).mockResolvedValue([
        older("can_refuse"),
        { ...ended, session_id: "newer", number: 2, planned_number: 2 },
      ]);
      refuse.mockImplementation(async () => {
        vi.mocked(loadHostRecordSessions).mockResolvedValue([
          older("refused"),
          { ...ended, session_id: "newer", number: 2, planned_number: 2 },
        ]);
      });
      setRoom();
      mount();
      await userEvent.click(
        await screen.findByRole("button", {
          name: "Stop adding recordings from Noor",
        }),
      );
      await userEvent.click(
        screen.getByRole("button", { name: "Stop adding" }),
      );
      const said = await screen.findByText(
        "ShareCut won't accept any more audio from Noor in this recording session.",
      );
      expect(said).toBeVisible();
      await waitFor(() => expect(said).toHaveFocus());
    });

    it("mints and copies a recovery link with instructions, then revokes it", async () => {
      const writeText = vi.fn(async (_text: string) => undefined);
      const origClipboard = navigator.clipboard;
      Object.defineProperty(navigator, "clipboard", {
        value: { writeText },
        configurable: true,
      });
      onTestFinished(() => {
        Object.defineProperty(navigator, "clipboard", {
          value: origClipboard,
          configurable: true,
        });
      });

      const incompleteSession = {
        ...ended,
        participants: [
          {
            ...first(ended.participants),
            recovery_status: "incomplete" as const,
            missing_takes: [0],
            landed_takes: [],
            recovery_link: null,
          },
        ],
      };
      const withActiveLink = {
        ...ended,
        participants: [
          {
            ...first(ended.participants),
            recovery_status: "incomplete" as const,
            missing_takes: [0],
            landed_takes: [],
            recovery_link: {
              id: "sh_1",
              token: "rec-tok",
              url: "https://share.example.test/rec/rec-tok",
              expires_at: "2026-12-11T00:00:00Z",
            },
          },
        ],
      };
      vi.mocked(loadHostRecordSessions)
        .mockResolvedValueOnce([incompleteSession])
        .mockResolvedValueOnce([withActiveLink])
        .mockResolvedValue([incompleteSession]);
      vi.mocked(mintRecordRecoveryLink).mockResolvedValue({
        id: "sh_1",
        token: "rec-tok",
        url: "https://share.example.test/rec/rec-tok",
        expires_at: "2026-12-11T00:00:00Z",
      });

      mount();
      await userEvent.click(
        await screen.findByRole("button", {
          name: "Copy recovery link for Ava",
        }),
      );
      await waitFor(() =>
        expect(mintRecordRecoveryLink).toHaveBeenCalledWith(
          "/tmp/p.json",
          "old",
          "p_g",
        ),
      );
      await waitFor(() => expect(writeText).toHaveBeenCalledTimes(1));
      const copied = String(writeText.mock.calls[0]?.[0] ?? "");
      expect(copied).toContain("https://share.example.test/rec/rec-tok");
      expect(copied).toContain("same browser");
      expect(copied).toContain("same device");
      expect(copied).toContain("keep the page open");
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Recovery link copied for Ava.",
      );

      // Revoke link appears after refresh and calls revokeRecordRecoveryLink.
      const revokeBtn = await screen.findByRole("button", {
        name: "Revoke link for Ava",
      });
      await userEvent.click(revokeBtn);
      await waitFor(() =>
        expect(revokeRecordRecoveryLink).toHaveBeenCalledWith(
          "/tmp/p.json",
          "old",
          "p_g",
        ),
      );
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Recovery link revoked for Ava.",
      );
    });

    it("resolves a needs_attention conflict with Add alongside and confirmed Replace", async () => {
      const conflictSession = {
        ...ended,
        target_kind: "end" as const,
        participants: [
          {
            ...first(ended.participants),
            recovery_status: "needs_attention" as const,
            missing_takes: [0],
            landed_takes: [],
            land_failed_takes: [0],
            conflict_reason: "partial_already_placed" as const,
          },
        ],
      };
      vi.mocked(loadHostRecordSessions)
        .mockResolvedValueOnce([conflictSession])
        .mockResolvedValueOnce([conflictSession])
        .mockResolvedValue([ended]);

      const { baseElement } = mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Review Ava's recording" }),
      );
      expect(screen.getByText(/original timeline position/i)).toBeVisible();

      await userEvent.click(
        screen.getByRole("button", { name: "Add alongside" }),
      );
      await waitFor(() =>
        expect(landHostRecordSession).toHaveBeenCalledWith(
          "/tmp/p.json",
          "old",
          { conflictMode: "add", participantId: "p_g" },
        ),
      );
      expect(refreshDocumentProject).toHaveBeenCalledWith("/tmp/p.json");
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Added Ava's recording alongside the timeline.",
      );

      // Now confirm Replace.
      await userEvent.click(screen.getByRole("button", { name: "Replace" }));
      await userEvent.click(
        screen.getByRole("button", { name: "Replace audio" }),
      );
      await waitFor(() =>
        expect(landHostRecordSession).toHaveBeenCalledWith(
          "/tmp/p.json",
          "old",
          { conflictMode: "replace", participantId: "p_g" },
        ),
      );
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Replaced Ava's partial audio on the timeline.",
      );
      await expectNoA11yViolations(baseElement);
    });

    it.each([
      [
        "is still here",
        [{ id: "c1" }],
        "Placed Ava's recording on the timeline.",
      ],
      [
        "is gone",
        [],
        "Could not place Ava's recording: its file is no longer on this computer.",
      ],
    ])(
      "adds an undone recording again when its file %s",
      async (_, clips, said) => {
        vi.mocked(loadHostRecordSessions).mockResolvedValue([
          {
            ...ended,
            target_kind: "end" as const,
            participants: [
              {
                ...first(ended.participants),
                recovery_status: "undone" as const,
                landed_takes: [],
                undone_takes: [0],
              },
            ],
          },
        ]);
        vi.mocked(landHostRecordSession).mockResolvedValue({
          clips: clips as never,
          conflicts: [],
          roomToneAsks: [],
        });
        mount();
        await userEvent.click(
          await screen.findByRole("button", {
            name: "Add Ava's recording to the episode",
          }),
        );
        await waitFor(() =>
          expect(landHostRecordSession).toHaveBeenCalledWith(
            "/tmp/p.json",
            "old",
            { conflictMode: "skip", participantId: "p_g" },
          ),
        );
        await waitFor(() =>
          expect(useDawStore.getState().statusAnnouncement).toBe(said),
        );
      },
    );

    it("announces the room tone ask once when a placed recording lands a held bed", async () => {
      const conflictSession = {
        ...ended,
        target_kind: "end" as const,
        participants: [
          {
            ...first(ended.participants),
            recovery_status: "needs_attention" as const,
            missing_takes: [0],
            landed_takes: [],
            land_failed_takes: [0],
            conflict_reason: "partial_already_placed" as const,
          },
        ],
      };
      vi.mocked(loadHostRecordSessions).mockResolvedValue([conflictSession]);
      vi.mocked(landHostRecordSession).mockResolvedValue({
        clips: [],
        conflicts: [],
        roomToneAsks: [
          { session_id: "old", participant_id: "p_g", track_id: "t1" },
        ],
      });
      const announce = vi.fn();
      const original = useDawStore.getState().announceStatus;
      useDawStore.setState({ announceStatus: announce });
      onTestFinished(() => useDawStore.setState({ announceStatus: original }));

      mount();
      await userEvent.click(
        await screen.findByRole("button", { name: "Review Ava's recording" }),
      );
      await userEvent.click(
        screen.getByRole("button", { name: "Add alongside" }),
      );
      await waitFor(() => expect(landHostRecordSession).toHaveBeenCalled());

      await waitFor(() =>
        expect(
          announce.mock.calls.filter(
            ([text]) => text === ROOM_TONE_ASKED_TOAST,
          ),
        ).toHaveLength(1),
      );
    });
  });

  describe("open room header", () => {
    const open = {
      session_id: "room1",
      number: null,
      planned_number: 3,
      name: null,
      state: "open" as const,
      target_kind: null,
      takes: [],
      participants: [],
      landed: false,
      ended_at: null,
    };

    it("names the upcoming session by its number", async () => {
      vi.mocked(loadHostRecordSessions).mockResolvedValue([open]);
      setRoom();
      mount();
      expect(await screen.findByText("Session 3")).toBeVisible();
    });

    it("shows the host's name for the session instead", async () => {
      vi.mocked(loadHostRecordSessions).mockResolvedValue([
        { ...open, name: "Cold open" },
      ]);
      setRoom();
      mount();
      expect(await screen.findByText("Cold open")).toBeVisible();
      expect(screen.queryByText("Session 3")).not.toBeInTheDocument();
    });

    it("shows no name when the fetch fails", async () => {
      vi.mocked(loadHostRecordSessions).mockRejectedValue(new Error("down"));
      setRoom();
      mount();
      await waitFor(() => expect(record()).toBeVisible());
      expect(screen.queryByText(/^Session \d+$/)).not.toBeInTheDocument();
    });
  });

  it("starts a take on R only when the Record button is enabled", async () => {
    setRoom({ participants: [], start_blockers: [{ code: "no_recorder" }] });
    mount();
    await waitFor(() => expect(record()).toBeGated());
    await userEvent.keyboard("r");
    expect(
      exec.mock.calls.filter((call: unknown[]) => call[0] === "room.take"),
    ).toHaveLength(1);
    expect(send).not.toHaveBeenCalledWith("Start", expect.anything());
  });

  it("drops a marker on C during a take, but not while the More sheet is open", async () => {
    setRoom({
      participants: [hostPerson(), avaGuest()],
      state: "recording",
      take_index: 0,
      recording_ms: 5_000,
    });
    mount();
    await screen.findByRole("button", { name: "More" });
    const markerRuns = () =>
      exec.mock.calls.filter((call: unknown[]) => call[0] === "record.marker");
    await userEvent.keyboard("c");
    await waitFor(() => expect(markerRuns()).toHaveLength(1));
    await openMore();
    await userEvent.keyboard("c");
    expect(markerRuns()).toHaveLength(1);
  });

  it("drops a stale room once the server says it has ended", async () => {
    setRoom();
    vi.mocked(loadHostRecordState).mockResolvedValue(null);
    mount();
    expect(
      await screen.findByRole("button", { name: "Create record room" }),
    ).toBeInTheDocument();
    expect(useRecordHostStore.getState().snapshot).toBeNull();
  });

  it("surfaces host record state load errors and checks again", async () => {
    vi.mocked(loadHostRecordState).mockRejectedValue(new Error("state failed"));
    mount();
    expect(await screen.findByText("state failed")).toBeInTheDocument();
    vi.mocked(loadHostRecordState).mockResolvedValue(null);
    await userEvent.click(screen.getByRole("button", { name: "Check again" }));
    expect(
      await screen.findByRole("button", { name: "Create record room" }),
    ).toBeInTheDocument();
    expect(screen.queryByText("state failed")).not.toBeInTheDocument();
  });

  it("renders a host record command failure from the store", () => {
    useRecordHostStore.getState().setTransportError("Room is not ready");
    mount();
    expect(screen.getByText("Room is not ready")).toBeInTheDocument();
  });

  it("shows a command failure as a room alert that can be dismissed", async () => {
    setRoom({ participants: [hostPerson()] });
    useRecordHostStore.getState().setTransportError("Stop failed");
    mount();
    expect(await screen.findByText("Stop failed")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Dismiss" }));
    expect(useRecordHostStore.getState().transportError).toBeNull();
  });

  it("clears a stored command failure when the project changes", () => {
    useRecordHostStore.getState().setTransportError("Stop failed");
    mount();
    act(() =>
      useDawStore.getState().hydrate("/tmp/other.json", minimalProject()),
    );
    expect(useRecordHostStore.getState().transportError).toBeNull();
  });

  it("does not rehydrate on WS connected and skips stale HTTP snapshots", async () => {
    vi.mocked(loadHostRecordState).mockResolvedValue({
      ...lobby,
      server_time_ns: 1,
      state: "recording",
      take_index: 0,
    });
    setRoom({
      server_time_ns: 9,
      state: "paused",
      take_index: 0,
      pause_reason: "host_reconnect",
      host_offline_gap_ms: 15_000,
    });
    mount();
    await screen.findByText(
      "Paused: the host was offline for 15s. Resume when everyone is ready.",
    );
    expect(loadHostRecordState).toHaveBeenCalledTimes(1);
    act(() => useRecordHostStore.getState().setConnected(true));
    expect(loadHostRecordState).toHaveBeenCalledTimes(1);
    expect(useRecordHostStore.getState().snapshot?.state).toBe("paused");
  });

  it("shows host-reconnect pause copy and offers Resume", async () => {
    setRoom({
      state: "paused",
      take_index: 0,
      pause_reason: "host_reconnect",
      host_offline_gap_ms: 15_000,
      participants: [hostPerson()],
    });
    const { baseElement } = mount();
    expect(
      screen.getByText(
        "Paused: the host was offline for 15s. Resume when everyone is ready.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Resume recording" }),
    ).toBeEnabled();
    await expectNoA11yViolations(baseElement);
  });

  it("shows reconnecting copy when the host socket drops mid-take", () => {
    setRoom({ state: "recording", take_index: 0 });
    useRecordHostStore.getState().setConnected(true);
    useRecordHostStore.getState().setConnected(false);
    mount();
    expect(screen.getByText(RECORD_ROOM_RECONNECTING_COPY)).toBeInTheDocument();
  });

  it("does not claim a reconnect before the host socket first opens", () => {
    setRoom({ state: "recording", take_index: 0 });
    mount();
    expect(screen.queryByText(RECORD_ROOM_RECONNECTING_COPY)).toBeNull();
  });
});

describe("Record stage capture and storage", () => {
  it("keeps Record disabled with an actionable storage error", async () => {
    vi.mocked(createOpfsSink).mockRejectedValueOnce(new Error("quota"));
    setRoom({ participants: [avaGuest()] });
    mount();
    expect(
      await screen.findByText("This device couldn't save the recording."),
    ).toBeVisible();
    expect(record()).toBeGated();
    await userEvent.click(
      screen.getByRole("button", { name: "Retry recording" }),
    );
    await waitFor(() => expect(record()).toBeEnabled());
  });

  it("keeps Record disabled while the storage preflight is pending", async () => {
    let finish: (sink: MemorySink) => void = () => undefined;
    vi.mocked(createOpfsSink).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    setRoom({ participants: [avaGuest()] });
    mount();
    expect(record()).toBeGated();
    expect(record()).toHaveAccessibleDescription(
      "Preparing device storage for your full-quality recording…",
    );
    finish(new MemorySink());
    await waitFor(() => expect(record()).toBeEnabled());
  });

  it("shows the specific OPFS copy when the storage API is missing", async () => {
    vi.mocked(createOpfsSink).mockRejectedValueOnce(new OpfsUnavailableError());
    setRoom({ participants: [avaGuest()] });
    mount();
    expect(
      await screen.findByText("This device couldn't save the recording."),
    ).toBeVisible();
    expect(document.querySelector(".sys-dock-reason")).toHaveTextContent(
      /update iOS/,
    );
    expect(record()).toHaveAccessibleDescription(/update iOS/);
    expect(
      screen.queryByRole("button", { name: "Retry recording" }),
    ).toBeNull();
  });

  it("warns about low storage without disabling Record", async () => {
    Object.defineProperty(navigator, "storage", {
      configurable: true,
      value: { estimate: vi.fn(async () => ({ usage: 0, quota: 1 })) },
    });
    setRoom({ participants: [avaGuest()] });
    const { baseElement } = mount();
    await waitFor(() =>
      expect(screen.getByText(storageLowCopy(0))).toBeVisible(),
    );
    expect(record()).toBeEnabled();
    await expectNoA11yViolations(baseElement);
  });

  it("re-checks storage headroom when a take stops", async () => {
    const estimate = vi.fn(async () => ({ usage: 0, quota: 1 }));
    Object.defineProperty(navigator, "storage", {
      configurable: true,
      value: { estimate },
    });
    setRoom({ state: "recording", take_index: 0 });
    mount();
    await waitFor(() => expect(estimate).toHaveBeenCalledTimes(1));
    expect(screen.queryByText(storageLowCopy(0))).toBeNull();
    act(() => setRoom({ state: "stopped", take_index: 0 }));
    await waitFor(() => expect(estimate).toHaveBeenCalledTimes(2));
    await waitFor(() =>
      expect(screen.getByText(storageLowCopy(0))).toBeVisible(),
    );
  });

  it("disables Record while room tone is capturing", async () => {
    roomTone.status = "capturing";
    setRoom({ participants: [avaGuest()] });
    mount();
    expect(record()).toBeGated();
    await waitFor(() =>
      expect(record()).toHaveAccessibleDescription(
        "Recording room tone. Start is available when it finishes.",
      ),
    );
  });

  it("offers room tone in Devices and holds it during a take", async () => {
    setRoom({ participants: [avaGuest()] });
    const { unmount } = mount({ stream: {} as MediaStream });
    await openDevices();
    await userEvent.click(
      screen.getByRole("button", { name: ROOM_TONE_PROMPT_COPY }),
    );
    expect(roomTone.record).toHaveBeenCalledOnce();
    unmount();
    setRoom({ state: "recording", take_index: 0 });
    mount({ stream: {} as MediaStream });
    await openDevices();
    const tone = screen.getByRole("button", { name: ROOM_TONE_PROMPT_COPY });
    expect(tone).toHaveAttribute("aria-disabled", "true");
    expect(tone).toHaveAccessibleDescription("Record room tone between takes.");
    expect(screen.getByText("Record room tone between takes.")).toBeVisible();
    await userEvent.click(tone);
    expect(roomTone.record).toHaveBeenCalledOnce();
  });

  it("shows the host's Speaker menu only when the browser supports one", async () => {
    setRoom({ participants: [avaGuest()] });
    const { unmount } = mount({ stream: {} as MediaStream });
    const none = await openDevices();
    expect(
      within(none).queryByRole("combobox", { name: "Speaker" }),
    ).toBeNull();
    unmount();
    const onChange = vi.fn();
    mount({
      stream: {} as MediaStream,
      output: {
        supported: true,
        devices: [{ id: "hp", label: "Headset" }],
        selectedId: "",
        onChange,
        refresh: vi.fn(),
      },
    });
    const dialog = await openDevices();
    await userEvent.selectOptions(
      within(dialog).getByRole("combobox", { name: "Speaker" }),
      "hp",
    );
    expect(onChange).toHaveBeenCalledWith("hp");
  });

  it("opens Devices from the host's own tile and from More", async () => {
    setRoom({ participants: [hostPerson()] });
    mount({ stream: {} as MediaStream });
    await userEvent.click(screen.getByRole("button", { name: "Devices" }));
    await screen.findByRole("dialog", { name: "Devices" });
    await userEvent.keyboard("{Escape}");
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Devices" })).toBeNull(),
    );
    await openDevices();
  });

  it("picks the host's input, and locks it while a take is live", async () => {
    const devices = [
      { deviceId: "a", label: "USB Mic", kind: "audioinput" },
      { deviceId: "b", label: "Headset", kind: "audioinput" },
    ] as MediaDeviceInfo[];
    const onDeviceChange = vi.fn();
    const capture = {
      stream: {} as MediaStream,
      micStatus: "granted" as const,
      devices,
      deviceId: "a",
      onDeviceChange,
    };
    setRoom({ participants: [hostPerson()] });
    const { unmount } = mount(capture);
    await openDevices();
    await userEvent.click(screen.getByRole("button", { name: /^Input:/ }));
    await userEvent.click(
      screen.getByRole("menuitemradio", { name: "Headset" }),
    );
    expect(onDeviceChange).toHaveBeenCalledWith("b");
    unmount();
    setRoom({
      state: "recording",
      take_index: 0,
      participants: [hostPerson()],
    });
    mount(capture);
    await openDevices();
    expect(screen.getByRole("button", { name: /^Input:/ })).toBeGated();
  });

  it("offers Retry in Devices when the host mic is denied", async () => {
    const onRetryMic = vi.fn();
    setRoom({ participants: [hostPerson()] });
    mount({ micStatus: "denied", onRetryMic });
    await openDevices();
    const dialog = screen.getByRole("dialog", { name: "Devices" });
    await userEvent.click(
      within(dialog).getByRole("button", {
        name: "How to allow the microphone",
      }),
    );
    expect(onRetryMic).toHaveBeenCalledOnce();
    expect(within(dialog).getByText(MIC_DENIED_COPY)).toBeVisible();
  });

  it("keeps the input locked while Stop's keeper flush settles", async () => {
    const devices = [
      { deviceId: "a", label: "USB Mic", kind: "audioinput" },
      { deviceId: "b", label: "Headset", kind: "audioinput" },
    ] as MediaDeviceInfo[];
    const capture = {
      stream: {} as MediaStream,
      micStatus: "granted" as const,
      devices,
      deviceId: "a",
    };
    setRoom({
      state: "stopped",
      take_index: 0,
      participants: [hostPerson()],
    });
    const { unmount } = mount({ ...capture, keeperFinalizing: true });
    await openDevices();
    expect(screen.getByRole("button", { name: /^Input:/ })).toBeGated();
    unmount();
    mount(capture);
    await openDevices();
    expect(screen.getByRole("button", { name: /^Input:/ })).toBeEnabled();
  });

  it("lets the Input change again when the keeper flush failed", async () => {
    const devices = [
      { deviceId: "a", label: "USB Mic", kind: "audioinput" },
      { deviceId: "b", label: "Headset", kind: "audioinput" },
    ] as MediaDeviceInfo[];
    setRoom({
      state: "stopped",
      take_index: 0,
      participants: [hostPerson()],
    });
    mount({
      stream: {} as MediaStream,
      micStatus: "granted",
      devices,
      deviceId: "a",
      keeperFinalizing: true,
      keeperError: "disk full",
    });
    await openDevices();
    expect(screen.getByRole("button", { name: /^Input:/ })).toBeEnabled();
  });

  it("closes Devices when the room goes away, so the next room starts without it", async () => {
    setRoom({ participants: [hostPerson()] });
    mount({ stream: {} as MediaStream });
    await openDevices();
    act(() => useRecordHostStore.getState().setSnapshot(null));
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "Devices" })).toBeNull(),
    );
    act(() => setRoom({ participants: [hostPerson()] }));
    await screen.findByRole("button", { name: "More" });
    expect(screen.queryByRole("dialog", { name: "Devices" })).toBeNull();
  });

  it("shows microphone denial guidance and retries it", async () => {
    const onRetryMic = vi.fn();
    setRoom({ participants: [hostPerson()] });
    const { baseElement } = mount({
      micError: "permission blocked",
      micStatus: "denied",
      onRetryMic,
    });
    expect(screen.getByText(MIC_DENIED_COPY)).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: MIC_RETRY_LABEL }),
    );
    expect(onRetryMic).toHaveBeenCalledOnce();
    await expectNoA11yViolations(baseElement);
  });

  it("offers microphone reconnect while host capture is lost", async () => {
    const retry = vi.fn();
    setRoom({ state: "recording", take_index: 0 });
    mount({ micLost: true, onRetryMic: retry });
    expect(screen.getByText("Your mic stopped.")).toBeVisible();
    await userEvent.click(
      screen.getByRole("button", { name: "Reconnect mic" }),
    );
    expect(retry).toHaveBeenCalledOnce();
  });

  it("releases the mic-loss alert after Stop", () => {
    setRoom({ state: "recording", take_index: 0 });
    const { rerender } = render(<Harness capture={{ micLost: true }} />);
    expect(screen.getByText("Your mic stopped.")).toBeVisible();
    act(() => setRoom({ state: "stopped", take_index: 0 }));
    rerender(<Harness capture={{ micLost: true }} />);
    expect(screen.queryByText("Your mic stopped.")).toBeNull();
  });

  it("does not show no-audio while the microphone is lost", () => {
    setRoom({ state: "recording", take_index: 0 });
    useRecordHostStore.getState().setCaptureHealth("silent");
    mount({ micLost: true, stream: {} as MediaStream, recordingLocally: true });
    expect(screen.queryByText("No sound is reaching the recorder.")).toBeNull();
    expect(screen.getByText("Your mic stopped.")).toBeVisible();
  });

  it("flags silent capture and offers Check mic", async () => {
    const check = vi.fn();
    setRoom({ state: "recording", take_index: 0 });
    useRecordHostStore.getState().setCaptureHealth("silent");
    const { baseElement } = mount({
      micStatus: "granted",
      stream: {} as MediaStream,
      recordingLocally: true,
      onCheckMic: check,
    });
    expect(
      screen.getByText("No sound is reaching the recorder."),
    ).toBeVisible();
    expect(
      screen.queryByText("Recording in full quality on this device."),
    ).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Check mic" }));
    expect(check).toHaveBeenCalledOnce();
    await expectNoA11yViolations(baseElement);
  });

  it("does not claim local capture while a keeper failure is visible", async () => {
    setRoom({ state: "recording", take_index: 0 });
    const retry = vi.fn();
    const { baseElement } = mount({
      recordingLocally: true,
      hearing: true,
      keeperError: "OPFS unavailable",
      onRetryKeeper: retry,
    });
    expect(
      screen.queryByText("Recording in full quality on this device."),
    ).toBeNull();
    expect(screen.getByText("Hearing the room.")).toHaveClass("sr-only");
    expect(
      screen.getByText("This device couldn't save the recording."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/OPFS unavailable/)).toBeNull();
    await userEvent.click(
      screen.getByRole("button", { name: "Retry recording" }),
    );
    expect(retry).toHaveBeenCalledOnce();
    await expectNoA11yViolations(baseElement);
  });

  it("says in More that a stopped host take captured no keeper at all, with no saving alert", async () => {
    setRoom({
      state: "stopped",
      take_index: 0,
      participants: [hostPerson()],
      takes: [
        {
          take_index: 0,
          session_start_wall_ms: 0,
          session_start_iso: "2026-01-01T00:00:00Z",
          stopped_wall_ms: 5,
          consented_participant_ids: ["p_host"],
          pauses: [],
          segment_reports: {},
        },
      ],
    });
    mount({ micStatus: "denied" });
    const dialog = await openMore();
    expect(
      await within(dialog).findByText(
        "Nothing was recorded on this device for take 1.",
      ),
    ).toBeVisible();
    expect(screen.queryByText("Saving stopped.")).toBeNull();
    expect(
      screen.queryByText(/full-quality recording was captured/),
    ).toBeNull();
  });

  it("surfaces a stage alert when a stopped host take reports 0 segments", async () => {
    setRoom({
      state: "stopped",
      take_index: 0,
      participants: [
        hostPerson(),
        recordParticipant({
          participant_id: "p_g",
          role: "guest",
          display_name: "Jon",
        }),
      ],
      takes: [
        {
          take_index: 0,
          session_start_wall_ms: 0,
          session_start_iso: "2026-01-01T00:00:00Z",
          stopped_wall_ms: 8_300,
          consented_participant_ids: ["p_host", "p_g"],
          pauses: [],
          segment_reports: { p_host: 0, p_g: 1 },
        },
      ],
    });
    const guestRow = {
      take_index: 0,
      participant_id: "p_g",
      segment_index: 0,
      acked_parts: [0],
      expected_parts: 1,
      file_ack: true,
      landed: true,
      byte_length: 44 + 96 * 8_300,
      join_offset_ms: 0,
    };
    uploadStatus.mockResolvedValue({ segments: [guestRow] });
    try {
      const { baseElement } = mount({
        micStatus: "granted",
      });
      expect(await screen.findByText("Host: nothing recorded")).toBeVisible();
      expect(screen.getByText("Saved 1 of 2")).toBeVisible();
      expect(screen.queryByText(/Saving · 1 of 2/)).toBeNull();
      await expectNoA11yViolations(baseElement);
    } finally {
      uploadStatus.mockResolvedValue({ segments: [] });
    }
  });

  it("does not expect a local keeper when the host did not join the capture stream", async () => {
    setRoom({ state: "stopped", take_index: 0 });
    mount();
    await new Promise((resolve) => window.setTimeout(resolve, 0));
    expect(
      screen.queryByText(/No full-quality recording was captured/i),
    ).toBeNull();
  });

  it("explains a removed participant's closed invite in More", async () => {
    setRoom({
      participants: [
        recordParticipant({
          participant_id: "p_g",
          role: "guest",
          removed: true,
        }),
      ],
    });
    mount();
    const dialog = await openMore();
    expect(
      within(dialog).getByText(
        /A removed participant’s invite is closed to new participants/,
      ),
    ).toBeVisible();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Invite and links…" }),
    );
    expect(exec).toHaveBeenCalledWith(
      "share.manage",
      { at: "record" },
      { skipWhen: true },
    );
  });
});

describe("Record stage Room tone", () => {
  const tone = (dialog: HTMLElement) =>
    within(dialog).getByRole("button", { name: "Room tone" });
  const NO_ONE = "Room tone starts once someone has joined the room.";
  const ROUND = {
    round: 1,
    requested_wall_ms: 1000,
    duration_ms: 60_000,
    participant_ids: ["p_g"],
  };

  it("sits right after Devices, before Invite and links", async () => {
    setRoom({ participants: [avaGuest()] });
    mount();
    const dialog = await openMore();
    const names = within(dialog)
      .getAllByRole("button")
      .map((button) => button.textContent);
    expect(names.indexOf("Room tone")).toBe(names.indexOf("Devices…") + 1);
    expect(names.indexOf("Invite and links…")).toBe(
      names.indexOf("Room tone") + 1,
    );
    expect(tone(dialog)).toBeEnabled();
    expect(tone(dialog)).toHaveAccessibleDescription(
      "Records 1 minute of room tone on ready devices. To replace your saved room tone, use Devices.",
    );
  });

  it("runs the command and closes the sheet", async () => {
    setRoom({ participants: [avaGuest()] });
    mount();
    const dialog = await openMore();
    await userEvent.click(tone(dialog));
    expect(exec).toHaveBeenCalledWith(
      "record.roomTone",
      {},
      { skipWhen: true },
    );
    await waitFor(() =>
      expect(screen.queryByRole("dialog", { name: "More" })).toBeNull(),
    );
  });

  it.each([
    ["during a take", { state: "recording", take_index: 0 }, TAKE_REASON],
    ["while paused", { state: "paused", take_index: 0 }, TAKE_REASON],
    [
      "before anyone joined",
      { participants: [], start_blockers: [{ code: "no_recorder" }] },
      NO_ONE,
    ],
    [
      "while a round runs",
      {
        participants: [avaGuest()],
        room_tone: ROUND,
        countdown_left_ms: 30_000,
      },
      "Room tone is already recording.",
    ],
    [
      "while a round runs after Stop",
      {
        state: "stopped",
        take_index: 0,
        participants: [avaGuest()],
        room_tone: ROUND,
        countdown_left_ms: 30_000,
      },
      "Room tone is already recording.",
    ],
  ] as const)(
    "is unavailable %s, with the reason",
    async (_name, patch, reason) => {
      setRoom(patch as Partial<ReturnType<typeof recordSnapshot>>);
      mount();
      const dialog = await openMore();
      expect(tone(dialog)).toBeGated();
      expect(tone(dialog)).toHaveAccessibleDescription(reason);
      await userEvent.click(tone(dialog));
      expect(exec).not.toHaveBeenCalledWith(
        "record.roomTone",
        expect.anything(),
        expect.anything(),
      );
    },
  );

  it("is unavailable while the host's own room tone records", async () => {
    setRoom({ participants: [avaGuest()] });
    roomTone.status = "capturing";
    mount({ stream: {} as MediaStream });
    const dialog = await openMore();
    expect(tone(dialog)).toHaveAccessibleDescription(
      "Your own room tone is recording.",
    );
  });

  const hostOff = () =>
    recordParticipant({
      participant_id: "p_host",
      role: "host",
      display_name: "Host",
      consented: false,
    });
  const pendingGuest = (id: string) =>
    recordParticipant({
      participant_id: id,
      role: "guest",
      display_name: id,
      consented: null,
    });

  it("stays available when a finished round is open", async () => {
    setRoom({
      participants: [avaGuest()],
      room_tone: ROUND,
      countdown_left_ms: 0,
    });
    mount();
    const dialog = await openMore();
    expect(tone(dialog)).toBeEnabled();
  });

  it("stays available with the host mic off once a guest has accepted", async () => {
    setRoom({ participants: [hostOff(), avaGuest()] });
    mount();
    const dialog = await openMore();
    expect(
      within(dialog).getByRole("button", { name: "Record my mic" }),
    ).toHaveAttribute("aria-pressed", "false");
    expect(tone(dialog)).toBeEnabled();
  });

  it("waits while every guest is still pending", async () => {
    setRoom({
      participants: [hostPerson(), pendingGuest("p_a")],
      start_blockers: [
        { code: "consent_pending", participant_id: "p_a", display_name: "A" },
      ],
    });
    mount();
    const dialog = await openMore();
    expect(tone(dialog)).toBeGated();
    expect(tone(dialog)).toHaveAccessibleDescription(
      "Room tone starts once a guest has accepted recording.",
    );
  });

  it("stays available when one guest accepted and another is pending", async () => {
    setRoom({
      participants: [avaGuest(), pendingGuest("p_b")],
      start_blockers: [
        { code: "consent_pending", participant_id: "p_b", display_name: "B" },
      ],
    });
    mount();
    const dialog = await openMore();
    expect(tone(dialog)).toBeEnabled();
  });

  it("is unavailable while a host command is in flight", async () => {
    setRoom({ participants: [hostPerson(), avaGuest()] });
    postTransport.mockImplementation(() => new Promise<void>(() => undefined));
    mount();
    const dialog = await openMore();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Record my mic" }),
    );
    await waitFor(() =>
      expect(tone(dialog)).toHaveAccessibleDescription(BUSY_REASON),
    );
    expect(tone(dialog)).toBeGated();
  });
});

describe("Record stage Record my mic", () => {
  const row = (dialog: HTMLElement) =>
    within(dialog).getByRole("button", { name: "Record my mic" });
  const hostRow = (consented: boolean) =>
    recordParticipant({
      participant_id: "p_host",
      role: "host",
      display_name: "Host",
      consented,
    });

  it("is on by default and sends the opposite value", async () => {
    setRoom({ state: "lobby", participants: [hostRow(true)] });
    postTransport.mockResolvedValue(undefined);
    mount();
    const dialog = await openMore();
    expect(row(dialog)).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(row(dialog));
    expect(postTransport).toHaveBeenCalledWith("Consent", { accepted: false });
  });

  it("reads off once the host declined, and turns back on", async () => {
    setRoom({ state: "lobby", participants: [hostRow(false)] });
    postTransport.mockResolvedValue(undefined);
    mount();
    const dialog = await openMore();
    expect(row(dialog)).toHaveAttribute("aria-pressed", "false");
    expect(within(dialog).getByText(/Start needs a guest/)).toBeVisible();
    await userEvent.click(row(dialog));
    expect(postTransport).toHaveBeenCalledWith("Consent", { accepted: true });
  });

  it("is locked while a take runs", async () => {
    setRoom({ state: "recording", participants: [hostRow(true)] });
    mount();
    const dialog = await openMore();
    expect(row(dialog)).toHaveAccessibleDescription(
      "Stop the take to change this.",
    );
    await userEvent.click(row(dialog));
    expect(postTransport).not.toHaveBeenCalled();
  });
});

describe("Record stage Guests see comments", () => {
  const row = (dialog: HTMLElement) =>
    within(dialog).getByRole("button", { name: "Guests see comments" });

  it("reflects the snapshot setting", async () => {
    setRoom({ guests_see_notes: true });
    mount();
    expect(row(await openMore())).toHaveAttribute("aria-pressed", "true");
  });

  it("syncs the host's per-note Everyone toggle with guests_see_notes and sends visibility", async () => {
    const hostParticipant = recordParticipant({
      participant_id: "p_host",
      role: "host",
      display_name: "Maya",
    });
    setRoom({
      state: "recording",
      take_index: 0,
      guests_see_notes: false,
      participants: [hostParticipant],
    });
    mount();
    const everyone = () => screen.getByRole("button", { name: "Everyone" });
    expect(everyone()).toHaveAttribute("aria-pressed", "false");

    await userEvent.click(everyone());
    expect(everyone()).toHaveAttribute("aria-pressed", "true");
    await userEvent.type(
      screen.getByLabelText("Add a comment"),
      "Visible to all",
    );
    await userEvent.click(screen.getByRole("button", { name: "Post" }));
    expect(send).toHaveBeenCalledWith(
      "Comment",
      expect.objectContaining({
        body: "Visible to all",
        visibility: "everyone",
      }),
      undefined,
    );

    act(() =>
      setRoom({
        state: "recording",
        take_index: 0,
        guests_see_notes: true,
        participants: [hostParticipant],
      }),
    );
    expect(everyone()).toHaveAttribute("aria-pressed", "true");
    await userEvent.click(everyone());
    expect(everyone()).toHaveAttribute("aria-pressed", "false");
    await userEvent.type(screen.getByLabelText("Add a comment"), "Hosts only");
    await userEvent.click(screen.getByRole("button", { name: "Post" }));
    expect(send).toHaveBeenLastCalledWith(
      "Comment",
      expect.objectContaining({
        body: "Hosts only",
        visibility: "hosts",
      }),
      undefined,
    );
  });

  it("is off when the snapshot carries no setting", async () => {
    setRoom();
    mount();
    const dialog = await openMore();
    expect(row(dialog)).toHaveAttribute("aria-pressed", "false");
    expect(
      within(dialog).getByText(/Off: guests see their own comments/),
    ).toBeVisible();
  });

  it("sends the opposite value and shows the returned snapshot", async () => {
    setRoom({ guests_see_notes: false });
    postTransport.mockImplementation(
      async (type: string, payload: { enabled: boolean }) => {
        setRoom({ guests_see_notes: payload.enabled });
        return type;
      },
    );
    mount();
    const dialog = await openMore();
    await userEvent.click(row(dialog));
    expect(postTransport).toHaveBeenCalledWith("SetGuestsSeeNotes", {
      enabled: true,
    });
    await waitFor(() =>
      expect(row(dialog)).toHaveAttribute("aria-pressed", "true"),
    );
    await userEvent.click(row(dialog));
    expect(postTransport).toHaveBeenLastCalledWith("SetGuestsSeeNotes", {
      enabled: false,
    });
    await waitFor(() =>
      expect(row(dialog)).toHaveAttribute("aria-pressed", "false"),
    );
  });

  it("is disabled while a host command is in flight", async () => {
    setRoom();
    let finish: () => void = () => undefined;
    postTransport.mockImplementation(
      () => new Promise<void>((resolve) => (finish = resolve)),
    );
    mount();
    const dialog = await openMore();
    await userEvent.click(row(dialog));
    await waitFor(() =>
      expect(row(dialog)).toHaveAccessibleDescription(BUSY_REASON),
    );
    await userEvent.click(row(dialog));
    expect(postTransport).toHaveBeenCalledTimes(1);
    finish();
    await waitFor(() =>
      expect(row(dialog)).not.toHaveAccessibleDescription(BUSY_REASON),
    );
  });

  it("shows a failed post only in the sheet, never in the page alert", async () => {
    setRoom({ guests_see_notes: false });
    postTransport.mockRejectedValue(new Error("Room unreachable"));
    mount();
    const dialog = await openMore();
    await userEvent.click(row(dialog));
    expect(await within(dialog).findByText(/Room unreachable/)).toBeVisible();
    expect(row(dialog)).toHaveAttribute("aria-pressed", "false");
    expect(screen.getAllByText(/Room unreachable/)).toHaveLength(1);
    expect(useRecordHostStore.getState().transportError).toBeNull();
    postTransport.mockResolvedValue(undefined);
    await userEvent.click(row(dialog));
    await waitFor(() =>
      expect(within(dialog).queryByText(/Room unreachable/)).toBeNull(),
    );
  });

  it("does not show an unrelated transport error beside the toggle", async () => {
    setRoom();
    useRecordHostStore.getState().setTransportError("Start failed");
    mount();
    const dialog = await openMore();
    expect(within(dialog).queryByText("Start failed")).toBeNull();
  });

  it("keeps the error and wait status containers mounted and empty while idle", async () => {
    setRoom();
    mount();
    const dialog = await openMore();
    const statuses = within(dialog).getAllByRole("status");
    expect(statuses).toHaveLength(2);
    for (const status of statuses) expect(status).toBeEmptyDOMElement();
  });

  it("marks the toggle aria-disabled while busy and ignores its click", async () => {
    setRoom();
    let finish: () => void = () => undefined;
    postTransport.mockImplementation(
      () => new Promise<void>((resolve) => (finish = resolve)),
    );
    mount();
    const dialog = await openMore();
    await userEvent.click(row(dialog));
    await waitFor(() =>
      expect(row(dialog)).toHaveAttribute("aria-disabled", "true"),
    );
    expect(row(dialog)).not.toBeDisabled();
    await userEvent.click(row(dialog));
    expect(postTransport).toHaveBeenCalledTimes(1);
    finish();
    await waitFor(() =>
      expect(row(dialog)).not.toHaveAttribute("aria-disabled"),
    );
  });

  it("ties the help line to the toggle", async () => {
    setRoom();
    mount();
    const dialog = await openMore();
    expect(row(dialog)).toHaveAccessibleDescription(
      /Off: guests see their own comments/,
    );
  });

  it("announces an error toast if SetGuestsSeeNotes rejects after More sheet closes", async () => {
    setRoom({ guests_see_notes: false });
    let rejectCall: (err: Error) => void = () => undefined;
    postTransport.mockImplementation(
      () =>
        new Promise<void>((_, reject) => {
          rejectCall = reject;
        }),
    );
    mount();
    const dialog = await openMore();
    await userEvent.click(row(dialog));
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Close" }),
    );
    await act(async () => {
      rejectCall(new Error("Room unreachable"));
    });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      toastCopy("record.guestsSeeNotesFailed", "Room unreachable"),
    );
    expect(useDawStore.getState().feedbackToast?.tone).toBe("error");
  });

  it("does not leak an in-flight failure into a newly opened project", async () => {
    setRoom({ session_id: "room-old", guests_see_notes: false });
    let rejectCall: (err: Error) => void = () => undefined;
    postTransport.mockImplementation(
      () =>
        new Promise<void>((_, reject) => {
          rejectCall = reject;
        }),
    );
    mount();
    const dialog = await openMore();
    await userEvent.click(row(dialog));

    act(() => {
      useDawStore.setState({
        projectPath: "/tmp/other-episode",
        statusAnnouncement: "",
      });
      setRoom({ session_id: "room-new", guests_see_notes: false });
    });
    await act(async () => {
      rejectCall(new Error("Old room error"));
    });
    expect(within(dialog).queryByText(/Old room error/)).toBeNull();
    expect(useDawStore.getState().statusAnnouncement).toBe("");
  });

  it("clears the inline toggle error when guests_see_notes updates externally", async () => {
    setRoom({ guests_see_notes: false });
    postTransport.mockRejectedValueOnce(new Error("Failed once"));
    mount();
    const dialog = await openMore();
    await userEvent.click(row(dialog));
    expect(await within(dialog).findByText(/Failed once/)).toBeVisible();

    act(() => {
      setRoom({ guests_see_notes: true });
    });
    await waitFor(() =>
      expect(within(dialog).queryByText(/Failed once/)).toBeNull(),
    );
    expect(row(dialog)).toHaveAttribute("aria-pressed", "true");
  });
});

describe("Record stage End room", () => {
  const endRoomAsync = vi.fn();
  const mountWithFlow = () =>
    render(
      <Flow.Provider value={{ endRoomAsync } as unknown as ShareFlow}>
        <Harness />
      </Flow.Provider>,
    );
  const endRoomButton = () => screen.getByRole("button", { name: "End room" });
  const asked = async () => {
    await waitFor(() => expect(useAskStore.getState().pending).not.toBeNull());
    return useAskStore.getState().pending?.question;
  };
  const answer = (yes: boolean) =>
    act(() => {
      const pending = useAskStore.getState().pending;
      if (pending) answerQuestion(pending.id, yes);
    });
  const take = {
    take_index: 0,
    session_start_wall_ms: 0,
    session_start_iso: "",
    pauses: [],
    consented_participant_ids: ["p_host", "p_g"],
  };
  const landedRows = ["p_host", "p_g"].map((participant_id) => ({
    take_index: 0,
    segment_index: 0,
    participant_id,
    acked_parts: [0],
    file_ack: true,
    landed: true,
  }));

  beforeEach(() => {
    endRoomAsync.mockReset();
    endRoomAsync.mockResolvedValue({ status: "ended" });
  });

  it("shows no End room without the share flow above the stage", async () => {
    setRoom();
    mount();
    await screen.findByRole("button", { name: "More" });
    expect(screen.queryByRole("button", { name: "End room" })).toBeNull();
  });

  it("ends an idle empty room on one tap, with no dialog", async () => {
    setRoom({ participants: [hostPerson()] });
    mountWithFlow();
    await userEvent.click(endRoomButton());
    await waitFor(() => expect(endRoomAsync).toHaveBeenCalledWith("room1"));
    expect(useAskStore.getState().pending).toBeNull();
    expect(exec).not.toHaveBeenCalledWith(
      "record.stop",
      expect.anything(),
      expect.anything(),
    );
  });

  it("asks with the guest count, stops the take, waits for the save, then ends", async () => {
    setRoom({
      state: "recording",
      take_index: 0,
      participants: [hostPerson(), avaGuest()],
      takes: [take],
    });
    uploadStatus.mockResolvedValue({ segments: landedRows });
    // A state read carries the server's unsaved counts; a socket frame carries none.
    vi.mocked(loadHostRecordState).mockImplementation(async () =>
      recordSnapshot({
        ...useRecordHostStore.getState().snapshot,
        unlanded_takes: 0,
      }),
    );
    exec.mockImplementation(async (...args: unknown[]) => {
      if (args[0] === "record.stop") {
        act(() =>
          setRoom({
            state: "stopped",
            take_index: 0,
            participants: [hostPerson(), avaGuest()],
            takes: [take],
          }),
        );
      }
      return { status: "ok" as const };
    });
    mountWithFlow();
    await userEvent.click(endRoomButton());
    const question = await asked();
    expect(question?.title).toBe("End room for 1 guest?");
    expect(question?.message).toBe("Recording stops and saves.");
    expect(endRoomAsync).not.toHaveBeenCalled();
    answer(true);
    await waitFor(() => expect(endRoomAsync).toHaveBeenCalledWith("room1"));
    expect(exec).toHaveBeenCalledWith("record.stop", {}, { skipWhen: true });
  });

  it("asks without a guest count when only the host's take is running", async () => {
    setRoom({
      state: "recording",
      take_index: 0,
      participants: [hostPerson()],
      takes: [{ ...take, consented_participant_ids: ["p_host"] }],
    });
    mountWithFlow();
    await userEvent.click(endRoomButton());
    const question = await asked();
    expect(question?.title).toBe("End room?");
    expect(question?.message).toBe("Recording stops and saves.");
    answer(false);
    expect(endRoomAsync).not.toHaveBeenCalled();
    expect(exec).not.toHaveBeenCalledWith(
      "record.stop",
      expect.anything(),
      expect.anything(),
    );
  });

  it("keeps the room, says why, and ends nothing when the stop is refused", async () => {
    setRoom({
      state: "recording",
      take_index: 0,
      participants: [hostPerson()],
      takes: [{ ...take, consented_participant_ids: ["p_host"] }],
    });
    exec.mockResolvedValue({
      status: "disabled" as never,
      reason: "No take to stop.",
    } as never);
    mountWithFlow();
    await userEvent.click(endRoomButton());
    const question = await asked();
    expect(question?.title).toBe("End room?");
    answer(true);
    expect(
      await screen.findByText(
        /Couldn't stop the take. The room is still open./,
      ),
    ).toBeVisible();
    expect(endRoomAsync).not.toHaveBeenCalled();
    expect(endRoomButton()).toBeEnabled();
  });

  it("shows Saving the take... with Cancel while the take saves, and Cancel keeps the room", async () => {
    setRoom({
      state: "stopped",
      take_index: 0,
      participants: [hostPerson(), avaGuest()],
      takes: [take],
    });
    uploadStatus.mockResolvedValue({ segments: [landedRows[0]] });
    vi.mocked(loadHostRecordState).mockImplementation(async () =>
      recordSnapshot({
        ...useRecordHostStore.getState().snapshot,
        unlanded_takes: 1,
      }),
    );
    mountWithFlow();
    await userEvent.click(endRoomButton());
    const question = await asked();
    expect(question?.title).toBe("End room for 1 guest?");
    answer(true);
    expect(await screen.findByText("Saving the take...")).toBeVisible();
    expect(endRoomAsync).not.toHaveBeenCalled();
    await userEvent.click(
      screen.getByRole("button", { name: "Cancel ending the room" }),
    );
    await waitFor(() => expect(endRoomButton()).toBeEnabled());
    expect(endRoomAsync).not.toHaveBeenCalled();
  });

  it("asks a second time by name when a guest left before their recording saved, and ends on yes", async () => {
    setRoom({
      state: "stopped",
      take_index: 0,
      participants: [hostPerson(), { ...avaGuest(), connected: false }],
      takes: [take],
    });
    uploadStatus.mockResolvedValue({ segments: [landedRows[0]] });
    vi.mocked(loadHostRecordState).mockImplementation(async () =>
      recordSnapshot({
        ...useRecordHostStore.getState().snapshot,
        unlanded_takes: 1,
        unlanded_stalled: 1,
      }),
    );
    mountWithFlow();
    await userEvent.click(endRoomButton());
    await waitFor(
      () =>
        expect(useAskStore.getState().pending?.question.title).toBe(
          "End room with Ava's audio still missing?",
        ),
      { timeout: 10000 },
    );
    expect(endRoomAsync).not.toHaveBeenCalled();
    answer(true);
    await waitFor(() => expect(endRoomAsync).toHaveBeenCalledWith("room1"));
  }, 15000);

  it("announces Saving the take..., offers Cancel only while saving, and disables End room while the question is open", async () => {
    const announce = vi.fn();
    const original = useDawStore.getState().announceStatus;
    useDawStore.setState({ announceStatus: announce });
    onTestFinished(() => useDawStore.setState({ announceStatus: original }));
    setRoom({
      state: "recording",
      take_index: 0,
      participants: [hostPerson(), avaGuest()],
      takes: [take],
    });
    uploadStatus.mockResolvedValue({ segments: [landedRows[0]] });
    vi.mocked(loadHostRecordState).mockImplementation(async () =>
      recordSnapshot({
        ...useRecordHostStore.getState().snapshot,
        unlanded_takes: 1,
      }),
    );
    let finishStop!: () => void;
    exec.mockImplementation(async (...args: unknown[]) => {
      if (args[0] === "record.stop") {
        await new Promise<void>((resolve) => {
          finishStop = resolve;
        });
        act(() =>
          setRoom({
            state: "stopped",
            take_index: 0,
            participants: [hostPerson(), avaGuest()],
            takes: [take],
          }),
        );
      }
      return { status: "ok" as const };
    });
    mountWithFlow();
    await userEvent.click(endRoomButton());
    await asked();
    expect(endRoomButton()).toHaveAccessibleDescription(
      "Ending the room is already under way.",
    );
    answer(true);
    await screen.findByText("Saving the take...");
    expect(
      screen.queryByRole("button", { name: "Cancel ending the room" }),
    ).toBeNull();
    act(() => finishStop());
    expect(
      await screen.findByRole("button", { name: "Cancel ending the room" }),
    ).toBeVisible();
    expect(announce).toHaveBeenCalledWith("Saving the take...", {
      toast: false,
    });
    await userEvent.click(
      screen.getByRole("button", { name: "Cancel ending the room" }),
    );
  });

  it("disables End room with a visible reason while a share Undo is open or the links flow is busy", async () => {
    setRoom({ participants: [hostPerson()] });
    const share = {
      projectPath: useDawStore.getState().projectPath,
      projectEpoch: useDawStore.getState().projectEpoch,
      deadline: Date.now() + 10_000,
    };
    act(() =>
      useDawStore.setState({
        feedbackToast: {
          message: "Room ended.",
          reverse: { share },
        } as never,
      }),
    );
    mountWithFlow();
    expect(endRoomButton()).toHaveAccessibleDescription(
      "Undo is still available.",
    );
    await userEvent.click(endRoomButton());
    expect(endRoomAsync).not.toHaveBeenCalled();
    act(() => useDawStore.setState({ feedbackToast: null }));
    await waitFor(() =>
      expect(endRoomButton()).not.toHaveAccessibleDescription(
        "Undo is still available.",
      ),
    );
  });

  it("disables End room while the links flow holds its busy lock", async () => {
    setRoom({ participants: [hostPerson()] });
    render(
      <Flow.Provider
        value={{ endRoomAsync, busy: true } as unknown as ShareFlow}
      >
        <Harness />
      </Flow.Provider>,
    );
    expect(endRoomButton()).toHaveAccessibleDescription(
      "Another change to the links is still running.",
    );
    await userEvent.click(endRoomButton());
    expect(endRoomAsync).not.toHaveBeenCalled();
  });

  it("leaves End room unusable once the room has ended", async () => {
    setRoom({ participants: [hostPerson()] });
    mountWithFlow();
    await userEvent.click(endRoomButton());
    await waitFor(() => expect(endRoomAsync).toHaveBeenCalledWith("room1"));
    await waitFor(() =>
      expect(endRoomButton()).toHaveAccessibleDescription(
        "The room has ended.",
      ),
    );
    await userEvent.click(endRoomButton());
    expect(endRoomAsync).toHaveBeenCalledTimes(1);
  });
});

describe("Record stage take controls", () => {
  it("dispatches host commands when enabled", async () => {
    setRoom({ participants: [avaGuest()] });
    mount();
    await waitFor(() => expect(record()).toBeEnabled());
    await userEvent.click(record());
    expect(exec).toHaveBeenCalledWith("record.start", {}, { skipWhen: true });
  });

  it("keeps transport busy until the record command settles", async () => {
    let resolveCommand!: (value: { status: "ok" }) => void;
    const pendingCommand = new Promise<{ status: "ok" }>((resolve) => {
      resolveCommand = resolve;
    });
    exec.mockReturnValueOnce(pendingCommand);
    setRoom({ participants: [avaGuest()] });
    mount();
    await waitFor(() => expect(record()).toBeEnabled());
    await userEvent.click(record());
    await waitFor(() => expect(record()).toBeGated());
    expect(exec).toHaveBeenCalledTimes(1);
    await act(async () => {
      resolveCommand({ status: "ok" });
      await pendingCommand;
    });
    await waitFor(() => expect(record()).toBeEnabled());
  });

  it("follows the room state between Record, Stop and Resume", () => {
    setRoom({ state: "recording", take_index: 0 });
    mount();
    expect(screen.getByRole("button", { name: "Stop take" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Pause take" })).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Record" })).toBeNull();
    act(() => setRoom({ state: "paused", take_index: 0 }));
    expect(
      screen.getByRole("button", { name: "Resume recording" }),
    ).toBeEnabled();
    expect(screen.queryByRole("button", { name: "Pause take" })).toBeNull();
    expect(screen.getByRole("button", { name: "Stop take" })).toBeEnabled();
  });

  it("pauses and resumes through the record commands", async () => {
    setRoom({ state: "recording", take_index: 0 });
    mount();
    await userEvent.click(screen.getByRole("button", { name: "Pause take" }));
    expect(exec).toHaveBeenCalledWith("record.pause", {}, { skipWhen: true });
    act(() => setRoom({ state: "paused", take_index: 0 }));
    await userEvent.click(
      screen.getByRole("button", { name: "Resume recording" }),
    );
    expect(exec).toHaveBeenCalledWith("record.resume", {}, { skipWhen: true });
  });

  it("routes Stop through the record.stop command after the question", async () => {
    setRoom({ state: "recording", take_index: 0 });
    const { baseElement } = mount();
    const stop = screen.getByRole("button", { name: "Stop take" });
    stop.focus();
    await userEvent.keyboard("{Enter}");
    expect(exec).not.toHaveBeenCalled();
    expect(
      screen.getByRole("group", {
        name: "Stop this take? Recording ends for everyone in the room.",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Keep recording" }),
    ).toHaveFocus();
    await expectNoA11yViolations(baseElement);
    const confirm = screen
      .getAllByRole("button", { name: "Stop take" })
      .find((el) => el !== stop);
    await userEvent.click(confirm!);
    expect(exec).toHaveBeenCalledWith("record.stop", {}, { skipWhen: true });
    expect(postTransport).not.toHaveBeenCalled();
  });

  it("stops a paused take from the dock after the question", async () => {
    setRoom({ state: "paused", take_index: 0 });
    mount();
    await userEvent.click(screen.getByRole("button", { name: "Stop take" }));
    const asked = useAskStore.getState().pending;
    expect(asked?.question.title).toBe("Stop this take?");
    answerQuestion(asked?.id as number, false);
    await waitFor(() => expect(useAskStore.getState().pending).toBeNull());
    expect(exec).not.toHaveBeenCalledWith(
      "record.stop",
      {},
      { skipWhen: true },
    );
    await userEvent.click(screen.getByRole("button", { name: "Stop take" }));
    answerQuestion(useAskStore.getState().pending?.id as number, true);
    await waitFor(() =>
      expect(exec).toHaveBeenCalledWith("record.stop", {}, { skipWhen: true }),
    );
  });

  it("mutes the host from the dock", async () => {
    setRoom({ participants: [hostPerson()] });
    mount();
    await userEvent.click(screen.getByRole("button", { name: "Mute" }));
    expect(send).toHaveBeenCalledWith("SetMuted", { muted: true });
  });

  it("posts a live marker from Comment while recording", async () => {
    send.mockReturnValue(true);
    setRoom({
      state: "recording",
      take_index: 0,
      recording_ms: 1500,
      participants: [hostPerson()],
    });
    mount();
    await userEvent.click(screen.getByRole("button", { name: "Comment" }));
    expect(send).toHaveBeenCalledWith(
      "Comment",
      expect.objectContaining({
        body: "Marker",
        author: "p_host",
        take_index: 0,
      }),
      undefined,
    );
  });

  it("posts a typed comment to the room from the Comments rail", async () => {
    send.mockReturnValue(true);
    setRoom({
      state: "recording",
      take_index: 0,
      recording_ms: 4000,
      participants: [hostPerson()],
    });
    mount();
    await userEvent.type(screen.getByRole("textbox"), "Redo the intro");
    await userEvent.click(screen.getByRole("button", { name: "Post" }));
    expect(send).toHaveBeenCalledWith(
      "Comment",
      expect.objectContaining({ body: "Redo the intro", author: "p_host" }),
      undefined,
    );
  });

  it("keeps the typed comment when storage and transport both refuse it", async () => {
    send.mockReturnValue(false);
    setRoom({
      state: "recording",
      take_index: 0,
      recording_ms: 4000,
      participants: [hostPerson()],
    });
    mount();
    const field = screen.getByRole("textbox");
    await userEvent.type(field, "Keep this draft");
    const setItem = vi
      .spyOn(Storage.prototype, "setItem")
      .mockImplementation(() => {
        throw new Error("quota");
      });
    try {
      await userEvent.click(screen.getByRole("button", { name: "Post" }));
      expect(send).toHaveBeenCalledWith(
        "Comment",
        expect.objectContaining({ body: "Keep this draft" }),
        undefined,
      );
      expect(field).toHaveValue("Keep this draft");
    } finally {
      setItem.mockRestore();
    }
  });

  it("holds the Comments field with a reason outside a running take", async () => {
    send.mockReturnValue(true);
    setRoom({ state: "lobby", participants: [hostPerson()] });
    mount();
    const field = await screen.findByLabelText("Add a comment");
    expect(field).toBeDisabled();
    expect(
      screen.getAllByText("You can comment while a take is running.").length,
    ).toBeGreaterThan(0);
    expect(send).not.toHaveBeenCalledWith(
      "Comment",
      expect.anything(),
      expect.anything(),
    );
  });
});

describe("Record stage takes", () => {
  const stoppedTwo = () =>
    setRoom({
      state: "stopped",
      take_index: 0,
      participants: [hostPerson(), avaGuest()],
      takes: [
        {
          take_index: 0,
          session_start_wall_ms: 1000,
          session_start_iso: "t",
          stopped_wall_ms: 61_000,
          pauses: [],
          consented_participant_ids: ["p_host", "p_g"],
        },
      ],
    });

  it("lists every recorded participant's upload state after Stop", async () => {
    uploadStatus.mockResolvedValue({
      segments: [
        {
          take_index: 0,
          participant_id: "p_g",
          segment_index: 0,
          acked_parts: [0, 1],
          file_ack: true,
        },
        {
          take_index: 0,
          participant_id: "p_host",
          segment_index: 0,
          acked_parts: [0],
          expected_parts: 4,
          file_ack: false,
        },
      ],
    });
    stoppedTwo();
    const { baseElement } = mount();
    await userEvent.click(screen.getByRole("tab", { name: "Takes" }));
    const take = await screen.findByRole("button", {
      name: /^Take/,
      expanded: false,
    });
    await userEvent.click(take);
    expect(await screen.findByText(/Saving 25%/)).toBeInTheDocument();
    expect(screen.getAllByText("Ava").length).toBeGreaterThan(0);
    expect(screen.getAllByText("Host").length).toBeGreaterThan(0);
    await expectNoA11yViolations(baseElement);
  });

  it("leaves a producer out of the takes tray", async () => {
    uploadStatus.mockResolvedValue({
      segments: [
        {
          take_index: 0,
          participant_id: "p_g",
          segment_index: 0,
          acked_parts: [0],
          file_ack: true,
        },
        {
          take_index: 0,
          participant_id: "p_host",
          segment_index: 0,
          acked_parts: [0],
          file_ack: true,
        },
      ],
    });
    setRoom({
      state: "stopped",
      take_index: 0,
      participants: [
        hostPerson(),
        avaGuest(),
        recordParticipant({
          participant_id: "p_pat",
          role: "producer",
          display_name: "Pat",
        }),
      ],
      takes: [
        {
          take_index: 0,
          session_start_wall_ms: 1000,
          session_start_iso: "t",
          stopped_wall_ms: 61_000,
          pauses: [],
          consented_participant_ids: ["p_host", "p_g"],
        },
      ],
    });
    mount();
    await userEvent.click(screen.getByRole("tab", { name: "Takes" }));
    await userEvent.click(
      await screen.findByRole("button", { name: /^Take/, expanded: false }),
    );
    const panel = screen.getByRole("tabpanel");
    expect(within(panel).queryByText("Pat")).toBeNull();
    expect(within(panel).getAllByText("Ava").length).toBeGreaterThan(0);
  });

  it("lists clipping and hears the landed clip on the timeline", async () => {
    const project = minimalProject();
    useDawStore.getState().hydrate("/tmp/p.json", {
      ...project,
      clips: {
        ...project.clips,
        tracks: {
          t1: [
            {
              id: "c9",
              track_id: "t1",
              source_start: 0,
              source_end: 30,
              timeline_start: 100,
              timeline_end: 130,
              fade_in_ms: 0,
              fade_out_ms: 0,
              join_in_mode: "fade",
              source_id: "rec-room1-0-p_host-0",
              source_duration_sec: null,
              recording_key: null,
            },
          ],
        },
      },
    });
    uploadStatus.mockResolvedValue({
      segments: [
        {
          take_index: 0,
          participant_id: "p_host",
          segment_index: 0,
          acked_parts: [0],
          file_ack: true,
          landed: true,
        },
      ],
    });
    act(() => {
      setRoom({
        state: "stopped",
        take_index: 0,
        participants: [hostPerson()],
        takes: [
          {
            take_index: 0,
            session_start_wall_ms: 1000,
            session_start_iso: "t",
            stopped_wall_ms: 61_000,
            pauses: [],
            consented_participant_ids: ["p_host"],
          },
        ],
      });
      useRecordHostStore.getState().setTakeClipping({
        takeIndex: 0,
        known: true,
        regions: [
          { segmentIndex: 0, startMs: 5000, endMs: 6000, segmentStartMs: 5000 },
        ],
      });
    });
    mount();
    await userEvent.click(screen.getByRole("tab", { name: "Takes" }));
    await userEvent.click(
      await screen.findByRole("button", { name: /^Take/, expanded: false }),
    );
    expect(await screen.findByText(/Clipped 1 time/)).toBeInTheDocument();
    await userEvent.click(await screen.findByRole("button", { name: /Hear/ }));
    expect(exec).toHaveBeenCalledWith(
      "transport.seek",
      { sec: 105, reveal: null },
      { skipWhen: true },
    );
    const ids = exec.mock.calls.map((call) => (call as unknown[])[0]);
    expect(ids.indexOf("stage.edit")).toBeGreaterThanOrEqual(0);
    expect(ids.indexOf("stage.edit")).toBeLessThan(
      ids.indexOf("transport.seek"),
    );
  });

  it("shows a guest's clip count from their uploaded segments on their tile", async () => {
    uploadStatus.mockResolvedValue({
      segments: [
        {
          take_index: 0,
          participant_id: "p_g",
          segment_index: 0,
          acked_parts: [0],
          file_ack: true,
          clipping_regions: [
            [1000, 2000],
            [5000, 6000],
          ],
        },
        {
          take_index: 0,
          participant_id: "p_host",
          segment_index: 0,
          acked_parts: [0],
          file_ack: true,
          clipping_regions: [[1, 2]],
        },
      ],
    });
    act(() => {
      setRoom({
        state: "recording",
        take_index: 0,
        participants: [hostPerson(), avaGuest()],
      });
      useRecordHostStore.getState().setPeerLevels({ p_g: 0.6 });
    });
    const { container } = mount();
    await waitFor(() => {
      const badges = container.querySelectorAll(".sys-room-clip");
      expect([...badges].map((b) => b.textContent)).toEqual(["Clipped 2"]);
    });
  });

  describe("post-take clipping summary", () => {
    const takes = [
      {
        take_index: 0,
        session_start_wall_ms: 1000,
        session_start_iso: "t",
        stopped_wall_ms: 61_000,
        pauses: [],
        consented_participant_ids: ["p_host", "p_g"],
      },
      {
        take_index: 1,
        session_start_wall_ms: 100_000,
        session_start_iso: "t",
        stopped_wall_ms: 130_000,
        pauses: [],
        consented_participant_ids: ["p_host", "p_g"],
      },
    ];
    const segment = (over: Record<string, unknown>) => ({
      take_index: 0,
      participant_id: "p_g",
      segment_index: 0,
      acked_parts: [0],
      file_ack: true,
      landed: true,
      ...over,
    });
    const openTakes = async () => {
      await userEvent.click(screen.getByRole("tab", { name: "Takes" }));
    };

    it("names every clipped person on the take row, from the uploaded rows alone", async () => {
      uploadStatus.mockResolvedValue({
        segments: [
          segment({
            participant_id: "p_host",
            clipping_regions: [[4000, 5000]],
          }),
          segment({
            clipping_regions: [
              [65_000, 66_000],
              [130_000, 131_000],
            ],
            join_offset_ms: 500,
          }),
          segment({ take_index: 1 }),
          segment({ take_index: 1, participant_id: "p_host" }),
        ],
      });
      act(() => {
        setRoom({
          state: "stopped",
          take_index: 1,
          participants: [hostPerson(), avaGuest()],
          takes,
        });
      });
      mount();
      await openTakes();
      expect(
        await screen.findByText(
          "1:00 · 2 people · Host clipped 1 time, Ava clipped 2 times",
        ),
      ).toBeInTheDocument();
      expect(screen.getByText("0:30 · 2 people")).toBeInTheDocument();
      await userEvent.click(
        screen.getByRole("button", { name: /^Take 1/, expanded: false }),
      );
      expect(
        screen.getByText("Saved · Clipped 2 times · 1:05, 2:10"),
      ).toBeInTheDocument();
    });

    it("hears the earliest clipped span of anyone, here the guest's landed clip", async () => {
      const project = minimalProject();
      useDawStore.getState().hydrate("/tmp/p.json", {
        ...project,
        clips: {
          ...project.clips,
          tracks: {
            t2: [
              {
                id: "c8",
                track_id: "t2",
                source_start: 0,
                source_end: 30,
                timeline_start: 200,
                timeline_end: 230,
                fade_in_ms: 0,
                fade_out_ms: 0,
                join_in_mode: "fade",
                source_id: "rec-room1-0-p_g-0",
                source_duration_sec: null,
                recording_key: null,
              },
            ],
          },
        },
      });
      uploadStatus.mockResolvedValue({
        segments: [
          segment({
            participant_id: "p_host",
            clipping_regions: [[9000, 9500]],
          }),
          segment({ clipping_regions: [[3000, 3500]] }),
        ],
      });
      act(() => {
        setRoom({
          state: "stopped",
          take_index: 0,
          participants: [hostPerson(), avaGuest()],
          takes: takes.slice(0, 1),
        });
      });
      mount();
      await openTakes();
      await userEvent.click(
        await screen.findByRole("button", { name: /Hear/ }),
      );
      expect(exec).toHaveBeenCalledWith(
        "transport.seek",
        { sec: 203, reveal: null },
        { skipWhen: true },
      );
    });

    it("lists nothing for a take nobody clipped", async () => {
      uploadStatus.mockResolvedValue({
        segments: [
          segment({ participant_id: "p_host" }),
          segment({ clipping_regions: null }),
        ],
      });
      act(() => {
        setRoom({
          state: "stopped",
          take_index: 0,
          participants: [hostPerson(), avaGuest()],
          takes: takes.slice(0, 1),
        });
      });
      mount();
      await openTakes();
      expect(await screen.findByText("1:00 · 2 people")).toBeInTheDocument();
      expect(screen.queryByText(/clipped/)).toBeNull();
    });
  });

  it("retries a failed past take through the project-wide land command", async () => {
    uploadStatus.mockResolvedValue({
      segments: [
        {
          take_index: 0,
          participant_id: "p_g",
          segment_index: 0,
          acked_parts: [0],
          file_ack: true,
          land_failed: true,
        },
      ],
    });
    act(() => {
      setRoom({
        state: "recording",
        take_index: 1,
        participants: [hostPerson(), avaGuest()],
        takes: [
          {
            take_index: 0,
            session_start_wall_ms: 1000,
            session_start_iso: "t",
            stopped_wall_ms: 61_000,
            pauses: [],
            consented_participant_ids: ["p_host", "p_g"],
          },
          {
            take_index: 1,
            session_start_wall_ms: 70_000,
            session_start_iso: "t",
            stopped_wall_ms: null,
            pauses: [],
            consented_participant_ids: ["p_host", "p_g"],
          },
        ],
      });
    });
    mount();
    await userEvent.click(screen.getByRole("tab", { name: "Takes" }));
    await userEvent.click(
      await screen.findByRole("button", { name: /^Take 1/, expanded: false }),
    );
    await userEvent.click(
      await screen.findByRole("button", { name: /^Retry Ava/ }),
    );
    expect(exec).toHaveBeenCalledWith("record.land", {}, { skipWhen: true });
  });
});

describe("Record stage partial keeper recovery", () => {
  const stopped = () => setRoom({ state: "stopped", take_index: 0 });

  it("recovers the host keeper and resumes upload from More", async () => {
    const sink = new MemorySink();
    const wavPath = await seedPendingKeeper(sink, {
      sessionId: "room1",
      takeIndex: 0,
      participantId: "p_host",
    });
    vi.mocked(createOpfsSink).mockResolvedValue(sink);
    stopped();
    const { baseElement } = mount();
    const dialog = await openMore();
    await userEvent.click(
      await within(dialog).findByRole("button", {
        name: "Recover partial take",
      }),
    );
    expect(
      await within(dialog).findByText(/Recovered 1 partial segment/),
    ).toBeInTheDocument();
    expect(
      parseKeeperMeta(await sink.read(keeperMetaPath(wavPath)))?.complete,
    ).toBe(true);
    await waitFor(() =>
      expect(
        screen.queryByRole("button", { name: "Recover partial take" }),
      ).toBeNull(),
    );
    await expectNoA11yViolations(baseElement);
  });

  it("shows a failed recovery beside upload status, not as a storage error", async () => {
    const sink = new MemorySink();
    await seedPendingKeeper(sink, {
      sessionId: "room1",
      takeIndex: 0,
      participantId: "p_host",
    });
    sink.rewriteHeader = async () => {
      throw new Error("locked by another tab");
    };
    vi.mocked(createOpfsSink).mockResolvedValue(sink);
    stopped();
    mount();
    const dialog = await openMore();
    await userEvent.click(
      await within(dialog).findByRole("button", {
        name: "Recover partial take",
      }),
    );
    expect(
      await within(dialog).findByText(/locked by another tab/),
    ).toBeInTheDocument();
    expect(useRecordHostStore.getState().keeperStorageError).toBeNull();
    expect(useRecordHostStore.getState().keeperSink).toBe(sink);
  });
});

describe("Record stage session target", () => {
  beforeEach(() => {
    useDawStore.setState({
      playheadSec: 0,
      selection: null,
      pendingRecordTarget: null,
      recordScript: null,
    });
  });

  const clipRow = {
    id: "c9",
    track_id: "t1",
    source_start: 0,
    source_end: 3130,
    timeline_start: 0,
    timeline_end: 3130,
    fade_in_ms: 0,
    fade_out_ms: 0,
    join_in_mode: "fade" as const,
    source_id: "src",
    source_duration_sec: null,
    recording_key: null,
  };
  const withClip = () => {
    const project = minimalProject({
      timeline_duration_sec: clipRow.timeline_end,
    });
    useDawStore.getState().hydrate("/tmp/p.json", {
      ...project,
      clips: { ...project.clips, tracks: { t1: [clipRow] } },
    });
  };
  const chip = (name: string) =>
    screen.getByRole("button", { name: `Where this session goes: ${name}` });

  it("reads an empty project's end as the start of the episode", async () => {
    const project = minimalProject();
    useDawStore.getState().hydrate("/tmp/p.json", {
      ...project,
      clips: { ...project.clips, tracks: { t1: [] } },
    });
    setRoom({ target: { kind: "end" } });
    mount();
    expect(await waitFor(() => chip("Starts the episode"))).toBeVisible();
  });

  it("shows where the session lands and sends the pick", async () => {
    withClip();
    setRoom({ target: { kind: "end" } });
    mount();
    await userEvent.click(
      await waitFor(() => chip("Lands at the end · after 52:10")),
    );
    expect(
      screen.getAllByRole("menuitemradio").map((item) => item.textContent),
    ).toEqual(["At the end", "At the start", "At the playhead (0:00)"]);
    await userEvent.click(
      screen.getByRole("menuitemradio", { name: "At the start" }),
    );
    expect(exec).toHaveBeenCalledWith(
      "record.setTarget",
      { target: { kind: "start" } },
      { skipWhen: true },
    );
  });

  it("offers the playhead and a replace of the Edit selection", async () => {
    withClip();
    useDawStore.setState({
      playheadSec: 724.8,
      selection: {
        kind: "clip",
        id: "c9",
        trackId: "t1",
      },
    });
    setRoom({ target: { kind: "end" } });
    mount();
    await userEvent.click(
      await waitFor(() => chip("Lands at the end · after 52:10")),
    );
    await userEvent.click(
      screen.getByRole("menuitemradio", { name: "At the playhead (12:04)" }),
    );
    expect(exec).toHaveBeenLastCalledWith(
      "record.setTarget",
      { target: { kind: "insert", at_sec: 724 } },
      { skipWhen: true },
    );
    await userEvent.click(chip("Lands at the end · after 52:10"));
    await userEvent.click(
      screen.getByRole("menuitemradio", { name: "Replace selection" }),
    );
    expect(exec).toHaveBeenLastCalledWith(
      "record.setTarget",
      {
        target: {
          kind: "replace",
          from_sec: 0,
          to_sec: 3130,
          track_ids: ["t1"],
        },
      },
      { skipWhen: true },
    );
  });

  it("associates the local target wait while preserving one target save", async () => {
    withClip();
    setRoom({ target: { kind: "end" } });
    let finish: (value: { status: "ok" }) => void = () => undefined;
    exec.mockImplementationOnce(
      () => new Promise((resolve) => (finish = resolve)),
    );
    const { container } = mount();
    const target = chip("Lands at the end · after 52:10");
    await userEvent.click(target);
    await userEvent.click(
      screen.getByRole("menuitemradio", { name: "At the start" }),
    );
    await waitFor(() => expect(target).toBeGated());
    const local = container.querySelector(".sys-record-target-wait");
    expect(local).toHaveTextContent("Wait for the current action to finish.");
    expect(local).not.toHaveAttribute("role", "status");
    expect(target).toHaveAttribute("aria-describedby", local?.id);
    expect(target).toHaveAccessibleDescription(
      "Wait for the current action to finish.",
    );
    expect(setTargetCalls()).toHaveLength(1);
    await act(async () => finish({ status: "ok" }));
    await waitFor(() => expect(target).toBeEnabled());
    expect(target).not.toHaveAttribute("aria-describedby");
    expect(container.querySelector(".sys-record-target-wait")).toBeNull();
    expect(setTargetCalls()).toHaveLength(1);
  });

  it("locks once a take has landed", async () => {
    withClip();
    setRoom({
      state: "stopped",
      take_index: 0,
      target: { kind: "insert", at_sec: 724 },
      takes: [
        {
          take_index: 0,
          session_start_wall_ms: 1000,
          session_start_iso: "t",
          stopped_wall_ms: 61_000,
          pauses: [],
          consented_participant_ids: ["p_host"],
        },
      ],
    });
    mount();
    expect(await screen.findByText("Inserts at 12:04")).toBeVisible();
    expect(screen.getByText("Set when the first take landed")).toBeVisible();
    expect(
      screen.queryByRole("button", { name: /Where this session goes/ }),
    ).toBeNull();
  });

  it("hides Replace selection when the selection ends past the timeline", async () => {
    const project = minimalProject();
    useDawStore.getState().hydrate("/tmp/p.json", {
      ...project,
      timeline_duration_sec: 3000,
      clips: {
        ...project.clips,
        tracks: { t1: [clipRow] },
      },
    });
    useDawStore.setState({
      playheadSec: 0,
      selection: { kind: "clip", id: "c9", trackId: "t1" },
    });
    setRoom({ target: { kind: "end" } });
    mount();
    await userEvent.click(
      await waitFor(() => chip("Lands at the end · after 52:10")),
    );
    expect(
      screen.queryByRole("menuitemradio", { name: "Replace selection" }),
    ).toBeNull();
    expect(
      screen.getByRole("menuitemradio", { name: "At the playhead (0:00)" }),
    ).toBeVisible();
  });

  const pickup = {
    kind: "replace" as const,
    from_sec: 724,
    to_sec: 1000,
    track_ids: ["t1"],
  };

  it("sends the target Edit parked once, then clears it", async () => {
    withClip();
    useDawStore.getState().setPendingRecordTarget(pickup);
    setRoom({ target: { kind: "end" } });
    mount();
    await waitFor(() =>
      expect(exec).toHaveBeenCalledWith(
        "record.setTarget",
        { target: pickup },
        { skipWhen: true },
      ),
    );
    expect(useDawStore.getState().pendingRecordTarget).toBeNull();
    setRoom({ target: pickup });
    await screen.findByText("Replaces 12:04-16:40");
    expect(
      exec.mock.calls.filter(
        (call: unknown[]) => call[0] === "record.setTarget",
      ),
    ).toHaveLength(1);
  });

  it("shows the selected words under the chip while the target is that Replace", async () => {
    withClip();
    const line = "…the reason we didn't ship it…";
    useDawStore.getState().setPendingRecordTarget({ ...pickup, script: line });
    setRoom({ target: { kind: "end" } });
    mount();
    await waitFor(() =>
      expect(exec).toHaveBeenCalledWith(
        "record.setTarget",
        { target: pickup },
        { skipWhen: true },
      ),
    );
    expect(useDawStore.getState().recordScript).toEqual({
      fromSec: 724,
      toSec: 1000,
      trackIds: ["t1"],
      text: line,
    });
    expect(screen.queryByText(line)).toBeNull();
    act(() => setRoom({ target: pickup }));
    expect(await screen.findByText(line)).toBeVisible();
    // Another target drops the line.
    act(() => setRoom({ target: { kind: "end" } }));
    await waitFor(() => expect(screen.queryByText(line)).toBeNull());
  });

  it("hides the line when the room's Replace is over other tracks", async () => {
    withClip();
    useDawStore.setState({
      recordScript: {
        fromSec: 724,
        toSec: 1000,
        trackIds: ["t2"],
        text: "…a line…",
      },
    });
    setRoom({ target: pickup });
    mount();
    await screen.findByText("Replaces 12:04-16:40");
    expect(screen.queryByText("…a line…")).toBeNull();
  });

  it("drops the line when the host leaves Record", async () => {
    useDawStore.setState({
      stage: "record",
      recordScript: {
        fromSec: 724,
        toSec: 1000,
        trackIds: ["t1"],
        text: "…a line…",
      },
    });
    act(() => useDawStore.getState().openStage("edit"));
    expect(useDawStore.getState().recordScript).toBeNull();
  });

  it("clears the line when the host picks another target", async () => {
    withClip();
    useDawStore.setState({
      recordScript: {
        fromSec: 724,
        toSec: 1000,
        trackIds: ["t1"],
        text: "…a line…",
      },
    });
    setRoom({ target: pickup });
    mount();
    expect(await screen.findByText("…a line…")).toBeVisible();
    const user = userEvent.setup();
    await user.click(
      screen.getByRole("button", { name: /Where this session goes/ }),
    );
    await user.click(screen.getByRole("menuitemradio", { name: /start/i }));
    expect(useDawStore.getState().recordScript).toBeNull();
  });

  it("waits for the room, then sends once it exists", async () => {
    withClip();
    useRecordHostStore.getState().setSnapshot(null);
    useDawStore.getState().setPendingRecordTarget(pickup);
    mount();
    await screen.findByRole("button", { name: "Create record room" });
    // The room view above is the settled condition: the hook had its turn.
    expect(useDawStore.getState().pendingRecordTarget).toEqual(pickup);
    expect(setTargetCalls()).toHaveLength(0);
    act(() => setRoom({ target: { kind: "end" } }));
    await waitFor(() =>
      expect(exec).toHaveBeenCalledWith(
        "record.setTarget",
        { target: pickup },
        { skipWhen: true },
      ),
    );
    expect(useDawStore.getState().pendingRecordTarget).toBeNull();
  });

  it("shows the parked target before the empty-room card and offers a solo room first", async () => {
    withClip();
    useRecordHostStore.getState().setSnapshot(null);
    useDawStore
      .getState()
      .setPendingRecordTarget({ ...pickup, script: "…a line…" });
    const { baseElement } = mount();
    const note = await screen.findByRole("region", { name: "Record target" });
    expect(within(note).getByText("Replaces 12:04 to 16:40")).toBeVisible();
    expect(within(note).getByText("…a line…")).toBeVisible();
    const empty = screen.getByText("No record room yet");
    expect(
      note.compareDocumentPosition(empty) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    const solo = screen.getByRole("button", {
      name: "Record without a guest",
    });
    const create = screen.getByRole("button", { name: "Create record room" });
    expect(solo).toHaveClass("primary");
    expect(create).not.toHaveClass("primary");
    await expectNoA11yViolations(baseElement);
  });

  it("keeps Create record room as the only button when nothing is parked", async () => {
    useRecordHostStore.getState().setSnapshot(null);
    mount();
    await screen.findByRole("button", { name: "Create record room" });
    expect(
      screen.queryByRole("button", { name: "Record without a guest" }),
    ).toBeNull();
    expect(screen.queryByRole("region", { name: "Record target" })).toBeNull();
  });

  it("puts the target chip and its line before the room controls in the lobby", async () => {
    withClip();
    useDawStore.setState({
      recordScript: {
        fromSec: 724,
        toSec: 1000,
        trackIds: ["t1"],
        text: "…a line…",
      },
    });
    setRoom({ target: pickup });
    mount();
    const chipButton = await screen.findByRole("button", {
      name: /Where this session goes/,
    });
    expect(
      chipButton.compareDocumentPosition(record()) &
        Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(await screen.findByText("…a line…")).toBeVisible();
  });

  it("makes a room without copying a link, then sends the target once the lobby arrives", async () => {
    withClip();
    useRecordHostStore.getState().setSnapshot(null);
    useDawStore.getState().setPendingRecordTarget(pickup);
    mount();
    await userEvent.click(
      await screen.findByRole("button", {
        name: "Record without a guest",
      }),
    );
    expect(exec).toHaveBeenCalledWith(
      "record.createRoom",
      { copyLink: false },
      { skipWhen: true },
    );
    expect(setTargetCalls()).toHaveLength(0);
    act(() => setRoom({ target: { kind: "end" } }));
    await waitFor(() => expect(setTargetCalls()).toHaveLength(1));
    expect((setTargetCalls()[0] as unknown[])[1]).toEqual({ target: pickup });
    expect(useDawStore.getState().pendingRecordTarget).toBeNull();
  });

  it("says the words changed when the parked span is gone, and clears it on Back to Edit", async () => {
    withClip();
    useRecordHostStore.getState().setSnapshot(null);
    useDawStore.getState().setPendingRecordTarget({
      ...pickup,
      to_sec: 99_999,
    });
    mount();
    const note = await screen.findByRole("region", { name: "Record target" });
    expect(
      within(note).getByText("Those words changed. Select them again in Edit."),
    ).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Record without a guest" }),
    ).toBeNull();
    await userEvent.click(
      within(note).getByRole("button", { name: "Back to Edit" }),
    );
    expect(exec).toHaveBeenCalledWith("stage.edit", {}, { skipWhen: true });
    expect(useDawStore.getState().pendingRecordTarget).toBeNull();
  });

  const goneTarget = () => ({ ...pickup, script: "…a line…", source_map: [] });
  const okTarget = () => ({
    ...pickup,
    script: "…a line…",
    source_map: sourceMapOf(useDawStore.getState().project!, 724, 1000, ["t1"]),
  });

  it("sends nothing and says so when the parked words moved and a lobby already exists", async () => {
    withClip();
    useDawStore.getState().setPendingRecordTarget(goneTarget());
    setRoom({ target: { kind: "end" } });
    mount();
    await waitFor(() =>
      expect(useDawStore.getState().pendingRecordTarget).toBeNull(),
    );
    expect(setTargetCalls()).toHaveLength(0);
    expect(useDawStore.getState().recordScript).toBeNull();
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Not set: those words changed. Select them again in Edit.",
    );
  });

  it("clears a moved target on Create record room, so the new room never gets it", async () => {
    withClip();
    useDawStore.setState({ statusAnnouncement: "" });
    useRecordHostStore.getState().setSnapshot(null);
    useDawStore.getState().setPendingRecordTarget(goneTarget());
    mount();
    await userEvent.click(
      await screen.findByRole("button", { name: "Create record room" }),
    );
    expect(exec).toHaveBeenCalledWith(
      "record.createRoom",
      {},
      { skipWhen: true },
    );
    expect(useDawStore.getState().pendingRecordTarget).toBeNull();
    act(() => setRoom({ target: { kind: "end" } }));
    await screen.findByRole("button", { name: "Record" });
    expect(setTargetCalls()).toHaveLength(0);
    expect(useDawStore.getState().statusAnnouncement).not.toMatch(/Not set/);
  });

  it("puts focus on Record once the solo room's lobby shows", async () => {
    withClip();
    useRecordHostStore.getState().setSnapshot(null);
    useDawStore.getState().setPendingRecordTarget(okTarget());
    mount();
    exec.mockImplementationOnce(async () => {
      useRecordHostStore.getState().setSnapshot({
        ...lobby,
        target: { kind: "end" },
        participants: [hostPerson()],
      });
      return { status: "ok" as const };
    });
    await userEvent.click(
      await screen.findByRole("button", { name: "Record without a guest" }),
    );
    await waitFor(() => expect(record()).toHaveFocus());
  });

  it("on a phone a room entered by the tab alone keeps the sheet open (#4660)", async () => {
    stubViewportShell("phone");
    withClip();
    useRecordHostStore.getState().setSnapshot(null);
    setRoom({ participants: [hostPerson()] });
    mount();
    await waitFor(() =>
      expect(
        screen.getByRole("dialog", { name: "Comments and takes" }),
      ).toBeVisible(),
    );
  });

  it("on a phone Record over, parked from Edit, opens a room with the sheet closed", async () => {
    stubViewportShell("phone");
    withClip();
    useDawStore.getState().setPendingRecordTarget(okTarget());
    setRoom({ participants: [hostPerson()], target: { kind: "end" } });
    mount();
    await waitFor(() => expect(record()).toBeVisible());
    expect(
      screen.queryByRole("dialog", { name: "Comments and takes" }),
    ).toBeNull();
  });

  it("on a phone the solo room, made from Edit, leaves the lobby uncovered and Record focused", async () => {
    stubViewportShell("phone");
    withClip();
    useRecordHostStore.getState().setSnapshot(null);
    useDawStore.getState().setPendingRecordTarget(okTarget());
    mount();
    exec.mockImplementationOnce(async () => {
      useRecordHostStore.getState().setSnapshot({
        ...lobby,
        target: { kind: "end" },
        participants: [hostPerson()],
      });
      return { status: "ok" as const };
    });
    await userEvent.click(
      await screen.findByRole("button", { name: "Record without a guest" }),
    );
    await waitFor(() => expect(record()).toHaveFocus());
    expect(
      screen.queryByRole("dialog", { name: "Comments and takes" }),
    ).toBeNull();
  });

  it("on a phone Create record room ends with Record focused and no sheet over the lobby", async () => {
    stubViewportShell("phone");
    withClip();
    useRecordHostStore.getState().setSnapshot(null);
    mount();
    exec.mockImplementationOnce(async () => {
      useRecordHostStore.getState().setSnapshot({
        ...lobby,
        target: { kind: "end" },
        participants: [hostPerson()],
      });
      return { status: "ok" as const };
    });
    await userEvent.click(
      await screen.findByRole("button", { name: "Create record room" }),
    );
    await waitFor(() => expect(record()).toHaveFocus());
    expect(
      screen.queryByRole("dialog", { name: "Comments and takes" }),
    ).toBeNull();
  });

  it("holds focus on the stage body while Record is blocked, then moves it to Record", async () => {
    withClip();
    const body = document.createElement("div");
    body.id = "stage-body";
    body.tabIndex = -1;
    document.body.append(body);
    useRecordHostStore.getState().setSnapshot(null);
    useDawStore.getState().setPendingRecordTarget(okTarget());
    mount();
    exec.mockImplementationOnce(async () => {
      useRecordHostStore.getState().setSnapshot({
        ...lobby,
        target: { kind: "end" },
        participants: [],
        start_blockers: [{ code: "no_recorder" }],
      });
      return { status: "ok" as const };
    });
    await userEvent.click(
      await screen.findByRole("button", { name: "Record without a guest" }),
    );
    await waitFor(() => expect(document.activeElement).toBe(body));
    expect(record()).toBeGated();
    act(() =>
      useRecordHostStore.getState().setSnapshot({
        ...lobby,
        target: { kind: "end" },
        participants: [hostPerson()],
        start_blockers: [],
      }),
    );
    await waitFor(() => expect(record()).toHaveFocus());
    body.remove();
  });

  describe("the solo room's focus hand-off gives way", () => {
    const blockedLobby = {
      ...lobby,
      target: { kind: "end" as const },
      participants: [],
      start_blockers: [{ code: "no_recorder" }],
    };
    const readyLobby = {
      ...lobby,
      target: { kind: "end" as const },
      participants: [hostPerson()],
      start_blockers: [],
    };

    const benLobby = {
      ...readyLobby,
      participants: [
        hostPerson(),
        recordParticipant({
          participant_id: "p_ben",
          role: "guest",
          display_name: "Ben",
          consented: null,
        }),
      ],
      start_blockers: [
        {
          code: "consent_pending" as const,
          participant_id: "p_ben",
          display_name: "Ben",
        },
      ],
    };

    async function startSolo(
      snapshot: typeof blockedLobby | typeof readyLobby | typeof benLobby,
    ) {
      withClip();
      const body = document.createElement("div");
      body.id = "stage-body";
      body.tabIndex = -1;
      document.body.append(body);
      onTestFinished(() => body.remove());
      useRecordHostStore.getState().setSnapshot(null);
      useDawStore.getState().setPendingRecordTarget(okTarget());
      mount();
      exec.mockImplementationOnce(async () => {
        useRecordHostStore.getState().setSnapshot(snapshot as never);
        return { status: "ok" as const };
      });
      await userEvent.click(
        await screen.findByRole("button", { name: "Record without a guest" }),
      );
      return body;
    }

    it("leaves the focus in an open Start without prompt", async () => {
      await startSolo(benLobby);
      await waitFor(() => expect(record()).toHaveFocus());
      act(() => useRecordHostStore.getState().setStartPromptOpen(true));
      const wait = await screen.findByRole("button", { name: "Wait" });
      await waitFor(() => expect(wait).toHaveFocus());
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 20));
      });
      expect(wait).toHaveFocus();
      useRecordHostStore.getState().setStartPromptOpen(false);
    });

    it("does not move focus when the room could not be created", async () => {
      withClip();
      useRecordHostStore.getState().setSnapshot(null);
      useDawStore.getState().setPendingRecordTarget(okTarget());
      mount();
      exec.mockImplementationOnce(async () => {
        useRecordHostStore.getState().setSnapshot(readyLobby as never);
        return { status: "disabled" as const, reason: "No" } as never;
      });
      await userEvent.click(
        await screen.findByRole("button", { name: "Record without a guest" }),
      );
      await screen.findByRole("button", { name: "Record" });
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 20));
      });
      expect(record()).not.toHaveFocus();
    });

    it("moves focus only after the command resolves", async () => {
      withClip();
      useRecordHostStore.getState().setSnapshot(null);
      useDawStore.getState().setPendingRecordTarget(okTarget());
      mount();
      let finish: () => void = () => undefined;
      exec.mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            useRecordHostStore.getState().setSnapshot(readyLobby as never);
            finish = () => resolve({ status: "ok" as const });
          }),
      );
      await userEvent.click(
        await screen.findByRole("button", { name: "Record without a guest" }),
      );
      await screen.findByRole("button", { name: "Record" });
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 20));
      });
      expect(record()).not.toHaveFocus();
      await act(async () => finish());
      await waitFor(() => expect(record()).toHaveFocus());
    });

    it("stops waiting once the user clicks elsewhere", async () => {
      const body = await startSolo(blockedLobby);
      await waitFor(() => expect(document.activeElement).toBe(body));
      fireEvent.pointerDown(document.body);
      body.blur();
      act(() => useRecordHostStore.getState().setSnapshot(readyLobby as never));
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 20));
      });
      expect(record()).not.toHaveFocus();
    });

    it("stops waiting once the room has stopped", async () => {
      const body = await startSolo(blockedLobby);
      await waitFor(() => expect(document.activeElement).toBe(body));
      act(() =>
        useRecordHostStore
          .getState()
          .setSnapshot({ ...readyLobby, state: "stopped" } as never),
      );
      body.blur();
      act(() => useRecordHostStore.getState().setSnapshot(readyLobby as never));
      await act(async () => {
        await new Promise((resolve) => setTimeout(resolve, 20));
      });
      expect(record()).not.toHaveFocus();
    });
  });

  it("puts focus on the stage body after Back to Edit", async () => {
    withClip();
    const body = document.createElement("div");
    body.id = "stage-body";
    body.tabIndex = -1;
    document.body.append(body);
    useRecordHostStore.getState().setSnapshot(null);
    useDawStore.getState().setPendingRecordTarget(goneTarget());
    mount();
    await userEvent.click(
      await screen.findByRole("button", { name: "Back to Edit" }),
    );
    await waitFor(() => expect(document.activeElement).toBe(body));
    body.remove();
  });

  it("announces the note as a status and shows it before an ended session's card", async () => {
    withClip();
    useRecordHostStore.getState().setSnapshot(null);
    vi.mocked(loadHostRecordSessions).mockResolvedValue([
      {
        session_id: "old",
        number: 1,
        planned_number: 1,
        name: null,
        state: "ended" as const,
        target_kind: null,
        takes: [{ take_index: 0, recording_ms: 61_000 }],
        participants: [],
        landed: true,
        ended_at: "2026-10-25T12:00:00Z",
      },
    ]);
    useDawStore.getState().setPendingRecordTarget(okTarget());
    mount();
    const note = await screen.findByRole("region", { name: "Record target" });
    const card = await screen.findByRole("region", {
      name: "Session 1 · Sun 25 Oct",
    });
    expect(
      note.compareDocumentPosition(card) & Node.DOCUMENT_POSITION_FOLLOWING,
    ).toBeTruthy();
    expect(within(note).getByRole("status")).toHaveTextContent(
      "Replaces 12:04 to 16:40",
    );
  });

  it("shows an insert target's spoken text and no script", async () => {
    withClip();
    useRecordHostStore.getState().setSnapshot(null);
    useDawStore.getState().setPendingRecordTarget({
      kind: "insert",
      at_sec: 724,
      source_map: sourceMapOf(useDawStore.getState().project!, 724, 724, [
        "t1",
      ]),
    });
    mount();
    const note = await screen.findByRole("region", { name: "Record target" });
    expect(within(note).getByText("Inserts at 12:04")).toBeVisible();
    expect(note.querySelector(".sys-target-script")).toBeNull();
  });

  it("says the audio at an insert's spot changed", async () => {
    withClip();
    useRecordHostStore.getState().setSnapshot(null);
    useDawStore
      .getState()
      .setPendingRecordTarget({ kind: "insert", at_sec: 724, source_map: [] });
    mount();
    const note = await screen.findByRole("region", { name: "Record target" });
    expect(
      within(note).getByText(
        "The audio at that spot changed. Pick the spot again in Edit.",
      ),
    ).toBeVisible();
  });

  it("flows the line from a parked target to the lobby chip", async () => {
    withClip();
    useDawStore.getState().setPendingRecordTarget(okTarget());
    setRoom({ target: { kind: "end" } });
    mount();
    await waitFor(() => expect(setTargetCalls()).toHaveLength(1));
    act(() => setRoom({ target: pickup }));
    expect(await screen.findByText("…a line…")).toBeVisible();
  });

  it("explains that Create record room also copies a guest link only beside the solo button", async () => {
    withClip();
    useRecordHostStore.getState().setSnapshot(null);
    useDawStore.getState().setPendingRecordTarget(okTarget());
    mount();
    expect(
      await screen.findByText(
        "Create record room also copies a guest link you can send.",
      ),
    ).toBeVisible();
    expect(
      screen.queryByText("Creating one copies a guest link you can send."),
    ).toBeNull();
  });

  it("does not send into another project's stale room before this one is looked up", async () => {
    withClip();
    let finish: (value: unknown) => void = () => undefined;
    vi.mocked(loadHostRecordState).mockImplementation(
      () => new Promise((resolve) => (finish = resolve)) as never,
    );
    setRoom({ target: { kind: "end" } });
    useDawStore.getState().setPendingRecordTarget(pickup);
    mount();
    await screen.findByRole("button", { name: "Record" });
    // The room view above is the settled condition: the hook had its turn.
    expect(useDawStore.getState().pendingRecordTarget).toEqual(pickup);
    expect(setTargetCalls()).toHaveLength(0);
    await act(async () => finish({ ...lobby, target: { kind: "end" } }));
    await waitFor(() =>
      expect(exec).toHaveBeenCalledWith(
        "record.setTarget",
        { target: pickup },
        { skipWhen: true },
      ),
    );
  });

  it("sends once under StrictMode", async () => {
    withClip();
    useDawStore.getState().setPendingRecordTarget(pickup);
    setRoom({ target: { kind: "end" } });
    render(
      <StrictMode>
        <Harness capture={{}} />
      </StrictMode>,
    );
    await waitFor(() =>
      expect(useDawStore.getState().pendingRecordTarget).toBeNull(),
    );
    await waitFor(() => expect(setTargetCalls()).toHaveLength(1));
    // The room answers with the target; once the chip shows it, any replayed
    // effect has run against the settled room.
    act(() => setRoom({ target: pickup }));
    await screen.findByText("Replaces 12:04-16:40");
    expect(setTargetCalls()).toHaveLength(1);
  });

  it("shows a refused target instead of dropping it silently", async () => {
    withClip();
    exec.mockResolvedValue({
      status: "disabled",
      reason: "Takes already landed.",
    } as never);
    useDawStore.getState().setPendingRecordTarget(pickup);
    setRoom({ target: { kind: "end" } });
    mount();
    await waitFor(() =>
      expect(useRecordHostStore.getState().transportError).toBe(
        "Takes already landed.",
      ),
    );
  });

  it("drops the parked target once a take has landed", async () => {
    withClip();
    useDawStore.getState().setPendingRecordTarget(pickup);
    setRoom({
      state: "stopped",
      take_index: 0,
      target: { kind: "end" },
      takes: [
        {
          take_index: 0,
          session_start_wall_ms: 1000,
          session_start_iso: "t",
          stopped_wall_ms: 61_000,
          pauses: [],
          consented_participant_ids: ["p_host"],
        },
      ],
    });
    mount();
    await screen.findByText("Set when the first take landed");
    await waitFor(() =>
      expect(useDawStore.getState().pendingRecordTarget).toBeNull(),
    );
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Not set: this room already has a take.",
    );
    expect(exec).not.toHaveBeenCalledWith(
      "record.setTarget",
      expect.anything(),
      expect.anything(),
    );
  });

  it("disables the chip while a command is in flight", async () => {
    withClip();
    setRoom({ target: { kind: "end" } });
    let finish: (value: { status: "ok" }) => void = () => undefined;
    exec.mockImplementationOnce(
      () => new Promise((resolve) => (finish = resolve)),
    );
    mount();
    await userEvent.click(
      await screen.findByRole("button", { name: "Record" }),
    );
    const trigger = () => chip("Lands at the end · after 52:10");
    await waitFor(() => expect(trigger()).toBeGated());
    finish({ status: "ok" });
    await waitFor(() => expect(trigger()).toBeEnabled());
  });
});

describe("Record stage storage line (#6124)", () => {
  const HERE = "Recordings are saved on this computer.";
  const COPIED = "Saved here first, then copied to your bucket.";

  beforeEach(() => {
    setRoom({ participants: [hostPerson()] });
  });

  it.each([
    ["a Local project", localPanel(), HERE],
    ["a project that copies to a bucket", storagePanel(), COPIED],
    [
      "a bucket this computer has no key for",
      storagePanel({ status: { effective_mode: "local" } }),
      HERE,
    ],
  ])("says where recordings go for %s", async (_name, panel, line) => {
    vi.mocked(fetchProjectStorage).mockResolvedValue(panel);
    mount();
    expect(await screen.findByText(line)).toBeVisible();
    expect(screen.queryByText(line === HERE ? COPIED : HERE)).toBeNull();
  });

  it("says nothing when the project's storage cannot be read", async () => {
    vi.mocked(fetchProjectStorage).mockRejectedValue(new Error("offline"));
    mount();
    await waitFor(() => expect(fetchProjectStorage).toHaveBeenCalled());
    expect(screen.queryByText(HERE)).toBeNull();
    expect(screen.queryByText(COPIED)).toBeNull();
  });

  it("leaves the line out while a take runs", async () => {
    mount();
    expect(await screen.findByText(HERE)).toBeVisible();
    act(() => {
      setRoom({
        state: "recording",
        take_index: 0,
        participants: [hostPerson()],
      });
    });
    expect(screen.queryByText(HERE)).toBeNull();
  });

  it("reads again when the Storage sheet closes", async () => {
    mount();
    expect(await screen.findByText(HERE)).toBeVisible();
    vi.mocked(fetchProjectStorage).mockResolvedValue(storagePanel());
    act(() => useDawStore.getState().setStorageSheetOpen(true));
    act(() => useDawStore.getState().setStorageSheetOpen(false));
    expect(await screen.findByText(COPIED)).toBeVisible();
  });
});

function HostedStage(props: ComponentProps<typeof StageHost>) {
  const room = useHostRoom({}, { hydrate: true });
  return (
    <HostRoomProvider value={room}>
      <StageHost {...props} />
    </HostRoomProvider>
  );
}

describe("Record stage before the project is here", () => {
  const unloaded = () =>
    useDawStore.setState({ project: null, stage: "record", guestMode: null });

  it("marks the Record stage busy while loading", async () => {
    unloaded();
    const { container } = render(<HostedStage />);
    await waitFor(() =>
      expect(
        container.querySelector("[data-stage-host='record'][aria-busy='true']"),
      ).not.toBeNull(),
    );
  });

  it("retries from the load failure", async () => {
    unloaded();
    const onRetry = vi.fn();
    render(
      <HostedStage
        loadFailure={{
          source: "shell",
          cause: { audience: "host", kind: "not-answering" },
          name: "Rosa and Maya",
          onRetry,
        }}
      />,
    );
    await userEvent.click(
      await screen.findByRole("button", { name: "Try again" }),
    );
    expect(onRetry).toHaveBeenCalledOnce();
  });
});
