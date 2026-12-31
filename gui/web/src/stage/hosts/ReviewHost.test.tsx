import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import { applyServerSnapshot } from "../../test/applyServerSnapshot";
import { at, first } from "../../test/at";
import { wireSnapshot } from "../../test/wireWords";
import * as reviewHostStories from "./ReviewHost.stories";

type Held = { id: string; label: string; reason: string };

const wire = vi.hoisted(() => ({
  post: vi.fn(),
  preview: vi.fn(),
  refresh: vi.fn(),
  rows: [] as { command_id: string }[],
}));
const editWorkspace = vi.hoisted(() => ({ script: false }));
vi.mock("../../api/documentTransport", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/documentTransport")>()),
  postHostDocumentCommand: wire.post,
  hostFetch: wire.preview,
}));
vi.mock("../../document/applyDocumentUpdate", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("../../document/applyDocumentUpdate")
  >()),
  refreshDocumentProject: wire.refresh,
}));
vi.mock("../../services/offlineQueue/offlineStore", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("../../services/offlineQueue/offlineStore")
  >()),
  enqueueHostCommand: async (_path: string, cmd: { command_id: string }) => {
    const hadPredecessor = wire.rows.length > 0;
    wire.rows.push(cmd);
    return { persisted: true, hadPredecessor };
  },
  loadHostCommandQueue: async () => [...wire.rows],
  loadHostAttention: async () => ({
    pending: wire.rows.length,
    conflicts: [],
    ...(
      await import("../../services/offlineQueue/offlineStoreTypes")
    ).roomToneWaitingIds(wire.rows as QueuedCommand[]),
  }),
  markHostRoomToneWait: async (_path: string, id: string) => {
    wire.rows = wire.rows.map((r) =>
      r.command_id === id ? { ...r, waiting_room_tone: true } : r,
    );
  },
  settleHostCommandOutcome: async (
    _path: string,
    id: string,
    _outcome: unknown,
    remove: boolean,
  ) => {
    if (remove) wire.rows = wire.rows.filter((r) => r.command_id !== id);
  },
  removeHostQueuedCommands: async (_path: string, ids: string[]) => {
    wire.rows = wire.rows.filter((r) => !ids.includes(r.command_id));
  },
}));
vi.mock("../edit/EditWorkspace", () => ({
  EditWorkspace: () =>
    editWorkspace.script ? <ScriptHost /> : <div>edit workspace</div>,
}));

import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { FeedbackToast } from "../../feedback/FeedbackToast";
import { REFINE_GATE_GUI_MESSAGE } from "../../inspector/TranscriptRefineRecovery";
import { useDawKeymapListener } from "../../keymap/listener";
import type { QueuedCommand } from "../../services/offlineQueue/offlineStore";
import { useDawStore } from "../../state/dawStore";
import { linkedRevealRegistry } from "../../state/linkedRevealRegistry";
import { commandLocks } from "../../test/commandLocks";
import {
  minimalProject,
  pendingEditView,
  sampleTrack,
  wavResponse,
} from "../../test/fixtures";
import { stubViewportShell } from "../../test/viewportShell";
import type {
  CombinedUtterance,
  HistoryEntryId,
  PendingEditView,
  PendingUnsureWord,
} from "../../types/project";
import { ApiError } from "../../utils/apiError";
import { PENDING_REVIEW_QUEUED_MESSAGE } from "../../utils/pendingEditLabels";
import { ScriptHost } from "../edit/script/ScriptHost";
import "../../test/allStages";
import { StageHost } from "./StageHost";

let runs = 0;
let PATH = "";

const edit = (
  id: string,
  kind: PendingEditView["kind"],
  at: number,
  over: Partial<PendingEditView> = {},
) =>
  pendingEditView({
    id,
    kind,
    label: `${kind} ${id}`,
    timeline_start: at,
    timeline_end: at + 1,
    timeline_spans: [{ start: at, end: at + 1 }],
    mappable: true,
    ...over,
  });

const W1: PendingUnsureWord = {
  track_id: "host",
  source_id: null,
  word_index: 4,
  text: "uncle",
  confidence: 0.4,
};
const F1 = edit("f1", "filler", 10, { why: "Jon restarts." });
const F2 = edit("f2", "filler", 20);
const F3 = edit("f3", "filler", 30);

type ServerWord = {
  text: string;
  unsure: boolean;
  at: number;
  listed: boolean;
  mappable?: boolean;
};

const fresh = () => ({
  words: [] as ServerWord[],
  corrections: [] as number[],
  correctFails: false,
  markFails: false,
  markChanged: false,
  notes: "",
  waived: [] as string[],
  seq: 100 * runs,
  head: "h0",
  stack: [] as {
    head: string;
    pending: PendingEditView[];
    words: ServerWord[];
    status: "clear" | "pending" | "done" | "waived";
  }[],
  pending: [] as PendingEditView[],
  gate: false,
  gateSticks: false,
  count: null as number | null,
  held: [] as Held[],
  omitSnapshot: false,
  staleWordsOnUndo: false,
  undoKeepsFixedWordsConfirmed: false,
  confirmedNow: new Set<number>(),
  holdStatus: null as Promise<void> | null,
  status: "clear" as "clear" | "pending" | "done" | "waived",
  waiveFails: false,
  undoRefused: false,
  approveFails: false,
  reloadFails: false,
  inert: false,
  lowered: 0,
  lowerHeld: [] as string[],
  down: false,
  measuring: false,
});
const server = fresh();
const order: string[] = [];
const marks: { expected_fingerprint?: string }[] = [];

const stillUnsure = (index: number) =>
  !server.confirmedNow.has(index) && (server.words[index]?.unsure ?? true);

const transcriptOf = (all = server.words) => ({
  utterances: [
    {
      track_id: "host",
      speaker: "Jon",
      start: 0,
      end: 60,
      text: "",
      mappable: true,
      words: all.flatMap((w, i) =>
        w.listed
          ? [
              {
                text: w.text,
                start: w.at,
                end: w.at + 0.5,
                timeline_start: w.mappable === false ? null : w.at,
                timeline_end: w.mappable === false ? null : w.at + 0.5,
                ...(w.mappable === undefined ? {} : { mappable: w.mappable }),
                word_index: i,
                unsure: w.unsure,
              },
            ]
          : [],
      ),
    },
  ],
});

const projectOf = (all = server.words) =>
  minimalProject({
    transcript: transcriptOf(all),
    tracks: [sampleTrack()],
    timeline_duration_sec: 600,
    pending_edits: server.pending.map((e) =>
      e.unsure_words
        ? {
            ...e,
            unsure_words: e.unsure_words.filter((w) =>
              stillUnsure(w.word_index),
            ),
          }
        : e,
    ),
    history: {
      ...minimalProject().history,
      head_id: server.head as HistoryEntryId,
      can_undo: server.stack.length > 0,
    },
  });

const statusBody = () => ({
  status: server.status,
  clear: server.status !== "pending",
  fingerprint: `fp:${server.words.map((w) => w.text).join("|")}`,
  notes: server.notes,
  updated_at: `${server.status}-at`,
  hint: "Run the CLI refine.",
  low_confidence_words: 3,
});

function serverUndo() {
  const prev = server.stack.pop();
  if (prev) {
    server.pending = prev.pending;
    server.words = prev.words;
    server.head = prev.head;
    server.status = prev.status;
  }
}

/** One History step: what Undo returns to, then the new head. */
function step() {
  server.stack.push({
    head: server.head,
    pending: server.pending,
    words: server.words,
    status: server.status,
  });
  server.head = `h${server.stack.length}`;
  return server.head;
}

const snapshot = (seq = ++server.seq) =>
  act(() => {
    applyServerSnapshot({ server_seq: seq, project: projectOf() });
  });

function reply(
  count: number,
  held: Held[] = [],
  all = server.words,
  extra: Record<string, unknown> = {},
) {
  server.seq += 1;
  return {
    ok: true,
    data: {
      history_head_id: server.head,
      review_result: { count, held },
      command: { payload: { result: extra } },
      ...(server.omitSnapshot
        ? {}
        : {
            snapshot: wireSnapshot({
              server_seq: server.seq,
              project: projectOf(all),
            }),
          }),
    },
  };
}

function answer(body: { type: string; payload: Record<string, unknown> }) {
  order.push(body.type);
  const ids = (body.payload.ids as string[] | undefined) ?? [];
  if (server.measuring)
    return {
      ok: false,
      status: 503,
      failure: new ApiError(
        "Measuring room tone…",
        "room_tone_measuring",
        503,
        null,
        null,
        2,
      ),
    };
  if (server.down)
    return { ok: false, status: 503, failure: new ApiError("busy", null, 503) };
  if (body.type === "UndoHistory" && server.undoRefused)
    return {
      ok: false,
      status: 409,
      failure: new ApiError("Did not undo", "history_stale", 409),
    };
  if (body.type === "UndoHistory") {
    const before = server.words;
    serverUndo();
    // The real server drops a confirmed word from unsure_words after Fix; the
    // Undo reply may still be built from that state.
    if (server.undoKeepsFixedWordsConfirmed)
      server.confirmedNow = new Set(server.corrections);
    const out = reply(0, [], server.staleWordsOnUndo ? before : server.words);
    server.confirmedNow = new Set();
    return out;
  }
  if (body.type === "ApproveEdits" && server.approveFails)
    return {
      ok: false,
      status: 422,
      failure: new ApiError("Broke", null, 422),
    };
  if (body.type === "ApproveEdits" && server.gate) {
    const failure = new ApiError("Check", "transcript_refine_required", 409);
    return { ok: false, status: 409, failure };
  }
  if (body.type === "CorrectTranscriptWord" && server.correctFails)
    return {
      ok: false,
      status: 409,
      failure: new ApiError("Moved", null, 409),
    };
  step();
  if (body.type === "CorrectTranscriptWord") {
    const index = body.payload.word_index as number;
    const text = body.payload.text as string;
    server.corrections.push(index);
    if (server.status !== "pending" && text !== at(server.words, index).text)
      server.status = "pending";
    server.words = server.words.map((w, i) =>
      i === index ? { ...w, text, unsure: false } : w,
    );
    return reply(0);
  }
  if (body.type === "ApplySuggestedActions") {
    server.pending = server.pending.map((e) =>
      ids.includes(e.id) && !server.lowerHeld.includes(e.id)
        ? { ...e, applied: true }
        : e,
    );
    return reply(0, [], server.words, {
      lowered_to_leave: server.lowered,
      held: server.lowerHeld,
    });
  }
  if (server.inert) return reply(ids.length);
  const heldIds = new Set(server.held.map((h) => h.id));
  const done = server.count ?? ids.length - heldIds.size;
  const take = server.count === 0 ? [] : ids.filter((id) => !heldIds.has(id));
  server.pending =
    body.type === "RejectEdits"
      ? server.pending.filter((e) => !ids.includes(e.id))
      : server.pending.map((e) =>
          take.includes(e.id) ? { ...e, applied: true } : e,
        );
  server.pending = server.pending.map((e) =>
    server.held.some((h) => h.id === e.id && h.reason === "unsure_word")
      ? { ...e, unsure_words: [W1] }
      : e,
  );
  return reply(done, server.held);
}

const fetchStub = vi.fn(
  async (input: RequestInfo | URL, init?: RequestInit) => {
    const url = String(input instanceof Request ? input.url : input);
    const json = (body: unknown, status = 200) =>
      new Response(JSON.stringify(body), { status });
    if (url.includes("/refine/status")) {
      const body = statusBody();
      const hold = server.holdStatus;
      server.holdStatus = null;
      await hold;
      return json(body);
    }
    if (url.includes("/refine/done")) {
      order.push("done");
      marks.push(JSON.parse(init?.body as string));
      if (marks.at(-1)?.expected_fingerprint !== statusBody().fingerprint)
        server.markChanged = true;
      if (server.markChanged)
        return new Response(JSON.stringify({ detail: "changed" }), {
          status: 409,
          headers: { "X-Sharecut-Error-Code": "transcript_changed" },
        });
      if (server.markFails) return json({ detail: "no" }, 500);
      const head = server.status === "done" ? null : step();
      server.status = "done";
      return json({ ...statusBody(), history_head_id: head });
    }
    if (url.includes("/refine/waive")) {
      order.push("waive");
      server.waived.push(JSON.parse(init?.body as string).reason);
      if (!server.gateSticks) server.gate = false;
      if (server.waiveFails) return json({ detail: "no" }, 500);
      const head = step();
      server.status = "waived";
      return json({ ...statusBody(), history_head_id: head });
    }
    return json({}, init ? 200 : 404);
  },
);

const holdNextPost = () => {
  let release = (_value: unknown) => {};
  wire.post.mockImplementationOnce(
    () => new Promise((resolve) => (release = resolve)),
  );
  return (value: unknown) => release(value);
};

const sent = (type: string) =>
  wire.post.mock.calls
    .map(([, body]) => body)
    .filter((body) => body.type === type);
const stage = () => document.querySelector(".rv-stage") as HTMLElement;
const press = (key: string, init: KeyboardEventInit = {}) =>
  fireEvent.keyDown(stage(), { key, ...init });
const heading = () => screen.getByRole("heading", { level: 2 }).textContent;
const decided = () =>
  screen.queryByRole("region", { name: "Decided" })?.textContent ?? "";
const toast = () => useDawStore.getState().feedbackToast?.message;
const undoButton = () => screen.findByRole("button", { name: "Undo" });
const cutAnyway = () => screen.findByRole("button", { name: "Cut anyway" });
const checks = () => screen.findByRole("region", { name: "Checks" });

function App() {
  useDawKeymapListener();
  return (
    <>
      <StageHost />
      <FeedbackToast />
    </>
  );
}

const mount = (pending: PendingEditView[] = [F1, F2, F3]) => {
  server.pending = pending;
  useDawStore.getState().hydrate(PATH, projectOf());
  useDawStore.setState({ stage: "review", guestMode: null });
  return render(<App />);
};

beforeEach(() => {
  runs += 1;
  PATH = `/tmp/review-host/${runs}/episode.sharecut`;
  vi.clearAllMocks();
  Object.defineProperty(navigator, "locks", {
    configurable: true,
    value: commandLocks(),
  });
  Object.assign(server, fresh());
  order.length = 0;
  marks.length = 0;
  wire.rows = [];
  editWorkspace.script = false;
  wire.post.mockImplementation(async (_path: string, body) => answer(body));
  wire.preview.mockImplementation(async () => wavResponse(1));
  wire.refresh.mockImplementation(async (_path: string, phase?: string) => {
    if (server.reloadFails && phase === "full") throw new Error("down");
    const project = projectOf();
    applyServerSnapshot({ server_seq: ++server.seq, project });
    return project;
  });
  vi.stubGlobal("fetch", fetchStub);
  URL.createObjectURL = vi.fn(() => "blob:preview");
  URL.revokeObjectURL = vi.fn();
  vi.stubGlobal(
    "IntersectionObserver",
    class {
      observe() {}
      unobserve() {}
      disconnect() {}
    },
  );
  stubViewportShell("desktop");
  clearRegisteredCommands();
  registerDawCommands();
});

describe("Review host decisions", () => {
  it("advances in the same act, sends one ApproveEdits without skip_unsure and one toast for two Enters", async () => {
    mount();
    expect(heading()).toBe("filler f1");
    act(() => {
      press("Enter");
      press("Enter");
    });
    expect(heading()).toBe("filler f2");
    await waitFor(() => expect(toast()).toBeTruthy());
    expect(sent("ApproveEdits")).toHaveLength(1);
    expect(sent("ApproveEdits")[0].payload).toEqual({
      ids: ["f1"],
      hold_blocked: true,
    });
  });

  it.each([
    ["x", false, false],
    ["x", false, true],
    ["Enter", true, false],
  ])(
    "Undo from the toast after %s (decision snapshot omitted: %s, Undo snapshot omitted: %s) returns the row selected with focus on the stage",
    async (key, omitDecision, omitUndo) => {
      server.omitSnapshot = omitDecision;
      mount();
      press(key);
      await undoButton();
      expect(sent(key === "x" ? "RejectEdits" : "ApproveEdits")).toHaveLength(
        1,
      );
      expect(heading()).toBe("filler f2");
      server.omitSnapshot = omitUndo;
      await userEvent.click(screen.getByRole("button", { name: "Undo" }));
      await waitFor(() => expect(sent("UndoHistory")).toHaveLength(1));
      expect(sent("UndoHistory")[0].payload.expected_head_id).toBe("h1");
      if (omitUndo) snapshot();
      await waitFor(() => expect(heading()).toBe("filler f1"));
      expect(decided()).toBe("");
      expect(document.activeElement).toBe(stage());
    },
  );

  it("Undo of a row the speaker chip hides ends the chip and lists the row", async () => {
    mount([
      edit("f1", "filler", 10, { track_id: "host" }),
      edit("f2", "filler", 20, { track_id: "guest" }),
      edit("f3", "filler", 30, { track_id: "host" }),
    ]);
    server.omitSnapshot = true;
    press("Enter");
    await undoButton();
    expect(heading()).toBe("filler f2");
    await userEvent.click(
      screen.getByRole("button", { name: "Sort and speaker" }),
    );
    await userEvent.click(
      screen.getByRole("menuitemradio", { name: /^guest, 1$/ }),
    );
    server.omitSnapshot = false;
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() => expect(sent("UndoHistory")).toHaveLength(1));
    await waitFor(() => expect(heading()).toBe("filler f1"));
    expect(screen.queryByRole("button", { name: "Show everyone" })).toBeNull();
    expect(
      within(screen.getByRole("region", { name: "Review queue" })).getAllByText(
        /f1/,
      ).length,
    ).toBeGreaterThan(0);
  });

  it("Mod+Z undoes the last decision, and no Review key moves the transport", async () => {
    mount();
    stage().focus();
    for (const key of ["a", "b", "ArrowDown", "ArrowUp"]) press(key);
    expect(wire.post).not.toHaveBeenCalled();
    expect(useDawStore.getState().stage).toBe("review");
    press("Enter");
    await undoButton();
    press("z", { ctrlKey: true });
    await waitFor(() => expect(sent("UndoHistory")).toHaveLength(1));
    await waitFor(() => expect(heading()).toBe("filler f1"));
    expect(decided()).toBe("");
  });

  it("Cut all sends one command with skip_unsure, and holds an unsure cut in plain words", async () => {
    server.held = [{ id: "f2", label: "filler f2", reason: "unsure_word" }];
    mount();
    await userEvent.click(screen.getByRole("button", { name: "Cut all 3" }));
    await undoButton();
    expect(sent("ApproveEdits")).toHaveLength(1);
    expect(sent("ApproveEdits")[0].payload).toEqual({
      ids: ["f1", "f2", "f3"],
      hold_blocked: true,
      skip_unsure: true,
    });
    const why =
      "It has a word we're not sure of. Check the word first, then cut.";
    expect(toast()).toMatch(new RegExp(`held 1. filler f2 is held: ${why}$`));
    expect(screen.getAllByRole("button", { name: "Undo" })).toHaveLength(1);
    expect(decided()).toMatch(/Decided\s*2/);
    await userEvent.click(screen.getByRole("button", { name: /filler f2/ }));
    expect(screen.getByText(why)).toBeVisible();
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
  });

  it("shows Cutting in place of the group while Cut all runs, then one Undo for the group", async () => {
    const release = holdNextPost();
    mount();
    await userEvent.click(screen.getByRole("button", { name: "Cut all 3" }));
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    expect(await screen.findByText("Cutting 3…")).toBeVisible();
    expect(screen.queryByRole("progressbar")).toBeNull();
    expect(screen.queryByRole("button", { name: /^Cut all/ })).toBeNull();
    expect(wire.post).toHaveBeenCalledOnce();
    await act(async () =>
      release(
        answer({ type: "ApproveEdits", payload: { ids: ["f1", "f2", "f3"] } }),
      ),
    );
    await undoButton();
    expect(screen.queryByText("Cutting 3…")).toBeNull();
    expect(screen.getAllByRole("button", { name: "Undo" })).toHaveLength(1);
  });

  it("clears Cutting when the group request fails", async () => {
    server.approveFails = true;
    mount();
    await userEvent.click(screen.getByRole("button", { name: "Cut all 3" }));
    await waitFor(() => expect(toast()).toMatch(/Broke/));
    expect(screen.queryByText("Cutting 3…")).toBeNull();
    expect(screen.getByRole("button", { name: "Cut all 3" })).toBeEnabled();
  });

  const risky = {
    review_required: true,
    harsh: true,
    listen_one_by_one: false,
    join_risk: null,
  };
  const riskyGroup = () => [
    edit("f1", "filler", 10, risky),
    edit("f2", "filler", 20, { ...risky, listen_one_by_one: true }),
    edit("f3", "filler", 30, {
      ...risky,
      join_risk: { verdict: "review" } as never,
    }),
  ];

  it("offers Cut all for harsh, listen-one-by-one and join-risk fillers alike, and sends skip_unsure", async () => {
    mount(riskyGroup());
    expect(screen.queryByText(/to decide one by one/)).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "Cut all 3" }));
    await undoButton();
    expect(sent("ApproveEdits")[0].payload).toEqual({
      ids: ["f1", "f2", "f3"],
      hold_blocked: true,
      skip_unsure: true,
    });
  });

  it("routes a group with risky members through the Cut anyway confirm while the check is open", async () => {
    server.status = "pending";
    mount(riskyGroup());
    await checks();
    await userEvent.click(screen.getByRole("button", { name: "Cut all 3" }));
    expect(await cutAnyway()).toBeVisible();
    expect(sent("ApproveEdits")).toHaveLength(0);
    await userEvent.click(await cutAnyway());
    await waitFor(() => expect(sent("ApproveEdits")).toHaveLength(1));
    expect(sent("ApproveEdits")[0].payload).toMatchObject({
      ids: ["f1", "f2", "f3"],
    });
  });

  it("sends skip_unsure for a one-item group verb, and again through Cut anyway", async () => {
    server.status = "pending";
    mount([F1]);
    expect(
      screen.getByRole("button", { name: "Cut this one" }),
    ).toHaveTextContent(/^Cut$/);
    await userEvent.click(screen.getByRole("button", { name: "Cut this one" }));
    await userEvent.click(await cutAnyway());
    await waitFor(() => expect(sent("ApproveEdits")).toHaveLength(1));
    expect(sent("ApproveEdits")[0].payload).toEqual({
      ids: ["f1"],
      hold_blocked: true,
      skip_unsure: true,
    });
  });

  it("words and routes Lower, Leave and Shorten by the suggested action, and gates only the cut", async () => {
    server.status = "pending";
    mount([
      edit("sw", "sound", 10, { suggested_action: "lower" }),
      edit("sl", "sound", 20, { suggested_action: "leave" }),
      edit("sg", "other", 30, { suggested_action: "shorten" }),
    ]);
    await checks();
    await userEvent.click(screen.getByRole("button", { name: /sound sw/ }));
    expect(screen.getByRole("button", { name: /^Lower/ })).toBeVisible();
    press("Enter");
    await waitFor(() => expect(sent("ApplySuggestedActions")).toHaveLength(1));
    expect(sent("ApplySuggestedActions")[0].payload).toEqual({ ids: ["sw"] });
    expect(order).toEqual(["ApplySuggestedActions"]);
    expect(screen.getByRole("button", { name: /^Leave/ })).toBeVisible();
    press("Enter");
    await waitFor(() => expect(sent("RejectEdits")).toHaveLength(1));
    expect(sent("RejectEdits")[0].payload).toEqual({ ids: ["sl"] });
    expect(screen.getByRole("button", { name: /^Shorten/ })).toBeVisible();
    press("Enter");
    await userEvent.click(
      await screen.findByRole("button", { name: "Shorten anyway" }),
    );
    await waitFor(() => expect(toast()).toMatch(/^Shorten/));
    expect(sent("ApproveEdits")).toHaveLength(1);
  });

  it("returns a held row blocked and disabled without moving the user's selection, until its range changes", async () => {
    server.held = [{ id: "f1", label: "filler f1", reason: "Too close" }];
    const release = holdNextPost();
    mount();
    press("Enter");
    press("ArrowDown");
    expect(heading()).toBe("filler f3");
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    await act(async () =>
      release(answer({ type: "ApproveEdits", payload: { ids: ["f1"] } })),
    );
    expect(toast()).toMatch(/held/);
    expect(heading()).toBe("filler f3");
    await userEvent.click(screen.getByRole("button", { name: /filler f1/ }));
    expect(screen.getByText("Too close")).toBeVisible();
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
    server.held = [];
    server.pending = [
      { ...F1, timeline_end: 12, timeline_spans: [{ start: 10, end: 12 }] },
      F2,
      F3,
    ];
    snapshot();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Cut" })).toBeEnabled(),
    );
    expect(screen.queryByText("Too close")).toBeNull();
    server.pending = [F1, F2, F3];
    snapshot();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Cut" })).toBeEnabled(),
    );
    expect(screen.queryByText("Too close")).toBeNull();
  });

  it.each([false, true])(
    "holds what the ledger still lists after a shortfall reply (refresh fails: %s)",
    async (fails) => {
      if (fails) wire.refresh.mockRejectedValue(new Error("down"));
      server.count = 0;
      mount();
      press("Enter");
      await waitFor(() => expect(wire.refresh).toHaveBeenCalled());
      await waitFor(() => expect(heading()).toBe("filler f1"));
      expect(screen.getByText("Needs a closer look in Edit")).toBeVisible();
      expect(toast()).toMatch(/held 1/);
    },
  );

  it("says a lower turned into leave was left as it is, and keeps Undo", async () => {
    server.lowered = 1;
    mount([edit("sw", "sound", 10, { suggested_action: "lower" })]);
    press("Enter");
    await waitFor(() =>
      expect(toast()).toBe("Left as it is. Nobody is talking over it."),
    );
    expect(await undoButton()).toBeVisible();
  });

  it("reopens a lowered row the server held", async () => {
    server.lowerHeld = ["sw"];
    mount([
      edit("sw", "sound", 10, { suggested_action: "lower" }),
      edit("s2", "sound", 20),
    ]);
    press("Enter");
    await waitFor(() => expect(toast()).toMatch(/held 1/));
    expect(decided()).not.toMatch(/Decided\s*1/);
    expect(screen.getByText("Needs a closer look in Edit")).toBeVisible();
  });

  it("fetches the check again after a waive that worked and an approve that failed", async () => {
    server.status = "pending";
    server.approveFails = true;
    mount();
    await checks();
    await userEvent.click(screen.getByRole("button", { name: /filler f1/ }));
    press("Enter");
    const button = await cutAnyway();
    const statusCalls = () =>
      fetchStub.mock.calls.filter(
        ([u]) => typeof u === "string" && u.includes("/refine/status"),
      ).length;
    const before = statusCalls();
    await userEvent.click(button);
    await waitFor(() => expect(order).toEqual(["waive", "ApproveEdits"]));
    await waitFor(() => expect(statusCalls()).toBeGreaterThan(before));
    await waitFor(() =>
      expect(useDawStore.getState().feedbackToast?.tone).toBe("error"),
    );
  });

  it("reopens a decided row when the history moves elsewhere while the ledger still lists it", async () => {
    server.inert = true;
    mount();
    press("Enter");
    await waitFor(() => expect(decided()).toMatch(/Decided\s*1/));
    await undoButton();
    server.head = "elsewhere";
    snapshot();
    await waitFor(() => expect(decided()).not.toMatch(/Decided\s*1/));
    expect(heading()).toBe("filler f1");
  });

  it("does not revert a lowered row when the refresh fails and the ledger shows it applied", async () => {
    wire.refresh.mockRejectedValue(new Error("down"));
    mount([
      edit("sw", "sound", 10, { suggested_action: "lower" }),
      edit("s2", "sound", 20),
    ]);
    press("Enter");
    await waitFor(() => expect(toast()).toMatch(/^Lower/));
    expect(toast()).not.toMatch(/held/);
    expect(decided()).toMatch(/Decided\s*1/);
    expect(heading()).toBe("sound s2");
  });

  it("keeps the row decided with no Undo when the reply is queued", async () => {
    server.down = true;
    mount();
    press("Enter");
    await waitFor(() => expect(toast()).toBe(PENDING_REVIEW_QUEUED_MESSAGE));
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
    expect(decided()).toMatch(/Decided\s*1/);
    const { requestHostDrain } = await import(
      "../../services/offlineQueue/drainOfflineQueue"
    );
    server.down = false;
    await act(async () => requestHostDrain(PATH));
    expect(wire.rows).toHaveLength(0);
    expect(toast()).not.toMatch(/Measuring room tone|^Cut/);
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  });

  it("reopens an offline decision when its replay waits for room tone and offers Undo on landing", async () => {
    const { requestHostDrain } = await import(
      "../../services/offlineQueue/drainOfflineQueue"
    );
    server.down = true;
    mount();
    press("Enter");
    await waitFor(() => expect(toast()).toBe(PENDING_REVIEW_QUEUED_MESSAGE));
    expect(decided()).toMatch(/Decided\s*1/);
    server.down = false;
    server.measuring = true;
    await act(async () => requestHostDrain(PATH));
    await waitFor(() => expect(decided()).not.toMatch(/Decided\s*1/));
    expect(
      screen.getByRole("region", { name: "Review queue" }),
    ).toHaveTextContent("Measuring room tone");
    server.measuring = false;
    await waitFor(() => expect(decided()).toMatch(/Decided\s*1/), {
      timeout: 6_000,
    });
    expect(toast()).toMatch(/^Cut/);
    await undoButton();
  });

  it("keeps the row open and marked while room tone is measured, then lands it once", async () => {
    server.measuring = true;
    mount();
    press("Enter");
    await waitFor(() =>
      expect(
        screen.getByRole("region", { name: "Review queue" }),
      ).toHaveTextContent("Measuring room tone"),
    );
    expect(decided()).not.toMatch(/Decided\s*1/);
    expect(heading()).toBe("filler f1");
    expect(toast()).toMatch(/^Measuring room tone/);
    server.measuring = false;
    await waitFor(
      () => expect(order).toEqual(["ApproveEdits", "ApproveEdits"]),
      {
        timeout: 6_000,
      },
    );
    await waitFor(() =>
      expect(screen.queryByText("Measuring room tone")).toBeNull(),
    );
    const ids = wire.post.mock.calls.map((c) => c[1].command_id);
    expect(new Set(ids).size).toBe(1);
    await waitFor(() => expect(decided()).toMatch(/Decided\s*1/));
    expect(toast()).toMatch(/^Cut/);
    await undoButton();
  });

  it("marks an approval queued behind a waiting one, and lands both", async () => {
    server.measuring = true;
    mount();
    press("Enter");
    await waitFor(() => expect(toast()).toMatch(/^Measuring room tone/));
    press("ArrowDown");
    press("Enter");
    await waitFor(() =>
      expect(screen.getAllByText("Measuring room tone")).toHaveLength(2),
    );
    expect(decided()).not.toMatch(/Decided/);
    server.measuring = false;
    await waitFor(() => expect(decided()).toMatch(/Decided\s*2/), {
      timeout: 6_000,
    });
  });

  it("shows no toast for a reply that arrives after a project switch", async () => {
    const release = holdNextPost();
    mount();
    press("Enter");
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    act(() =>
      useDawStore.getState().hydrate(`${PATH}.other`, minimalProject()),
    );
    await act(async () =>
      release(answer({ type: "ApproveEdits", payload: { ids: ["f1"] } })),
    );
    expect(toast()).toBeUndefined();
  });
});

describe("Review host transcript check", () => {
  const confirm = async () => {
    press("Enter");
    await userEvent.click(await cutAnyway());
  };

  it.each([false, true])(
    "restores the row, brings the check back and confirms Cut anyway as waive then approve (gate sticks: %s)",
    async (sticks) => {
      server.gate = true;
      server.gateSticks = sticks;
      mount();
      server.status = "pending";
      press("Enter");
      await waitFor(() => expect(toast()).toMatch(/Cut again to cut anyway/));
      expect(heading()).toBe("filler f1");
      await checks();
      await confirm();
      await waitFor(() => expect(sent("ApproveEdits")).toHaveLength(2));
      expect(order).toEqual(["ApproveEdits", "waive", "ApproveEdits"]);
      if (sticks)
        await waitFor(() => expect(toast()).toBe(REFINE_GATE_GUI_MESSAGE));
    },
  );

  it("says a non-error toast when a cut is held behind the open check, with no request sent", async () => {
    server.status = "pending";
    mount();
    await checks();
    expect(toast()).toBeUndefined();
    await userEvent.click(screen.getByRole("button", { name: /filler f1/ }));
    press("Enter");
    expect(await cutAnyway()).toBeVisible();
    await waitFor(() => expect(toast()).toBeTruthy());
    expect(useDawStore.getState().feedbackToast?.tone).not.toBe("error");
    expect(toast()).not.toMatch(/Cut again/);
    expect(wire.post).not.toHaveBeenCalled();
  });

  it("asks for Cut anyway at once; sends no approve when the waive fails, and asks again on the next cut", async () => {
    server.status = "pending";
    server.waiveFails = true;
    mount();
    await checks();
    await userEvent.click(screen.getByRole("button", { name: /filler f1/ }));
    press("Enter");
    expect(await cutAnyway()).toBeVisible();
    expect(wire.post).not.toHaveBeenCalled();
    await userEvent.click(await cutAnyway());
    await waitFor(() => expect(toast()).toBeTruthy());
    expect(order).toEqual(["waive"]);
    expect(sent("ApproveEdits")).toHaveLength(0);
    await waitFor(() => expect(heading()).toBe("filler f1"));
    press("Enter");
    expect(await cutAnyway()).toBeVisible();
  });

  it("ignores a stale status response that arrives after a newer one", async () => {
    let release = (_value: Response) => {};
    fetchStub.mockImplementationOnce(
      () => new Promise<Response>((resolve) => (release = resolve)),
    );
    server.gate = true;
    mount();
    press("Enter");
    await waitFor(() => expect(toast()).toBe(REFINE_GATE_GUI_MESSAGE));
    const stale = { ...statusBody(), status: "pending", clear: false };
    await act(async () =>
      release(new Response(JSON.stringify(stale), { status: 200 })),
    );
    expect(screen.queryByRole("region", { name: "Checks" })).toBeNull();
  });
});

describe("Review host opening selection", () => {
  const holdStatus = () => {
    let release = () => {};
    server.holdStatus = new Promise((resolve) => {
      release = resolve;
    });
    return release;
  };

  it("opens on the Check when the transcript check resolves after the proposals", async () => {
    server.status = "pending";
    const release = holdStatus();
    mount();
    expect(heading()).toBe("filler f1");
    release();
    await checks();
    await waitFor(() =>
      expect(heading()).toBe("Check the transcript before cutting"),
    );
  });

  it("shows no Check for a never-transcribed episode even while the check is pending", async () => {
    server.status = "pending";
    server.pending = [F1];
    useDawStore.getState().hydrate(PATH, { ...projectOf(), transcript: null });
    useDawStore.setState({ stage: "review", guestMode: null });
    render(<App />);
    await waitFor(() => expect(heading()).toBe("filler f1"));
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(
      screen.queryByText("Check the transcript before cutting"),
    ).toBeNull();
  });

  it("still offers Cut anyway on a never-transcribed episode, which has no Check", async () => {
    server.status = "pending";
    server.pending = [F1];
    useDawStore.getState().hydrate(PATH, { ...projectOf(), transcript: null });
    useDawStore.setState({ stage: "review", guestMode: null });
    render(<App />);
    await waitFor(() => expect(heading()).toBe("filler f1"));
    await waitFor(() => {
      press("Enter");
      expect(screen.getByRole("button", { name: "Cut anyway" })).toBeVisible();
    });
    expect(wire.post).not.toHaveBeenCalled();
    expect(screen.queryByRole("button", { name: /^Check / })).toBeNull();
    await userEvent.click(await cutAnyway());
    await waitFor(() => expect(sent("ApproveEdits")).toHaveLength(1));
    expect(order).toEqual(["waive", "ApproveEdits"]);
  });

  it("keeps the card after a key was pressed on it before the Check arrived", async () => {
    server.status = "pending";
    const release = holdStatus();
    mount();
    press("B");
    release();
    await checks();
    expect(heading()).toBe("filler f1");
    press("Enter");
    expect(await cutAnyway()).toBeVisible();
    expect(order).not.toContain("done");
    expect(order).not.toContain("waive");
  });

  it("keeps the card after focus moved onto a row before the Check arrived", async () => {
    server.status = "pending";
    const release = holdStatus();
    mount();
    act(() => screen.getByRole("button", { name: /filler f2/ }).focus());
    release();
    await checks();
    expect(heading()).toBe("filler f1");
  });

  it("keeps a row that was clicked before the Check arrived", async () => {
    server.status = "pending";
    const release = holdStatus();
    mount();
    await userEvent.click(screen.getByRole("button", { name: /filler f2/ }));
    expect(heading()).toBe("filler f2");
    release();
    await checks();
    expect(heading()).toBe("filler f2");
  });

  it("announces politely without a toast on phone when a late-arriving Check replaces the auto-opened card", async () => {
    stubViewportShell("phone");
    server.status = "pending";
    const release = holdStatus();
    useDawStore.setState({
      statusAnnouncement: "",
      feedbackToast: null,
    });
    mount();
    act(() => useDawStore.getState().setShellBreakpoint("phone"));
    try {
      expect(heading()).toBe("filler f1");
      expect(useDawStore.getState().statusAnnouncement).toBe("");

      release();
      await waitFor(() => {
        expect(heading()).toBe("Check the transcript before cutting");
        expect(useDawStore.getState().statusAnnouncement).toBe(
          "Opened on: Check the transcript before cutting",
        );
      });
      expect(useDawStore.getState().feedbackToast).toBeNull();
    } finally {
      act(() => useDawStore.getState().setShellBreakpoint("desktop"));
    }
  });

  it("stays quiet on phone when Check opens with no prior card or is explicitly selected", async () => {
    stubViewportShell("phone");
    server.status = "pending";
    useDawStore.setState({
      statusAnnouncement: "",
      feedbackToast: null,
    });
    const first = mount([]);
    act(() => useDawStore.getState().setShellBreakpoint("phone"));
    try {
      await waitFor(() =>
        expect(heading()).toBe("Check the transcript before cutting"),
      );
      expect(useDawStore.getState().statusAnnouncement).toBe("");
      first.unmount();

      const release = holdStatus();
      mount();
      expect(heading()).toBe("filler f1");
      press("B");
      release();

      const user = userEvent.setup();
      await user.click(screen.getByRole("button", { name: /^1 of \d+$/ }));
      const checksGroup = await within(
        screen.getByRole("dialog", { name: "Review queue" }),
      ).findByRole("region", { name: "Checks" });
      expect(
        within(screen.getByRole("article")).getByRole("heading", { level: 2 })
          .textContent,
      ).toBe("filler f1");
      expect(useDawStore.getState().statusAnnouncement).toBe("");

      await user.click(
        within(checksGroup).getByRole("button", { name: "Review" }),
      );
      expect(heading()).toBe("Check the transcript before cutting");
      expect(useDawStore.getState().statusAnnouncement).toBe("");
    } finally {
      act(() => useDawStore.getState().setShellBreakpoint("desktop"));
    }
  });

  it("does not emit the phone late-Check announcement on desktop", async () => {
    server.status = "pending";
    const release = holdStatus();
    useDawStore.setState({ statusAnnouncement: "" });
    mount();
    expect(heading()).toBe("filler f1");
    release();
    await checks();
    await waitFor(() =>
      expect(heading()).toBe("Check the transcript before cutting"),
    );
    expect(useDawStore.getState().statusAnnouncement).toBe("");
  });
});

describe("Review host hearing and editing", () => {
  it("plays B with mode suggested and 3 s of padding, with no waveform handles", async () => {
    mount();
    expect(
      screen.queryAllByRole("slider", {
        name: (name) => !name.startsWith("Episode overview"),
      }),
    ).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: "B" }));
    await waitFor(() => expect(wire.preview).toHaveBeenCalled());
    const url = String(first(first(wire.preview.mock.calls)));
    expect(url).toContain("edit_id=f1");
    expect(url).toContain("mode=suggested");
    expect(url).toContain("pad_sec=3");
  });

  it.each([
    ["placed", F1, "f1"],
    [
      "unplaced",
      edit("u", "filler", 0, { timeline_start: null, timeline_end: null }),
      "u",
    ],
  ])("opens a %s edit in Edit", async (_name, target, id) => {
    mount([target]);
    await userEvent.click(screen.getByRole("button", { name: /Open in Edit/ }));
    expect(useDawStore.getState().stage).toBe("edit");
    expect(useDawStore.getState().selection).toMatchObject({
      kind: "pending",
      id,
    });
  });
});

describe("Review host Open in Edit reveal", () => {
  it("makes a request stamped for Edit, owed to both surfaces, for a suggestion", async () => {
    mount();
    useDawStore.setState({ linkedReveal: null, followingClientId: null });
    await userEvent.click(screen.getByRole("button", { name: /Open in Edit/ }));
    await waitFor(() =>
      expect(useDawStore.getState().linkedReveal).not.toBeNull(),
    );
    const { linkedReveal, selection, stage } = useDawStore.getState();
    expect(stage).toBe("edit");
    expect(linkedReveal).toMatchObject({
      subject: "selection",
      shownOn: [],
      stage: "edit",
    });
    expect(linkedReveal?.selection).toBe(selection);
    const now = performance.now();
    expect(
      linkedRevealRegistry.owed("timeline", useDawStore.getState(), now),
    ).toBe(true);
    expect(
      linkedRevealRegistry.owed("script", useDawStore.getState(), now),
    ).toBe(true);
  });
});

describe("Review host unsure words", () => {
  const word = (index: number, text: string) => ({
    track_id: "host",
    source_id: null,
    word_index: index,
    text,
    confidence: 0.4,
  });
  const cuts = () => [
    edit("f1", "filler", 10, { unsure_words: [word(1, "gnu")] }),
    edit("f2", "filler", 20, { unsure_words: [word(1, "gnu")] }),
    edit("f3", "filler", 30, {
      timeline_start: null as never,
      unsure_words: [word(2, "orc")],
    }),
  ];
  const setup = (status: typeof server.status = "pending", edits = cuts()) => {
    server.status = status;
    server.words = [
      { text: "uncle", unsure: true, at: 5, listed: true },
      { text: "gnu", unsure: true, at: 10, listed: true },
      { text: "orc", unsure: true, at: 30, listed: false },
    ];
    mount(edits);
  };
  const rows = () =>
    within(screen.getByRole("region", { name: "Unsure words" }))
      .getAllByRole("button")
      .map((b) => b.textContent ?? "");
  const pick = (name: RegExp) =>
    userEvent.click(
      within(screen.getByRole("region", { name: "Unsure words" })).getByRole(
        "button",
        { name },
      ),
    );
  const fix = async (text: string) => {
    await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
    const field = screen.getByRole("textbox", { name: /^Corrected text for/ });
    await userEvent.clear(field);
    await userEvent.type(field, text);
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
  };

  it("keeps retained unsure rows but counts only active transcript words in Checks", async () => {
    setup();
    await checks();
    expect(rows()).toEqual([
      expect.stringContaining("uncle"),
      expect.stringContaining("gnu"),
      expect.stringContaining("orc"),
    ]);
    const regions = screen
      .getAllByRole("region")
      .map((r) => r.getAttribute("aria-label"));
    expect(regions.indexOf("Checks")).toBeLessThan(
      regions.indexOf("Unsure words"),
    );
    expect(screen.getAllByText("2 unsure words").length).toBeGreaterThan(0);
    expect(screen.queryByText("Run the CLI refine.")).toBeNull();
  });

  it("retires the open unsure word when its audio is cut and restores its row on Undo", async () => {
    setup("pending", []);
    await pick(/gnu/);
    expect(rows()).toEqual([
      expect.stringContaining("uncle"),
      expect.stringContaining("gnu"),
    ]);
    expect(heading()).toBe("Is this “gnu”?");

    const beforeCut = server.words;
    server.words = beforeCut.map((word, index) =>
      index === 1 ? { ...word, mappable: false } : word,
    );
    snapshot();

    await waitFor(() =>
      expect(rows()).toEqual([expect.stringContaining("uncle")]),
    );
    expect(heading()).toBe("Check the transcript before cutting");
    await pick(/uncle/);
    expect(heading()).toBe("Is this “uncle”?");

    server.words = beforeCut;
    snapshot();

    await waitFor(() =>
      expect(rows()).toEqual([
        expect.stringContaining("uncle"),
        expect.stringContaining("gnu"),
      ]),
    );
    await pick(/gnu/);
    expect(heading()).toBe("Is this “gnu”?");
  });

  it("Looks right on a non-final word sends one correction and nothing else, and Undo returns it", async () => {
    setup();
    await pick(/uncle/);
    expect(heading()).toBe("Is this “uncle”?");
    expect(screen.queryByRole("button", { name: /^Keep/ })).toBeNull();
    act(() => {
      press("Enter");
    });
    expect(heading()).toBe("Is this “gnu”?");
    await undoButton();
    expect(sent("CorrectTranscriptWord")).toHaveLength(1);
    expect(sent("CorrectTranscriptWord")[0].payload).toEqual({
      track_id: "host",
      word_index: 0,
      text: "uncle",
      expected_text: "uncle",
    });
    expect(sent("RejectEdits")).toHaveLength(0);
    expect(order).not.toContain("done");
    expect(toast()).toBe("Looks right");
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() => expect(sent("UndoHistory")).toHaveLength(1));
    await waitFor(() => expect(heading()).toBe("Is this “uncle”?"));
    expect(document.activeElement).toBe(stage());
  });

  it("Undo of Looks right on a transcript-only word returns it though the Undo reply carries the old words", async () => {
    server.staleWordsOnUndo = true;
    setup("pending", []);
    await pick(/gnu/);
    act(() => {
      press("Enter");
    });
    await undoButton();
    await waitFor(() => expect(rows()).toHaveLength(1));
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() => expect(sent("UndoHistory")).toHaveLength(1));
    await waitFor(() => expect(rows()).toHaveLength(2));
    await waitFor(() => expect(heading()).toBe("Is this “gnu”?"));
    expect(document.activeElement).toBe(stage());
  });

  it("marks the check after the correction that closes the last word, and puts the check back if the mark fails", async () => {
    setup();
    await pick(/uncle/);
    for (let i = 0; i < 3; i++) {
      act(() => {
        press("Enter");
      });
      await waitFor(() =>
        expect(sent("CorrectTranscriptWord")).toHaveLength(i + 1),
      );
    }
    await waitFor(() => expect(order).toContain("done"));
    expect(order.filter((t) => t !== "UndoHistory")).toEqual([
      "CorrectTranscriptWord",
      "CorrectTranscriptWord",
      "CorrectTranscriptWord",
      "done",
    ]);
    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "Checks" })).toBeNull(),
    );
  });

  it("closes the check with the fingerprint of the text after a Fix on the last word", async () => {
    setup();
    await pick(/uncle/);
    for (let i = 0; i < 2; i++)
      act(() => {
        press("Enter");
      });
    await waitFor(() => expect(sent("CorrectTranscriptWord")).toHaveLength(2));
    await fix("orc2");
    await waitFor(() => expect(order).toContain("done"));
    expect(first(marks).expected_fingerprint).toBe("fp:uncle|gnu|orc2");
    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "Checks" })).toBeNull(),
    );
  });

  it("closes the check with a fresh fingerprint while the status after a Fix is still in flight", async () => {
    setup();
    let release = () => {};
    await pick(/uncle/);
    server.holdStatus = new Promise((resolve) => {
      release = resolve;
    });
    await fix("oncle");
    for (let i = 0; i < 2; i++)
      act(() => {
        press("Enter");
      });
    await waitFor(() => expect(order).toContain("done"));
    release();
    expect(first(marks).expected_fingerprint).toBe("fp:oncle|gnu|orc");
    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "Checks" })).toBeNull(),
    );
  });

  it("holds a two-word cut again after Undo of one word, however the other is decided", async () => {
    setup("done", [
      edit("f1", "filler", 10, {
        unsure_words: [word(0, "uncle"), word(1, "gnu")],
      }),
    ]);
    await pick(/gnu/);
    act(() => {
      press("Enter");
    });
    await waitFor(() => expect(sent("CorrectTranscriptWord")).toHaveLength(1));
    await userEvent.click(await undoButton());
    await waitFor(() => expect(sent("UndoHistory")).toHaveLength(1));
    await pick(/uncle/);
    act(() => {
      press("Enter");
    });
    await waitFor(() => expect(sent("CorrectTranscriptWord")).toHaveLength(2));
    await userEvent.click(screen.getByRole("button", { name: /filler f1/ }));
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
  });

  it("keeps the check, with an error toast, when the closing mark fails", async () => {
    server.markFails = true;
    setup();
    await pick(/uncle/);
    for (let i = 0; i < 3; i++)
      act(() => {
        press("Enter");
      });
    await waitFor(() => expect(order).toContain("done"));
    await checks();
    expect(useDawStore.getState().feedbackToast?.tone).toBe("error");
  });

  it("sends the reviewed fingerprint and explains a changed transcript", async () => {
    server.markChanged = true;
    setup();
    await pick(/uncle/);
    for (let i = 0; i < 3; i++)
      act(() => {
        press("Enter");
      });
    await waitFor(() => expect(order).toContain("done"));
    expect(first(marks).expected_fingerprint).toBe("fp:uncle|gnu|orc");
    await waitFor(() =>
      expect(toast()).toBe(
        "The transcript changed after you reviewed it. Review it again, then mark it checked.",
      ),
    );
    await checks();
  });

  it("sends no word correction or mark while transcript detail is unknown", async () => {
    setup();
    const { project } = useDawStore.getState();
    useDawStore.setState({
      project: project && {
        ...project,
        meta: { ...project.meta, hydration: { transcript_words: false } },
      },
    });
    await pick(/uncle/);
    for (let i = 0; i < 3; i++)
      act(() => {
        press("Enter");
      });
    expect(sent("CorrectTranscriptWord")).toHaveLength(0);
    expect(order).not.toContain("done");
    expect(screen.getByRole("button", { name: "Fix text" })).toBeGated();
    await checks();
  });

  it("Fix text sends the new text, then re-marks a done check and re-waives a waived one", async () => {
    server.notes = "heard it";
    setup("done");
    await pick(/uncle/);
    await fix("oncle");
    await undoButton();
    expect(sent("CorrectTranscriptWord")[0].payload).toMatchObject({
      text: "oncle",
      expected_text: "uncle",
    });
    expect(toast()).toBe("Fixed “uncle” to “oncle”");
    await waitFor(() => expect(order).toContain("done"));
    expect(first(marks).expected_fingerprint).toBe("fp:oncle|gnu|orc");
    expect(server.waived).toEqual([]);
  });

  it("says so in the toast when keeping a done check after a Fix fails", async () => {
    server.markFails = true;
    setup("done");
    await pick(/uncle/);
    await fix("oncle");
    await waitFor(() => expect(order).toContain("done"));
    await waitFor(() =>
      expect(toast()).toMatch(
        "Fixed “uncle” to “oncle”. The transcript check could not be kept. Mark it checked again.",
      ),
    );
  });

  it("frees the cuts that hold a word as soon as the word is confirmed from its own row", async () => {
    setup("done");
    await pick(/gnu/);
    act(() => {
      press("Enter");
    });
    await waitFor(() => expect(sent("CorrectTranscriptWord")).toHaveLength(1));
    await userEvent.click(screen.getByRole("button", { name: /filler f1/ }));
    expect(screen.getByRole("button", { name: "Cut" })).toBeEnabled();
    await userEvent.click(screen.getByRole("button", { name: /filler f2/ }));
    expect(screen.getByRole("button", { name: "Cut" })).toBeEnabled();
  });

  it("holds the freed cuts again when Looks right on their word is undone", async () => {
    server.omitSnapshot = true;
    setup("done");
    await pick(/gnu/);
    act(() => {
      press("Enter");
    });
    await waitFor(() => expect(sent("CorrectTranscriptWord")).toHaveLength(1));
    await userEvent.click(screen.getByRole("button", { name: /filler f1/ }));
    expect(screen.getByRole("button", { name: "Cut" })).toBeEnabled();
    await userEvent.click(await undoButton());
    await waitFor(() => expect(sent("UndoHistory")).toHaveLength(1));
    await waitFor(() =>
      expect(wire.refresh).toHaveBeenCalledWith(PATH, "full"),
    );
    await userEvent.click(screen.getByRole("button", { name: /filler f1/ }));
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
    await userEvent.click(screen.getByRole("button", { name: /filler f2/ }));
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
  });

  it("holds the freed cuts again on Undo though the server dropped the word after Fix", async () => {
    // Fix freed the cut while the store still listed the word; the Undo reply
    // then arrives with the word already dropped, so the store cannot say
    // which cuts to hold.
    server.omitSnapshot = true;
    server.undoKeepsFixedWordsConfirmed = true;
    setup("done");
    await pick(/gnu/);
    act(() => {
      press("Enter");
    });
    await waitFor(() => expect(sent("CorrectTranscriptWord")).toHaveLength(1));
    await userEvent.click(screen.getByRole("button", { name: /filler f1/ }));
    expect(screen.getByRole("button", { name: "Cut" })).toBeEnabled();
    server.omitSnapshot = false;
    await userEvent.click(await undoButton());
    await waitFor(() => expect(sent("UndoHistory")).toHaveLength(1));
    await waitFor(() =>
      expect(wire.refresh).toHaveBeenCalledWith(PATH, "full"),
    );
    await userEvent.click(screen.getByRole("button", { name: /filler f1/ }));
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
  });

  it("frees the cuts that hold a word even when no fresh project arrives", async () => {
    server.omitSnapshot = true;
    setup("done");
    await pick(/gnu/);
    act(() => {
      press("Enter");
    });
    await waitFor(() => expect(sent("CorrectTranscriptWord")).toHaveLength(1));
    await userEvent.click(screen.getByRole("button", { name: /filler f1/ }));
    expect(screen.getByRole("button", { name: "Cut" })).toBeEnabled();
  });

  it("takes back the re-mark and then the word on Undo of a Fix on a checked transcript", async () => {
    setup("done");
    await pick(/uncle/);
    await fix("oncle");
    await waitFor(() => expect(order).toContain("done"));
    await userEvent.click(await undoButton());
    await waitFor(() => expect(sent("UndoHistory")).toHaveLength(2));
    expect(server.status).toBe("done");
    expect(screen.queryByRole("region", { name: "Checks" })).toBeNull();
  });

  it("re-waives a waived check with its notes", async () => {
    server.notes = "heard it";
    setup("waived");
    await pick(/gnu/);
    await fix("new");
    await waitFor(() => expect(server.waived).toEqual(["heard it"]));
    expect(order).not.toContain("done");
  });

  it("sends neither mark nor waiver after a Fix while the check is pending", async () => {
    setup();
    await pick(/gnu/);
    await fix("new");
    await undoButton();
    expect(order).toEqual(["CorrectTranscriptWord"]);
  });

  it("leaves an unsure cut out of Cut all, and Fix on its card frees the verb for a plain Cut", async () => {
    setup("done");
    expect(screen.queryByRole("button", { name: /^Cut all/ })).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /filler f1/ }));
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
    await fix("knew");
    await waitFor(() => expect(sent("CorrectTranscriptWord")).toHaveLength(1));
    expect(heading()).toBe("filler f1");
    await userEvent.click(screen.getByRole("button", { name: "Cut" }));
    await waitFor(() => expect(sent("ApproveEdits")).toHaveLength(1));
    expect(sent("ApproveEdits")[0].payload).toEqual({
      ids: ["f1"],
      hold_blocked: true,
    });
  });

  it("keeps a source proposal blocked when its only unsure word is unmappable", async () => {
    setup("done", [
      edit("f1", "filler", 10, { unsure_words: [word(1, "uncle")] }),
    ]);
    server.words = [
      { text: "ordinary", unsure: false, at: 10, listed: true },
      {
        text: "uncle",
        unsure: true,
        at: 10.25,
        listed: true,
        mappable: false,
      },
    ];
    snapshot();

    expect(screen.queryByRole("button", { name: /^Cut all/ })).toBeNull();
    expect(screen.queryByRole("button", { name: "Fix text" })).toBeNull();
    expect(screen.getByRole("button", { name: /filler f1/ })).toBeVisible();
    expect(heading()).toBe("filler f1");
    expect(screen.getByText("Open it in Edit to resolve.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
    expect(screen.getByRole("button", { name: /^Keep/ })).toBeEnabled();

    press("Enter");
    expect(sent("ApproveEdits")).toHaveLength(0);
  });

  it("keeps Open in Edit reachable on a phone when no eligible Fix word remains", async () => {
    stubViewportShell("phone");
    setup("done", [
      edit("f1", "filler", 10, { unsure_words: [word(1, "uncle")] }),
    ]);
    server.words = [
      { text: "ordinary", unsure: false, at: 10, listed: true },
      { text: "uncle", unsure: true, at: 10.25, listed: true, mappable: false },
    ];
    snapshot();
    act(() => useDawStore.getState().setShellBreakpoint("phone"));

    try {
      expect(heading()).toBe("filler f1");
      expect(document.querySelector(".sys-decision")).toHaveAttribute(
        "data-layout",
        "phone",
      );
      expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
      const open = screen.getByRole("button", {
        name: "Open in Edit",
      });
      expect(open).toBeVisible();
      await userEvent.click(open);
      expect(useDawStore.getState().stage).toBe("edit");
      expect(useDawStore.getState().selection).toMatchObject({
        kind: "pending",
        id: "f1",
      });
    } finally {
      act(() => useDawStore.getState().setShellBreakpoint("desktop"));
    }
  });

  it("does not carry an open Fix draft from a retired word to the next proposal word", async () => {
    setup("done", [
      edit("f1", "filler", 10, {
        unsure_words: [word(0, "uncle"), word(1, "gnu")],
      }),
    ]);
    await userEvent.click(screen.getByRole("button", { name: /filler f1/ }));
    await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
    const field = screen.getByRole("textbox", {
      name: /^Corrected text for/,
    });
    await userEvent.clear(field);
    await userEvent.type(field, "distinctive uncle draft");

    server.words = server.words.map((item, index) =>
      index === 0 ? { ...item, mappable: false } : item,
    );
    snapshot();

    expect(heading()).toBe("filler f1");
    expect(
      screen.queryByRole("textbox", { name: /^Corrected text for/ }),
    ).toBeNull();
    expect(sent("CorrectTranscriptWord")).toHaveLength(0);
    await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
    expect(
      screen.getByRole("textbox", { name: /^Corrected text for/ }),
    ).toHaveValue("gnu");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));

    expect(sent("CorrectTranscriptWord")).toHaveLength(1);
    expect(sent("CorrectTranscriptWord")[0].payload).toEqual({
      track_id: "host",
      word_index: 1,
      text: "gnu",
      expected_text: "gnu",
    });
  });

  it("opens Fix with the current word after a closed editor's target retires", async () => {
    setup("done", [
      edit("f1", "filler", 10, {
        unsure_words: [word(0, "uncle"), word(1, "gnu")],
      }),
    ]);
    await userEvent.click(screen.getByRole("button", { name: /filler f1/ }));

    server.words = server.words.map((item, index) =>
      index === 0 ? { ...item, mappable: false } : item,
    );
    snapshot();

    expect(heading()).toBe("filler f1");
    await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
    expect(
      screen.getByRole("textbox", { name: /^Corrected text for/ }),
    ).toHaveValue("gnu");
  });

  it("Fixes the surviving word after a pending suggestion's first word becomes unmappable", async () => {
    setup("pending", [
      edit("f1", "filler", 10, {
        unsure_words: [word(0, "uncle"), word(1, "gnu")],
      }),
    ]);
    await userEvent.click(screen.getByRole("button", { name: /filler f1/ }));
    expect(heading()).toBe("filler f1");

    server.words = server.words.map((item, index) =>
      index === 0 ? { ...item, mappable: false } : item,
    );
    snapshot();

    await waitFor(() => expect(heading()).toBe("filler f1"));
    await fix("new gnu");

    expect(sent("CorrectTranscriptWord")).toHaveLength(1);
    expect(sent("CorrectTranscriptWord")[0].payload).toEqual({
      track_id: "host",
      word_index: 1,
      text: "new gnu",
      expected_text: "gnu",
    });
  });

  it("says so when the words do not reload after Undo", async () => {
    setup("pending", []);
    await pick(/gnu/);
    act(() => {
      press("Enter");
    });
    server.reloadFails = true;
    await userEvent.click(await undoButton());
    await waitFor(() =>
      expect(wire.refresh).toHaveBeenCalledWith(PATH, "full"),
    );
    await waitFor(() =>
      expect(toast()).toBe(
        "Undone, but the words did not reload. Reload the project to see them.",
      ),
    );
  });

  it("frees the cut that holds a word even when the closing mark fails", async () => {
    server.markFails = true;
    server.omitSnapshot = true;
    setup();
    await pick(/uncle/);
    for (let i = 0; i < 3; i++)
      act(() => {
        press("Enter");
      });
    await waitFor(() => expect(order).toContain("done"));
    await checks();
    await userEvent.click(screen.getByRole("button", { name: /filler f3/ }));
    expect(screen.getByRole("button", { name: "Cut" })).toBeEnabled();
  });

  it("keeps the cut held when the correction is refused", async () => {
    server.correctFails = true;
    setup("done");
    await userEvent.click(screen.getByRole("button", { name: /filler f1/ }));
    await fix("knew");
    await waitFor(() =>
      expect(useDawStore.getState().feedbackToast?.tone).toBe("error"),
    );
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
  });

  it("keeps a two-word cut held after one Fix", async () => {
    setup("done", [
      edit("f1", "filler", 10, {
        unsure_words: [word(0, "uncle"), word(1, "gnu")],
      }),
    ]);
    await userEvent.click(screen.getByRole("button", { name: /filler f1/ }));
    await fix("knew");
    await waitFor(() => expect(sent("CorrectTranscriptWord")).toHaveLength(1));
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
  });

  it("reverts a word and says why when the correction is refused", async () => {
    server.correctFails = true;
    setup();
    await pick(/uncle/);
    act(() => {
      press("Enter");
    });
    await waitFor(() =>
      expect(useDawStore.getState().feedbackToast?.tone).toBe("error"),
    );
    expect(heading()).toBe("Is this “uncle”?");
  });

  it("opens a word in Edit and hears it padded, or says it is off the timeline", async () => {
    setup();
    const begin = vi.fn();
    useDawStore.setState({ beginAudition: begin });
    await pick(/gnu/);
    await userEvent.click(screen.getByRole("button", { name: "Hear" }));
    expect(begin).toHaveBeenCalledWith({ playheadSec: 8, untilSec: 12.5 });
    await pick(/orc/);
    await userEvent.click(screen.getByRole("button", { name: "Hear" }));
    expect(toast()).toBe("This word is not on the timeline.");
    await pick(/gnu/);
    await userEvent.click(screen.getByRole("button", { name: /Open in Edit/ }));
    expect(useDawStore.getState().selection).toEqual({
      kind: "transcriptRange",
      trackId: "host",
      sourceId: null,
      startWordIndex: 1,
      endWordIndex: 1,
    });
    expect(useDawStore.getState().stage).toBe("edit");
    await waitFor(() =>
      expect(useDawStore.getState().linkedReveal).toMatchObject({
        subject: "selection",
        shownOn: ["script"],
        stage: "edit",
      }),
    );
    expect(useDawStore.getState().linkedReveal?.selection).toBe(
      useDawStore.getState().selection,
    );
  });

  it("clamps the playhead to the timeline when Open in Edit jumps to a word", async () => {
    setup();
    await pick(/gnu/);
    const project = useDawStore.getState().project;
    if (!project) throw new Error("no project");
    useDawStore.setState({
      project: { ...project, timeline_duration_sec: 6 },
    });
    await userEvent.click(screen.getByRole("button", { name: /Open in Edit/ }));
    await waitFor(() => expect(useDawStore.getState().stage).toBe("edit"));
    expect(useDawStore.getState().playheadSec).toBe(6);
  });

  it("reveals the exact far unsure word from Open in Edit with Follow off", async () => {
    const utterances: CombinedUtterance[] = Array.from(
      { length: 400 },
      (_, n) => {
        const trackId = n % 2 === 0 ? "host" : "guest";
        const sourceId = trackId === "host" ? null : "guest-source";
        const wordIndex = Math.floor(n / 2);
        const text = n === 5 || n === 350 ? "Echo" : `word${n}`;
        return {
          track_id: trackId,
          source_id: sourceId,
          speaker: trackId === "host" ? "Maya" : "Anneke",
          start: n,
          end: n + 0.5,
          timeline_start: n,
          timeline_end: n + 0.5,
          text,
          mappable: true,
          words: [
            {
              text,
              start: n,
              end: n + 0.5,
              timeline_start: n,
              timeline_end: n + 0.5,
              word_index: wordIndex,
              mappable: true,
            },
          ],
        };
      },
    );
    const target: PendingUnsureWord = {
      track_id: "host",
      source_id: null,
      word_index: 175,
      text: "Echo",
      confidence: 0.4,
    };
    const project = minimalProject({
      transcript: { utterances },
      tracks: [
        sampleTrack({ id: "host", speaker: "Maya" }),
        sampleTrack({ id: "guest", speaker: "Anneke" }),
      ],
      pending_edits: [edit("far", "filler", 350, { unsure_words: [target] })],
      timeline_duration_sec: 400,
    });
    useDawStore.getState().hydrate(PATH, project);
    useDawStore.setState({
      stage: "review",
      guestMode: null,
      transcriptFollowPlayhead: false,
    });
    editWorkspace.script = true;
    render(<App />);

    await userEvent.click(
      within(screen.getByRole("region", { name: "Unsure words" })).getByRole(
        "button",
        { name: /Echo/ },
      ),
    );
    await userEvent.click(screen.getByRole("button", { name: /Open in Edit/ }));

    expect(useDawStore.getState().selection).toEqual({
      kind: "transcriptRange",
      trackId: "host",
      sourceId: null,
      startWordIndex: 175,
      endWordIndex: 175,
    });
    expect(useDawStore.getState().playheadSec).toBe(350);
    expect(useDawStore.getState().transcriptFollowPlayhead).toBe(false);
    const farEcho = document.querySelector<HTMLElement>(
      '.sys-script-word[data-word-key="host::175"]',
    );
    expect(farEcho).toBeInTheDocument();
    expect(farEcho).toHaveTextContent("Echo");
    expect(farEcho).toHaveAttribute("data-selected", "");
  });

  it("does not revive an old hold when a cut becomes unsure again", async () => {
    server.held = [{ id: "f2", label: "filler f2", reason: "unsure_word" }];
    mount();
    await userEvent.click(screen.getByRole("button", { name: "Cut all 3" }));
    await undoButton();
    await userEvent.click(screen.getByRole("button", { name: /filler f2/ }));
    expect(screen.getByText(/Unsure word: is this/)).toBeVisible();
    const heldNote = /Check the word first/;
    expect(
      within(screen.getByRole("article")).getByText(heldNote),
    ).toBeVisible();
    const unsure = server.pending;
    server.pending = server.pending.map((e) =>
      e.id === "f2" ? { ...e, unsure_words: [] } : e,
    );
    snapshot();
    expect(
      within(screen.getByRole("article")).queryByText(heldNote),
    ).toBeNull();

    server.pending = unsure;
    snapshot();
    expect(screen.getByText(/Unsure word: is this/)).toBeVisible();
    expect(
      within(screen.getByRole("article")).queryByText(heldNote),
    ).toBeNull();
  });
});

describe("Review host undo of the transcript check", () => {
  const markChecked = async () => {
    server.status = "pending";
    mount([]);
    await checks();
    await screen.findByRole("heading", {
      level: 2,
      name: "Check the transcript before cutting",
    });
    press("Enter");
    await waitFor(() => expect(order).toContain("done"));
  };
  const cutAnywayAndUndo = async () => {
    server.gate = true;
    mount();
    server.status = "pending";
    press("Enter");
    await waitFor(() => expect(toast()).toMatch(/Cut again to cut anyway/));
    await checks();
    press("Enter");
    await userEvent.click(await cutAnyway());
    await waitFor(() => expect(sent("ApproveEdits")).toHaveLength(2));
    await userEvent.click(await undoButton());
  };

  it("offers Undo after Mark as checked, and Undo takes back the step it recorded", async () => {
    await markChecked();
    await userEvent.click(await undoButton());
    await waitFor(() => expect(sent("UndoHistory")).toHaveLength(1));
    expect(sent("UndoHistory")[0].payload.expected_head_id).toBe("h1");
  });

  it("brings the Check row back, selected, and the status pending after Undo of Mark as checked", async () => {
    await markChecked();
    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "Checks" })).toBeNull(),
    );
    await userEvent.click(await undoButton());
    await checks();
    expect(heading()).toBe("Check the transcript before cutting");
    expect(server.status).toBe("pending");
  });

  it("undoes the check and then the word on Undo of a Fix on the last unsure word", async () => {
    server.status = "pending";
    server.words = [
      { text: "uncle", unsure: true, at: 5, listed: true },
      { text: "gnu", unsure: true, at: 10, listed: true },
    ];
    mount([]);
    await checks();
    await userEvent.click(
      within(screen.getByRole("region", { name: "Unsure words" })).getByRole(
        "button",
        { name: /uncle/ },
      ),
    );
    press("Enter");
    await waitFor(() => expect(sent("CorrectTranscriptWord")).toHaveLength(1));

    await userEvent.click(screen.getByRole("button", { name: "Fix text" }));
    const field = screen.getByRole("textbox", { name: /^Corrected text for/ });
    await userEvent.clear(field);
    await userEvent.type(field, "Gnu");
    await userEvent.click(screen.getByRole("button", { name: "Save" }));
    await waitFor(() => expect(order).toContain("done"));
    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "Checks" })).toBeNull(),
    );

    await userEvent.click(await undoButton());
    await waitFor(() =>
      expect(
        sent("UndoHistory").map((u) => u.payload.expected_head_id),
      ).toEqual(["h3", "h2"]),
    );
    await checks();
    expect(server.status).toBe("pending");
    await waitFor(() =>
      expect(
        within(screen.getByRole("region", { name: "Unsure words" })).getByRole(
          "button",
          { name: /gnu/ },
        ),
      ).toBeVisible(),
    );
  });

  it("undoes the check and then the word on Undo of Looks right on the last unsure word", async () => {
    server.status = "pending";
    server.words = [{ text: "gnu", unsure: true, at: 10, listed: true }];
    mount([]);
    await checks();
    await userEvent.click(
      within(screen.getByRole("region", { name: "Unsure words" })).getByRole(
        "button",
        { name: /gnu/ },
      ),
    );
    press("Enter");
    await waitFor(() => expect(order).toContain("done"));
    await waitFor(() =>
      expect(screen.queryByRole("region", { name: "Checks" })).toBeNull(),
    );

    await userEvent.click(await undoButton());
    await waitFor(() => expect(sent("UndoHistory")).toHaveLength(2));
    await checks();
    expect(server.status).toBe("pending");
  });

  it("undoes the cut and then the waiver on Undo of Cut anyway", async () => {
    await cutAnywayAndUndo();
    await waitFor(() =>
      expect(
        sent("UndoHistory").map((u) => u.payload.expected_head_id),
      ).toEqual(["h2", "h1"]),
    );
  });

  it("restores the cut row and brings the Check row back after Undo of Cut anyway", async () => {
    await cutAnywayAndUndo();
    await checks();
    await waitFor(() => expect(heading()).toBe("filler f1"));
    expect(server.status).toBe("pending");
  });

  it("keeps the waiver when the Undo of Cut anyway is refused", async () => {
    server.undoRefused = true;
    await cutAnywayAndUndo();
    await waitFor(() =>
      expect(useDawStore.getState().feedbackToast?.tone).toBe("error"),
    );
    expect(sent("UndoHistory")).toHaveLength(1);
    expect(server.status).toBe("waived");
  });
});

setProjectAnnotations(preview);

const mounted: HTMLElement[] = [];
afterEach(() => {
  for (const el of mounted.splice(0)) el.remove();
});

async function show(story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  mounted.push(canvasElement);
  await story.run({ canvasElement });
  return { canvasElement, canvas: within(canvasElement) };
}

const S = composeStories({
  ...reviewHostStories,
  Composing: { ...reviewHostStories.Composing, play: undefined },
  GuestRegionFailure: {
    ...reviewHostStories.GuestRegionFailure,
    play: undefined,
  },
  LoadError: { ...reviewHostStories.LoadError, play: undefined },
});

const busySkeleton = (root: HTMLElement) =>
  root.querySelector(".sys-skeleton[aria-busy='true']");

describe("Review host stories", () => {
  it("shows the Queue", async () => {
    const { canvas } = await show(S.Default);
    expect(canvas.getByRole("region", { name: "Queue" })).toBeVisible();
  });

  it.each(["CommentThread", "CommentThreadPhone"] as const)(
    "shows the whole thread in %s",
    async (name) => {
      const { canvas } = await show(S[name]);
      const title = canvas.getByRole("heading", { name: "Comment from Ines" });
      const card = title.closest("article") as HTMLElement;
      expect(title).toBeVisible();
      expect(within(card).getByText("Looking at it now.")).toBeVisible();
      expect(
        within(card).getByRole("checkbox", { name: "Review the cut" }),
      ).toBeVisible();
      expect(
        within(card).getByRole("textbox", { name: "Reply to Ines" }),
      ).toBeVisible();
      expect(
        within(card).getByRole("button", { name: "Resolve" }),
      ).toBeEnabled();
    },
  );

  it("shows Find more's progress", async () => {
    const { canvas } = await show(S.FindMore);
    expect(canvas.getByText("Finding suggestions")).toBeVisible();
    expect(canvas.getByText("40%")).toBeVisible();
  });

  it("gates Find more while another job runs", async () => {
    const { canvas } = await show(S.FindMoreBusy);
    const find = canvas.getByRole("button", { name: "Find more" });
    expect(find).toBeGated();
    expect(find).toHaveAttribute(
      "data-tip",
      "Wait for the current action to finish.",
    );
  });

  it("lists unsure words", async () => {
    const { canvas } = await show(S.UnsureWords);
    const group = canvas.getByRole("region", { name: "Unsure words" });
    expect(within(group).getAllByRole("button").length).toBeGreaterThan(0);
  });

  it("focuses the comment field and drops the draft on Escape", async () => {
    const { canvas } = await show(S.Composing);
    const field = canvas.getByRole("textbox", { name: "Comment" });
    await waitFor(() => expect(field).toHaveFocus());
    expect(canvas.getByText("0:40")).toBeVisible();
    await userEvent.type(field, "Trim this{Escape}");
    await waitFor(() =>
      expect(canvas.queryByRole("textbox", { name: "Comment" })).toBeNull(),
    );
    expect(useDawStore.getState().commentDraft).toBeNull();
  });

  it("marks the Review stage busy while loading", async () => {
    const { canvasElement } = await show(S.Loading);
    expect(
      canvasElement.querySelector(
        "[data-stage-host='review'][aria-busy='true']",
      ),
    ).not.toBeNull();
  });

  it("says the transcript didn't load and retries", async () => {
    const { canvas } = await show(S.LoadError);
    expect(
      canvas.getByRole("heading", { name: "The transcript didn't load" }),
    ).toBeVisible();
    await userEvent.click(canvas.getByRole("button", { name: "Try again" }));
    expect(S.LoadError.args.loadFailure?.onRetry).toHaveBeenCalledOnce();
  });

  it("shows a busy, announced retry", async () => {
    const { canvas } = await show(S.LoadRetrying);
    const retry = await canvas.findByRole("button", { name: "Trying…" });
    expect(retry).toHaveAttribute("aria-busy", "true");
    expect(retry).toHaveAttribute("aria-disabled", "true");
    expect(
      await within(await canvas.findByRole("alert")).findByRole("status"),
    ).toHaveTextContent("Trying again…");
  });

  it("gives a Commenter the Queue, a name and a comment field, and no decisions", async () => {
    const { canvas } = await show(S.GuestCommenter);
    expect(canvas.getByRole("region", { name: "Queue" })).toBeVisible();
    for (const name of [/^Cut/, /^Keep/, /Find more/, /Deliver/, /Resolve/])
      expect(canvas.queryByRole("button", { name })).toBeNull();
    expect(canvas.getByRole("textbox", { name: "Comment" })).toBeVisible();
    expect(canvas.getByRole("textbox", { name: "Your name" })).toBeVisible();
  });

  it("gives a Viewer the Queue with no comment field and no decisions", async () => {
    const { canvas } = await show(S.GuestViewer);
    expect(canvas.getByRole("region", { name: "Queue" })).toBeVisible();
    for (const name of [/^Cut/, /^Keep/, /Find more/, /Deliver/, /Resolve/])
      expect(canvas.queryByRole("button", { name })).toBeNull();
    expect(canvas.queryByRole("textbox", { name: "Comment" })).toBeNull();
    expect(canvas.queryByRole("button", { name: "Comment" })).toBeNull();
  });

  it("keeps the Queue and Comment usable while transcript words are pending, through Retry", async () => {
    const { canvas, canvasElement } = await show(
      S.GuestCommenterTranscriptPending,
    );
    expect(canvas.getAllByRole("region", { name: "Queue" })[0]).toBeVisible();
    expect(
      await canvas.findByRole("textbox", { name: "Comment" }),
    ).toBeEnabled();
    expect(busySkeleton(canvasElement)).not.toBeNull();
    expect(
      canvas.queryByText("The host has not made a transcript of this version."),
    ).toBeNull();
    await userEvent.click(
      await canvas.findByRole("button", { name: "Retry" }, { timeout: 6_000 }),
    );
    expect(busySkeleton(canvasElement)).not.toBeNull();
    expect(
      await canvas.findByRole("textbox", { name: "Comment" }),
    ).toBeEnabled();
  }, 15_000);

  it("explains a failed transcript in plain words and keeps focus on Try again", async () => {
    const { canvas } = await show(S.GuestCommenterTranscriptFailure);
    const alert = canvas
      .getByRole("heading", { name: "The transcript didn't load" })
      .closest<HTMLElement>('[role="alert"]');
    if (!alert) throw new Error("The transcript failure should be an alert");
    expect(within(alert).getByText("Try again in a moment.")).toBeVisible();
    expect(
      within(alert).queryByText(/server_seq|Invalid document basis/),
    ).toBeNull();
    const usable = async () => {
      expect(canvas.getAllByRole("region", { name: "Queue" })[0]).toBeVisible();
      expect(
        await canvas.findByRole("textbox", { name: "Comment" }),
      ).toBeEnabled();
    };
    await usable();
    const retry = within(alert).getByRole("button", { name: "Try again" });
    await userEvent.click(retry);
    await waitFor(() => expect(retry).toHaveFocus());
    expect(
      within(alert).getByRole("heading", {
        name: "The transcript didn't load",
      }),
    ).toBeVisible();
    await usable();
  });

  it("offers no skeleton and no comment field to a Viewer without transcript words", async () => {
    const { canvas, canvasElement } = await show(
      S.GuestViewerTranscriptWordsUnavailable,
    );
    expect(canvas.getAllByRole("region", { name: "Queue" })[0]).toBeVisible();
    expect(busySkeleton(canvasElement)).toBeNull();
    expect(
      canvas.queryByText("The host has not made a transcript of this version."),
    ).toBeNull();
    expect(canvas.queryByRole("textbox", { name: "Comment" })).toBeNull();
    expect(canvas.queryByRole("button", { name: /^Comment at/ })).toBeNull();
  });

  it("says there are no comments yet to a Commenter", async () => {
    const { canvas } = await show(S.GuestCommenterEmpty);
    expect(
      await canvas.findByRole("textbox", { name: "Comment" }),
    ).toBeVisible();
    expect(
      canvas.queryByRole("button", { name: /^Show\b.*\bcomments?/ }),
    ).toBeNull();
    expect(
      (await canvas.findAllByText(/^(No comments( yet)?|0 comments)$/))[0],
    ).toBeVisible();
    expect(canvas.queryByRole("button", { name: /Deliver/ })).toBeNull();
  });

  it("gives a Viewer a read-only transcript with nothing selected", async () => {
    const { canvas, canvasElement } = await show(S.GuestViewerReadsTranscript);
    const script = canvasElement.querySelector(".stage-host-guest-script");
    expect(script).not.toBeNull();
    expect(within(script as HTMLElement).getByText("Read only")).toBeVisible();
    expect(canvas.queryByRole("textbox", { name: "Comment" })).toBeNull();
    expect(
      canvasElement.querySelector(".sys-script-word[data-selected]"),
    ).toBeNull();
  });

  it.each([
    ["GuestCommenterPlayerCard", true],
    ["GuestViewerPlayerCard", false],
  ] as const)(
    "puts one expanded Player first in %s",
    async (name, commenter) => {
      const { canvas, canvasElement } = await show(S[name]);
      await waitFor(() =>
        expect(
          canvasElement.querySelectorAll(".sys-player--expanded"),
        ).toHaveLength(1),
      );
      expect(canvas.queryByRole("group", { name: "Player" })).toBeNull();
      expect(canvas.getByRole("button", { name: "Play" })).toBeVisible();
      expect(canvas.getByLabelText(/^Episode overview/)).toBeVisible();
      const script = canvasElement.querySelector(".stage-host-guest-script");
      expect(script).not.toBeNull();
      if (commenter) {
        const field = await canvas.findByRole("textbox", { name: "Comment" });
        expect(
          field.compareDocumentPosition(script as Element) &
            Node.DOCUMENT_POSITION_FOLLOWING,
        ).toBeTruthy();
      }
    },
  );

  it("floats Comment and Suggest a cut over a selected word", async () => {
    const { canvas } = await show(S.GuestCommenterSelection);
    const bar = canvas.getByRole("toolbar", { name: "Selection actions" });
    expect(within(bar).getByRole("button", { name: "Comment" })).toBeVisible();
    expect(
      within(bar).getByRole("button", { name: "Suggest a cut" }),
    ).toBeVisible();
  });

  it("keeps the Queue, composer and Player usable when the transcript fails", async () => {
    const { canvas, canvasElement } = await show(S.GuestRegionFailure);
    expect(canvas.getByRole("region", { name: "Queue" })).toBeVisible();
    expect(canvas.getByRole("textbox", { name: "Comment" })).toBeEnabled();
    expect(canvasElement.querySelector(".sys-player--expanded")).not.toBeNull();
    await userEvent.click(canvas.getByRole("button", { name: "Try again" }));
    expect(S.GuestRegionFailure.args.loadFailure?.onRetry).toHaveBeenCalled();
  });
});
