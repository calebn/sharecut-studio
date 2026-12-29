import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

const wire = vi.hoisted(() => ({
  post: vi.fn(),
  rows: [] as { command_id: string }[],
  conflicts: {} as Record<string, unknown[]>,
  seek: vi.fn(async () => ({ ok: true })),
}));
vi.mock("../../api/documentTransport", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/documentTransport")>()),
  postHostDocumentCommand: wire.post,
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
  loadHostAttention: async (path: string) => ({
    pending: wire.rows.length,
    conflicts: [...(wire.conflicts[path] ?? [])],
  }),
  settleHostCommandOutcome: async (
    path: string,
    id: string,
    outcome: unknown,
    remove: boolean,
  ) => {
    if (outcome) (wire.conflicts[path] ??= []).push(outcome);
    if (remove) wire.rows = wire.rows.filter((r) => r.command_id !== id);
  },
  removeHostQueuedCommands: async (_path: string, ids: string[]) => {
    wire.rows = wire.rows.filter((r) => !ids.includes(r.command_id));
  },
}));
const gate = vi.hoisted(() => ({ deny: false }));
vi.mock("../../shareMode", async (importOriginal) => {
  const real = await importOriginal<typeof import("../../shareMode")>();
  return {
    ...real,
    canApplyPass12: (...args: Parameters<typeof real.canApplyPass12>) =>
      !gate.deny && real.canApplyPass12(...args),
  };
});
vi.mock("../../commands/seek", () => ({ seekTransport: wire.seek }));

import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { requestHostDrain } from "../../services/offlineQueue/drainOfflineQueue";
import {
  seedDeliverView,
  showOutput,
} from "../../stages/deliver/deliverWideFixture";
import { READY } from "../../stages/deliver/feedFixture";
import { KEY } from "../../stages/deliver/feedLogic";
import { useDawStore } from "../../state/dawStore";
import { commandLocks } from "../../test/commandLocks";
import { expectTip } from "../../test/expectTip";
import { fakeExportServer } from "../../test/fakeExportServer";
import {
  minimalProject,
  sampleComment,
  sampleTrack,
} from "../../test/fixtures";
import { stubViewportShell } from "../../test/viewportShell";
import type { HistoryEntryId } from "../../types/project";
import { ApiError } from "../../utils/apiError";
import { DeliverStage as HostDeliverStage } from "./DeliverStage";
import { patchDeliverDraft } from "./deliverDraft";
import { ExportFlowProvider } from "./exportFlow";
import { ShareFlowProvider } from "./shareFlow";

function DeliverStage() {
  return (
    <ExportFlowProvider>
      <ShareFlowProvider>
        <HostDeliverStage />
      </ShareFlowProvider>
    </ExportFlowProvider>
  );
}

let runs = 0;
let PATH = "";
let OTHER = "";

const INTRO = { time: 0, title: "Intro" };
const MIDDLE = { time: 120, title: "Middle" };
const OUTRO = { time: 300, title: "Outro" };
const CLIP = {
  id: "s1",
  track_id: "t1",
  start: 10,
  end: 40,
  score: 0.9,
  title_suggestion: "A line" as string | null,
  approved: false,
  review_required: false,
};

const APPROVED = { ...CLIP, approved: true };

type Held = {
  chapters: { time: number; title: string }[];
  social_clips: (typeof CLIP)[];
};

function projectAt(head: string, held: Partial<Held> = {}) {
  const base = minimalProject();
  return minimalProject({
    tracks: [sampleTrack()],
    timeline_duration_sec: 600,
    chapters: held.chapters ?? [INTRO, MIDDLE],
    social_clips: held.social_clips ?? [CLIP],
    history: {
      ...base.history,
      head_id: head as HistoryEntryId,
      edit_head_id: head as HistoryEntryId,
    },
  });
}

const server = {
  held: { chapters: [INTRO, MIDDLE], social_clips: [CLIP] } as Held,
  seq: 0,
};
const network = { mode: "up" as "up" | "down" | "refusing" };

function serve(type: string, p: Record<string, number | string | boolean>) {
  const { held } = server;
  if (type === "AddChapter") {
    held.chapters = [
      ...held.chapters,
      { time: Number(p.time), title: String(p.title) },
    ].sort((a, b) => a.time - b.time);
  } else if (type === "UpdateChapter") {
    held.chapters = held.chapters.map((c) =>
      c.time === p.old_time && c.title === p.old_title
        ? { time: Number(p.time), title: String(p.title) }
        : c,
    );
  } else if (type === "DeleteChapter") {
    held.chapters = held.chapters.filter(
      (c) => !(c.time === p.time && c.title === p.title),
    );
  } else if (type === "UpdateSocialClip") {
    held.social_clips = held.social_clips.map((c) =>
      c.id === p.id ? { ...c, start: Number(p.start), end: Number(p.end) } : c,
    );
  } else if (type === "UpdateSocialClipDetails") {
    held.social_clips = held.social_clips.map((c) =>
      c.id === p.id
        ? {
            ...c,
            ...(p.title !== undefined && {
              title_suggestion: String(p.title).trim() || null,
            }),
            ...(p.approved !== undefined && { approved: Boolean(p.approved) }),
          }
        : c,
    );
  } else if (type === "ProposeSocialClips") {
    held.social_clips = [
      ...held.social_clips.filter((c) => c.approved),
      {
        ...CLIP,
        id: "s9",
        title_suggestion: "A new idea",
        start: 200,
        end: 230,
      },
    ];
  } else if (type === "DeleteSocialClip") {
    held.social_clips = held.social_clips.filter((c) => c.id !== p.id);
  } else if (type === "UndoHistory") {
    held.social_clips = [CLIP];
  }
}

function answer(body: {
  type: string;
  payload: Record<string, number | string | boolean>;
}) {
  if (network.mode === "down") {
    return { ok: false, status: 503, failure: new ApiError("busy", null, 503) };
  }
  if (network.mode === "refusing") {
    return {
      ok: false,
      status: 404,
      failure: new ApiError(
        "chapter not found: 'Middle' at 120.0",
        "not_found",
        404,
      ),
    };
  }
  serve(body.type, body.payload);
  server.seq += 1;
  return {
    ok: true,
    data: {
      history_head_id: `s${server.seq}`,
      snapshot: {
        server_seq: server.seq,
        project: projectAt(`s${server.seq}`, server.held),
      },
    },
  };
}

/** What was sent, without the History step of its times (api/timedCommands.test.ts). */
const sent = () =>
  wire.post.mock.calls.map(([, body]) => {
    const { times_head_id: _readAt, ...payload } = body.payload;
    return [body.type, payload];
  });
const setProject = (project: ReturnType<typeof projectAt>) =>
  act(() => useDawStore.getState().setProject(project));
const removeMiddle = () =>
  userEvent.click(screen.getByRole("button", { name: "Remove Middle" }));

afterEach(() => {
  vi.unstubAllGlobals();
});

beforeEach(() => {
  fakeExportServer();
  runs += 1;
  PATH = `/tmp/deliver-host/${runs}/episode.sharecut`;
  OTHER = `/tmp/deliver-host/${runs}/other.project.json`;
  vi.clearAllMocks();
  gate.deny = false;
  Object.defineProperty(navigator, "locks", {
    configurable: true,
    value: commandLocks(),
  });
  sessionStorage.clear();
  wire.rows = [];
  wire.conflicts = {};
  network.mode = "up";
  server.held = { chapters: [INTRO, MIDDLE], social_clips: [CLIP] };
  server.seq = 0;
  wire.post.mockImplementation(async (_path: string, body) => answer(body));
  stubViewportShell("desktop");
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore.getState().hydrate(PATH, projectAt("h1"));
  useDawStore.setState({ stage: "deliver", guestMode: null, playheadSec: 300 });
  seedDeliverView();
});

describe("Deliver host Resolve fix", () => {
  it("picks the earliest open comment for Review", async () => {
    setProject(
      minimalProject({
        tracks: [sampleTrack()],
        timeline_duration_sec: 600,
        comments: [
          sampleComment({ id: "late", timeline_start: 90 }),
          sampleComment({ id: "done", timeline_start: 5, resolved: true }),
          sampleComment({ id: "early", timeline_start: 30 }),
        ],
      }),
    );
    render(<DeliverStage />);
    await userEvent.click(screen.getByRole("button", { name: /^Resolve/ }));
    expect(useDawStore.getState().selection).toMatchObject({
      kind: "comment",
      id: "early",
    });
    expect(useDawStore.getState().stage).toBe("review");
  });
});

describe("Deliver host mix row while only the transcript is out of date", () => {
  it("keeps Mix up to date and says the transcript is out of date", () => {
    seedDeliverView("episode", { readinessOpen: true });
    setProject(
      minimalProject({
        tracks: [sampleTrack({ stem_is_fresh: true })],
        timeline_duration_sec: 600,
        render_status: {
          needs_rerender: false,
          reconciliation: { stale: true },
          premix: { exists: true, stale_vs_stems: false },
        },
      }),
    );
    render(<DeliverStage />);
    expect(screen.getByText("Mix up to date")).toBeInTheDocument();
    expect(screen.getByText("Transcript out of date")).toBeInTheDocument();
    expect(screen.queryByText("Edited since the last mix")).toBeNull();
    expect(screen.queryByRole("button", { name: "Refresh mix" })).toBeNull();
  });
});

describe("Deliver host mix row when policy turns the reconcile off", () => {
  it("says Current, not Transcript out of date", () => {
    seedDeliverView("episode", { readinessOpen: true });
    setProject(
      minimalProject({
        tracks: [sampleTrack({ stem_is_fresh: true })],
        timeline_duration_sec: 600,
        render_status: {
          needs_rerender: false,
          reconciliation: { stale: true, auto: false },
          premix: { exists: true, stale_vs_stems: false },
        },
      }),
    );
    render(<DeliverStage />);
    expect(screen.getByText("Mix up to date")).toBeInTheDocument();
    expect(screen.getByText("Current")).toBeInTheDocument();
    expect(screen.queryByText("Transcript out of date")).toBeNull();
  });
});

describe("Deliver host mix row while a background reconcile runs", () => {
  seedDeliverView("episode", { readinessOpen: true });
  it("says Current, not Transcript out of date", () => {
    seedDeliverView("episode", { readinessOpen: true });
    setProject(
      minimalProject({
        tracks: [sampleTrack({ stem_is_fresh: true })],
        timeline_duration_sec: 600,
        render_status: {
          needs_rerender: false,
          reconciliation: { stale: true, pending: true, auto: true },
          premix: { exists: true, stale_vs_stems: false },
        },
      }),
    );
    render(<DeliverStage />);
    expect(screen.getByText("Current")).toBeInTheDocument();
    expect(screen.queryByText("Transcript out of date")).toBeNull();
  });
});

describe("Deliver host write-back through the command queue", () => {
  it("saves nothing on mount, even under StrictMode", () => {
    render(
      <StrictMode>
        <DeliverStage />
      </StrictMode>,
    );
    expect(wire.post).not.toHaveBeenCalled();
  });

  it("deletes a removed chapter by its time and title", async () => {
    seedDeliverView("chapters");
    render(<DeliverStage />);
    await removeMiddle();
    await waitFor(() =>
      expect(sent()).toEqual([
        ["DeleteChapter", { time: 120, title: "Middle" }],
      ]),
    );
  });

  it("adds a chapter at the playhead", async () => {
    seedDeliverView("chapters");
    render(<DeliverStage />);
    await userEvent.click(
      screen.getByRole("button", { name: /Add at playhead/ }),
    );
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    expect(sent()[0]).toEqual([
      "AddChapter",
      { time: 300, title: "Chapter 3" },
    ]);
  });

  function refuseChapters(type: string, failure: Error) {
    wire.post.mockImplementation(
      async (_path: string, body: { type: string }) =>
        body.type === type
          ? { ok: false, status: 400, failure }
          : answer(body as Parameters<typeof answer>[0]),
    );
  }
  function listen() {
    const said: string[] = [];
    const stop = useDawStore.subscribe((state, previous) => {
      if (state.statusAnnouncementSeq !== previous.statusAnnouncementSeq)
        said.push(state.statusAnnouncement);
    });
    return { said, stop };
  }

  it.each([
    ["Late already starts at 5:00", "chapter_time_taken"],
    ["A chapter needs a title", "chapter_title_required"],
    ["chapter time must be at most 1e12 seconds", "invalid_chapter"],
  ])(
    "says a chapter refusal (%s) and shows the saved chapters again",
    async (message, code) => {
      seedDeliverView("chapters");
      refuseChapters("AddChapter", new ApiError(message, code, 400));
      const { said, stop } = listen();
      try {
        render(<DeliverStage />);
        await userEvent.click(
          screen.getByRole("button", { name: /Add at playhead/ }),
        );
        await waitFor(() => expect(said).toContain(message));
        await waitFor(() =>
          expect(
            screen.queryByRole("textbox", { name: "Title of Chapter 3" }),
          ).toBeNull(),
        );
        expect(
          screen.getByRole("textbox", { name: "Title of Middle" }),
        ).toBeInTheDocument();
        expect(screen.queryByText("Could not save your changes")).toBeNull();
      } finally {
        stop();
      }
    },
  );

  it("shows the server's chapters after a refused chapter edit, so the next edit sends from them", async () => {
    seedDeliverView("chapters");
    refuseChapters(
      "UpdateChapter",
      new ApiError("Intro already starts at 0:00", "chapter_time_taken", 400),
    );
    render(<DeliverStage />);
    const title = screen.getByRole("textbox", { name: "Title of Middle" });
    await userEvent.clear(title);
    await userEvent.type(title, "Centre{Enter}");
    await waitFor(() =>
      expect(
        screen.getByRole("textbox", { name: "Title of Middle" }),
      ).toHaveValue("Middle"),
    );
    wire.post.mockImplementation(async (_path: string, body: unknown) =>
      answer(body as Parameters<typeof answer>[0]),
    );
    const again = screen.getByRole("textbox", { name: "Title of Middle" });
    await userEvent.clear(again);
    await userEvent.type(again, "Core{Enter}");
    await waitFor(() =>
      expect(sent().at(-1)).toEqual([
        "UpdateChapter",
        { old_time: 120, old_title: "Middle", time: 120, title: "Core" },
      ]),
    );
  });

  it("leaves a conflict to the unsaved banner and does not say its text", async () => {
    seedDeliverView("chapters");
    refuseChapters("AddChapter", new ApiError("boom", null, 409));
    const { said, stop } = listen();
    try {
      render(<DeliverStage />);
      await userEvent.click(
        screen.getByRole("button", { name: /Add at playhead/ }),
      );
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "Could not save your changes",
      );
      expect(said).not.toContain("boom");
    } finally {
      stop();
    }
  });

  it("retitles a chapter in one command, not one per key", async () => {
    seedDeliverView("chapters");
    render(<DeliverStage />);
    const title = screen.getByRole("textbox", { name: "Title of Middle" });
    await userEvent.clear(title);
    await userEvent.type(title, "Centre{Enter}");
    await waitFor(() =>
      expect(sent()).toEqual([
        [
          "UpdateChapter",
          { old_time: 120, old_title: "Middle", time: 120, title: "Centre" },
        ],
      ]),
    );
  });

  it("retimes a chapter", async () => {
    seedDeliverView("chapters");
    render(<DeliverStage />);
    const time = screen.getByRole("spinbutton", { name: "Time of Middle" });
    await userEvent.click(time);
    await userEvent.keyboard("3:00{Enter}");
    await waitFor(() =>
      expect(sent()).toEqual([
        [
          "UpdateChapter",
          { old_time: 120, old_title: "Middle", time: 180, title: "Middle" },
        ],
      ]),
    );
  });

  it("trims a clip", async () => {
    seedDeliverView("clips");
    render(<DeliverStage />);
    await userEvent.click(
      screen.getByRole("button", { name: "More for A line" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Trim" }),
    );
    await userEvent.click(
      screen.getByRole("spinbutton", { name: "Out of A line" }),
    );
    await userEvent.keyboard("{Control>}a{/Control}0:30{Enter}");
    await waitFor(() =>
      expect(sent()).toEqual([
        ["UpdateSocialClip", { id: "s1", start: 10, end: 30 }],
      ]),
    );
  });

  it("deletes a removed clip", async () => {
    seedDeliverView("clips");
    render(<DeliverStage />);
    await userEvent.click(
      screen.getByRole("button", { name: "More for A line" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Remove" }),
    );
    await waitFor(() =>
      expect(sent()).toEqual([["DeleteSocialClip", { id: "s1" }]]),
    );
  });

  it("goes from loading to the stage when the project arrives", async () => {
    seedDeliverView("chapters");
    useDawStore.setState({ project: null });
    const { container } = render(<DeliverStage />);
    expect(container.querySelector("[aria-busy='true']")).not.toBeNull();
    setProject(projectAt("h1"));
    expect(
      await screen.findByRole("button", { name: "Remove Middle" }),
    ).toBeInTheDocument();
    expect(wire.post).not.toHaveBeenCalled();
  });
});

describe("Deliver host when a save does not land at once", () => {
  it("keeps the edit and says it is waiting when the server is busy", async () => {
    seedDeliverView("chapters");
    network.mode = "down";
    render(<DeliverStage />);
    await removeMiddle();
    const status = await screen.findByRole("status");
    expect(status).toHaveTextContent("Not saved yet");
    expect(status).toHaveTextContent("1 waiting to send");
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.queryByRole("button", { name: "Remove Middle" })).toBeNull();
    expect(wire.rows).toHaveLength(1);
  });

  it("keeps the edit through a revision that arrives while it waits", async () => {
    seedDeliverView("chapters");
    network.mode = "down";
    render(<DeliverStage />);
    await removeMiddle();
    await screen.findByRole("status");
    setProject(projectAt("h2"));
    expect(screen.queryByRole("button", { name: "Remove Middle" })).toBeNull();
    expect(screen.getByRole("status")).toBeInTheDocument();
  });

  it("settles when the queue drains and the document catches up", async () => {
    seedDeliverView("chapters");
    network.mode = "down";
    render(<DeliverStage />);
    await removeMiddle();
    await screen.findByRole("status");
    network.mode = "up";
    await act(async () => requestHostDrain(PATH));
    await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
    expect(screen.queryByRole("button", { name: "Remove Middle" })).toBeNull();
    expect(useDawStore.getState().project?.chapters).toEqual([INTRO]);
    expect(wire.rows).toHaveLength(0);
  });

  it("keeps the page's edit and says so when the save is refused", async () => {
    seedDeliverView("chapters");
    network.mode = "refusing";
    render(<DeliverStage />);
    await removeMiddle();
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not save your changes");
    expect(alert).not.toHaveTextContent("chapter not found");
    expect(screen.queryByRole("button", { name: "Remove Middle" })).toBeNull();
    await userEvent.click(
      within(alert).getByRole("button", { name: "Show the saved version" }),
    );
    expect(
      await screen.findByRole("button", { name: "Remove Middle" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows the other project's chapters and writes only to it", async () => {
    seedDeliverView("chapters");
    network.mode = "refusing";
    render(<DeliverStage />);
    await removeMiddle();
    await screen.findByRole("alert");
    network.mode = "up";
    act(() =>
      useDawStore
        .getState()
        .hydrate(OTHER, projectAt("o1", { chapters: [OUTRO] })),
    );
    showOutput("chapters");
    const outro = await screen.findByRole("button", { name: "Remove Outro" });
    expect(screen.queryByRole("button", { name: "Remove Intro" })).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    await userEvent.click(outro);
    await waitFor(() => expect(wire.post).toHaveBeenCalledTimes(2));
    expect(wire.post.mock.calls[1]?.[0]).toBe(OTHER);
    expect(sent()[1]).toEqual(["DeleteChapter", { time: 300, title: "Outro" }]);
  });

  it("keeps the refusal for the first project while another is open", async () => {
    seedDeliverView("chapters");
    network.mode = "refusing";
    render(<DeliverStage />);
    await removeMiddle();
    await screen.findByRole("alert");
    act(() =>
      useDawStore
        .getState()
        .hydrate(OTHER, projectAt("o1", { chapters: [OUTRO] })),
    );
    showOutput("chapters");
    await screen.findByRole("button", { name: "Remove Outro" });
    act(() => useDawStore.getState().hydrate(PATH, projectAt("h1")));
    showOutput("chapters");
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove Middle" })).toBeNull();
  });

  it("does not let a save for the first project hold back the next one", async () => {
    seedDeliverView("chapters");
    let finish: () => void = () => {};
    wire.post.mockImplementationOnce(
      (_path: string, body) =>
        new Promise((resolve) => (finish = () => resolve(answer(body)))),
    );
    render(<DeliverStage />);
    await removeMiddle();
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    act(() =>
      useDawStore
        .getState()
        .hydrate(OTHER, projectAt("o1", { chapters: [INTRO] })),
    );
    showOutput("chapters");
    expect(
      await screen.findByRole("button", { name: "Remove Intro" }),
    ).toBeInTheDocument();
    await act(async () => finish());
    expect(
      screen.getByRole("button", { name: "Remove Intro" }),
    ).toBeInTheDocument();
  });
});

describe("Deliver host when a refusal needs the page back", () => {
  it("shows the saved version at once, even while another save is in flight", async () => {
    seedDeliverView("chapters");
    network.mode = "refusing";
    render(<DeliverStage />);
    const title = screen.getByRole("textbox", { name: "Title of Middle" });
    await userEvent.clear(title);
    await userEvent.type(title, "Mid2{Enter}");
    const alert = await screen.findByRole("alert");
    let finish: () => void = () => {};
    wire.post.mockImplementationOnce(
      (_path: string, body) =>
        new Promise((resolve) => (finish = () => resolve(answer(body)))),
    );
    await userEvent.click(screen.getByRole("button", { name: "Remove Intro" }));
    await waitFor(() => expect(wire.post).toHaveBeenCalledTimes(2));
    await userEvent.click(
      within(alert).getByRole("button", { name: "Show the saved version" }),
    );
    expect(screen.queryByRole("alert")).toBeNull();
    expect(
      screen.getByRole("textbox", { name: "Title of Middle" }),
    ).toBeInTheDocument();
    network.mode = "up";
    await act(async () => finish());
  });

  it("says so when a waiting edit is refused as the queue drains", async () => {
    seedDeliverView("chapters");
    network.mode = "down";
    render(<DeliverStage />);
    const title = screen.getByRole("textbox", { name: "Title of Middle" });
    await userEvent.clear(title);
    await userEvent.type(title, "Mid2{Enter}");
    await screen.findByRole("status");
    network.mode = "refusing";
    await act(async () => requestHostDrain(PATH));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not save your changes");
    expect(
      screen.getByRole("textbox", { name: "Title of Mid2" }),
    ).toBeInTheDocument();
    await userEvent.click(
      within(alert).getByRole("button", { name: "Show the saved version" }),
    );
    expect(
      await screen.findByRole("textbox", { name: "Title of Middle" }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it.each([
    {
      name: "a refused removal is dismissed",
      restore: async () => {
        await userEvent.click(
          within(screen.getByRole("alert")).getByRole("button", {
            name: "Show the saved version",
          }),
        );
      },
      mode: "refusing" as const,
    },
    {
      name: "the project brings the clip back",
      restore: async () =>
        setProject(projectAt("h3", { social_clips: [APPROVED] })),
      mode: "up" as const,
    },
  ])(
    "brings a clip back with the project's own title and approval when $name",
    async ({ restore, mode }) => {
      seedDeliverView("clips");
      network.mode = mode;
      server.held.social_clips = [APPROVED];
      useDawStore
        .getState()
        .setProject(projectAt("h1", { social_clips: [APPROVED] }));
      render(<DeliverStage />);
      await userEvent.click(
        screen.getByRole("button", { name: "More for A line" }),
      );
      await userEvent.click(
        await screen.findByRole("menuitem", { name: "Remove" }),
      );
      if (mode === "refusing") await screen.findByRole("alert");
      else await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
      await restore();
      expect(await screen.findByDisplayValue("A line")).toBeInTheDocument();
      expect(screen.getByText("Used")).toBeInTheDocument();
    },
  );
});

describe("Deliver host edits still being made when the page goes away", () => {
  const nudge = async () => {
    await userEvent.click(
      screen.getByRole("button", { name: "More for A line" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Trim" }),
    );
    screen.getByRole("slider", { name: "Out handle of A line" }).focus();
    await userEvent.keyboard("{ArrowLeft}{ArrowLeft}");
    expect(wire.post).not.toHaveBeenCalled();
  };

  it("sends the trim when the stage is left", async () => {
    seedDeliverView("clips");
    const view = render(<DeliverStage />);
    await nudge();
    view.unmount();
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    expect(sent()[0]?.[0]).toBe("UpdateSocialClip");
  });

  it("sends the trim once when the document changes under it", async () => {
    seedDeliverView("clips");
    render(<DeliverStage />);
    await nudge();
    setProject(projectAt("h2", { chapters: [INTRO] }));
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    expect(sent()[0]?.[0]).toBe("UpdateSocialClip");
  });

  it("sends a chapter title typed but not yet committed when the stage is left", async () => {
    seedDeliverView("chapters");
    const view = render(<DeliverStage />);
    const title = screen.getByRole("textbox", { name: "Title of Middle" });
    await userEvent.type(title, " two");
    expect(wire.post).not.toHaveBeenCalled();
    view.unmount();
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    expect(sent()[0]).toEqual([
      "UpdateChapter",
      { old_time: 120, old_title: "Middle", time: 120, title: "Middle two" },
    ]);
  });
});

describe("Deliver host text typed but not yet entered", () => {
  const renamed = { chapters: [{ time: 0, title: "Opening" }, MIDDLE] };

  it("keeps a chapter title being typed when the document changes under it", async () => {
    seedDeliverView("chapters");
    render(<DeliverStage />);
    const title = screen.getByRole("textbox", { name: "Title of Middle" });
    await userEvent.type(title, " two");
    setProject(projectAt("h2", renamed));
    expect(title).toHaveFocus();
    expect(title).toHaveValue("Middle two");
    expect(wire.post).not.toHaveBeenCalled();
    server.held = { ...server.held, ...renamed };
    await userEvent.keyboard("!{Tab}");
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    expect(sent()[0]).toEqual([
      "UpdateChapter",
      { old_time: 120, old_title: "Middle", time: 120, title: "Middle two!" },
    ]);
    act(() => (document.activeElement as HTMLElement).blur());
    await screen.findByRole("textbox", { name: "Title of Opening" });
    screen.getByRole("textbox", { name: "Title of Middle two!" });
  });

  it.each([
    ["mouse", "[MouseLeft]"],
    ["finger", "[TouchA]"],
  ])(
    "does the press of a %s that leaves a field after someone else's change",
    async (_n, keys) => {
      seedDeliverView("chapters");
      render(<DeliverStage />);
      await userEvent.click(
        screen.getByRole("textbox", { name: "Title of Middle" }),
      );
      setProject(projectAt("h2", renamed));
      server.held = { ...server.held, ...renamed };
      await userEvent.pointer({
        keys,
        target: screen.getByRole("button", { name: "Remove Middle" }),
      });
      await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
      expect(sent()[0]).toEqual([
        "DeleteChapter",
        { time: 120, title: "Middle" },
      ]);
      await screen.findByRole("textbox", { name: "Title of Opening" });
    },
  );

  it("shows later changes after a refused edit mounted the page again", async () => {
    seedDeliverView("chapters");
    render(<DeliverStage />);
    wire.post.mockResolvedValueOnce({
      ok: false,
      status: 409,
      failure: new ApiError("taken", "chapter_time_taken", 409),
    });
    await userEvent.type(
      screen.getByRole("textbox", { name: "Title of Middle" }),
      " two{Enter}",
    );
    await waitFor(() =>
      expect(
        screen.getByRole("textbox", { name: "Title of Middle" }),
      ).toHaveValue("Middle"),
    );
    setProject(projectAt("h3", renamed));
    await screen.findByRole("textbox", { name: "Title of Opening" });
  });

  it("sends a chapter time once when the document changes under it", async () => {
    seedDeliverView("chapters");
    render(<DeliverStage />);
    await userEvent.click(
      screen.getByRole("spinbutton", { name: "Time of Middle" }),
    );
    await userEvent.keyboard("2:30");
    setProject(projectAt("h2", renamed));
    expect(wire.post).not.toHaveBeenCalled();
    await userEvent.tab();
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    expect(sent()[0]).toEqual([
      "UpdateChapter",
      { old_time: 120, old_title: "Middle", time: 150, title: "Middle" },
    ]);
  });

  it.each([
    { edge: "In", start: 12, end: 40 },
    { edge: "Out", start: 10, end: 42 },
  ])(
    "sends a clip $edge once when the document changes under it",
    async ({ edge, start, end }) => {
      seedDeliverView("clips");
      render(<DeliverStage />);
      await userEvent.click(
        screen.getByRole("button", { name: "More for A line" }),
      );
      await userEvent.click(
        await screen.findByRole("menuitem", { name: "Trim" }),
      );
      await userEvent.click(
        screen.getByRole("spinbutton", { name: `${edge} of A line` }),
      );
      await userEvent.keyboard(
        `{Control>}a{/Control}0:${edge === "In" ? "12" : "42"}`,
      );
      setProject(projectAt("h2", renamed));
      expect(wire.post).not.toHaveBeenCalled();
      await userEvent.tab();
      await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
      expect(sent()[0]?.[0]).toBe("UpdateSocialClip");
      expect(JSON.stringify(sent()[0])).toContain(`"start":${start}`);
      expect(JSON.stringify(sent()[0])).toContain(`"end":${end}`);
    },
  );
});

describe("Deliver host clip trims", () => {
  it("sends one command for a burst of arrow presses", async () => {
    seedDeliverView("clips");
    render(<DeliverStage />);
    await userEvent.click(
      screen.getByRole("button", { name: "More for A line" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Trim" }),
    );
    screen.getByRole("slider", { name: "Out handle of A line" }).focus();
    await userEvent.keyboard("{ArrowLeft}{ArrowLeft}{ArrowLeft}");
    expect(wire.post).not.toHaveBeenCalled();
    await userEvent.tab();
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    expect(sent()[0]?.[0]).toBe("UpdateSocialClip");
    expect(sent()[0]?.[1]).toMatchObject({ id: "s1", start: 10 });
    expect(sent()[0]?.[1].end).toBeCloseTo(39.97, 5);
  });

  it("sends one command for a drag", async () => {
    seedDeliverView("clips");
    render(<DeliverStage />);
    await userEvent.click(
      screen.getByRole("button", { name: "More for A line" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Trim" }),
    );
    const handle = screen.getByRole("slider", { name: "In handle of A line" });
    fireEvent.pointerDown(handle, { clientX: 10, pointerId: 1, buttons: 1 });
    for (const clientX of [20, 30, 40])
      fireEvent.pointerMove(handle, { clientX, pointerId: 1, buttons: 1 });
    expect(wire.post).not.toHaveBeenCalled();
    fireEvent.pointerUp(handle, { pointerId: 1 });
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
  });
});

describe("Deliver host when the document changes elsewhere", () => {
  it.each([
    {
      name: "chapters",
      open: "chapters",
      remove: removeMiddle,
      restored: () => screen.findByRole("button", { name: "Remove Middle" }),
    },
    {
      name: "clips",
      open: "clips",
      remove: async () => {
        await userEvent.click(
          screen.getByRole("button", { name: "More for A line" }),
        );
        await userEvent.click(
          await screen.findByRole("menuitem", { name: "Remove" }),
        );
      },
      restored: () => screen.findByDisplayValue("A line"),
    },
  ] as const)(
    "shows the $name Undo brings back",
    async ({ open, remove, restored }) => {
      seedDeliverView(open);
      render(<DeliverStage />);
      await remove();
      await waitFor(() =>
        expect(useDawStore.getState().project?.history.head_id).toBe("s1"),
      );
      setProject(projectAt("h3"));
      expect(await restored()).toBeInTheDocument();
      expect(sent()).toHaveLength(1);
    },
  );

  it("keeps an unsaved edit when a revision arrives during the save", async () => {
    seedDeliverView("chapters");
    let finish: () => void = () => {};
    wire.post.mockImplementationOnce(
      (_path: string, body) =>
        new Promise((resolve) => (finish = () => resolve(answer(body)))),
    );
    render(<DeliverStage />);
    await removeMiddle();
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    setProject(projectAt("h2"));
    expect(screen.queryByRole("button", { name: "Remove Middle" })).toBeNull();
    await act(async () => finish());
    expect(screen.queryByRole("button", { name: "Remove Middle" })).toBeNull();
    expect(
      screen.getByRole("button", { name: "Remove Intro" }),
    ).toBeInTheDocument();
    expect(wire.post).toHaveBeenCalledOnce();
  });
});

describe("Deliver host when the stage is left and opened again", () => {
  it("shows the edit that is still waiting to send", async () => {
    seedDeliverView("chapters");
    network.mode = "down";
    const first = render(<DeliverStage />);
    await removeMiddle();
    await screen.findByText("Not saved yet");
    first.unmount();
    render(<DeliverStage />);
    expect(await screen.findByText("Not saved yet")).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Remove Middle" })).toBeNull();
  });

  it("shows the refused save and keeps the edit on the page", async () => {
    seedDeliverView("chapters");
    network.mode = "refusing";
    const first = render(<DeliverStage />);
    await removeMiddle();
    await screen.findByRole("alert");
    first.unmount();
    render(<DeliverStage />);
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Could not save your changes",
    );
    expect(screen.queryByRole("button", { name: "Remove Middle" })).toBeNull();
  });

  it("keeps a refusal that arrives after the stage was left", async () => {
    seedDeliverView("chapters");
    network.mode = "refusing";
    let finish: () => void = () => {};
    wire.post.mockImplementationOnce(
      (_path: string, body) =>
        new Promise((resolve) => (finish = () => resolve(answer(body)))),
    );
    const first = render(<DeliverStage />);
    await removeMiddle();
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    first.unmount();
    await act(async () => finish());
    render(<DeliverStage />);
    expect(await screen.findByRole("alert")).toBeInTheDocument();
  });

  it("keeps how far the open output's bench was scrolled", () => {
    // jsdom does not load the desktop stylesheet. Establish the scrolling
    // host before both the focus and scroll-memory refs attach.
    const style = document.createElement("style");
    style.textContent = ".dv-bench { overflow-y: auto; }";
    document.head.append(style);
    try {
      const first = render(<DeliverStage />);
      const page = first.container.querySelector<HTMLElement>(".dv-bench");
      if (!page) throw new Error("no bench");
      Object.defineProperty(page, "scrollTop", {
        configurable: true,
        value: 240,
      });
      fireEvent.scroll(page);
      first.unmount();
      expect(
        useDawStore.getState().stageViews.deliver?.panelScroll["bench:episode"],
      ).toBe(240);
    } finally {
      style.remove();
    }
  });
});

describe("Deliver host export while a save is in flight", () => {
  it("holds Export with the reason until the save lands", async () => {
    seedDeliverView("chapters");
    let finish: () => void = () => {};
    wire.post.mockImplementationOnce(
      (_path: string, body) =>
        new Promise((resolve) => (finish = () => resolve(answer(body)))),
    );
    render(<DeliverStage />);
    await removeMiddle();
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    const held = screen.getAllByRole("button", { name: "Export" })[0];
    expect(held).toBeGated();
    expectTip(held, "Saving your changes first.");
    await act(async () => finish());
    await waitFor(() =>
      expect(
        screen.getAllByRole("button", { name: "Export" })[0],
      ).toBeEnabled(),
    );
  });
});

describe("Deliver host export while an edit is not saved", () => {
  const exportHeld = () => screen.getAllByRole("button", { name: "Export" })[0];
  const exportStarts = (spy: { mock: { calls: unknown[][] } }) =>
    spy.mock.calls.filter(
      ([url]) =>
        String(url).includes("/api/export/deliverables") &&
        !String(url).includes("/api/export/deliverables/status"),
    ).length;

  it("holds Export while an edit waits in the offline queue", async () => {
    seedDeliverView("chapters");
    network.mode = "down";
    render(<DeliverStage />);
    await removeMiddle();
    await screen.findByRole("status");
    expect(exportHeld()).toBeGated();
    expectTip(exportHeld(), "Saving your changes first.");
    network.mode = "up";
    await act(async () => requestHostDrain(PATH));
    await waitFor(() => expect(exportHeld()).toBeEnabled());
  });

  it("drops a queued Export request while a change is refused", async () => {
    seedDeliverView("chapters");
    network.mode = "refusing";
    render(<DeliverStage />);
    await removeMiddle();
    await screen.findByRole("alert");
    const fetched = vi.spyOn(globalThis, "fetch");
    act(() => useDawStore.getState().setExportRequested(true));
    await waitFor(() =>
      expect(useDawStore.getState().chrome.exportRequested).toBe(false),
    );
    expect(exportStarts(fetched)).toBe(0);
  });

  it("drops a queued Export request while an edit waits in the offline queue", async () => {
    seedDeliverView("chapters");
    network.mode = "down";
    render(<DeliverStage />);
    await removeMiddle();
    await screen.findByRole("status");
    const fetched = vi.spyOn(globalThis, "fetch");
    act(() => useDawStore.getState().setExportRequested(true));
    await waitFor(() =>
      expect(useDawStore.getState().chrome.exportRequested).toBe(false),
    );
    expect(exportStarts(fetched)).toBe(0);
  });

  it("starts no export from the feed's Export episode while an edit waits in the offline queue", async () => {
    seedDeliverView("feed");
    const standard = globalThis.fetch;
    const unexported = {
      ...READY,
      findings: [
        {
          key: KEY.published,
          severity: "blocker" as const,
          platform: null,
          message: "Set when you export.",
          fix: { kind: "command" as const, command: "export_episode" as const },
        },
      ],
    };
    const fetched = vi.fn((input: RequestInfo | URL, init?: RequestInit) => {
      const url = input instanceof Request ? input.url : String(input);
      return url.includes("/api/feed") &&
        !url.includes("/api/feed/grounded-copy")
        ? Promise.resolve(
            new Response(
              JSON.stringify({ view: unexported, itemXml: "<item/>" }),
              { status: 200, headers: { "Content-Type": "application/json" } },
            ),
          )
        : standard(input, init);
    });
    vi.stubGlobal("fetch", fetched);
    network.mode = "down";
    render(<DeliverStage />);
    await screen.findByRole("button", { name: "Export episode" });
    showOutput("chapters");
    await removeMiddle();
    await screen.findByRole("status");
    showOutput("feed");
    await userEvent.click(
      await screen.findByRole("button", { name: "Export episode" }),
    );
    expect(exportStarts(fetched)).toBe(0);
    network.mode = "up";
    await act(async () => requestHostDrain(PATH));
    await waitFor(() => expect(exportHeld()).toBeEnabled());
    await userEvent.click(
      await screen.findByRole("button", { name: "Export episode" }),
    );
    await waitFor(() => expect(exportStarts(fetched)).toBe(1));
  });

  it("holds Export after a refused save until the saved version is shown", async () => {
    seedDeliverView("chapters");
    network.mode = "refusing";
    render(<DeliverStage />);
    await removeMiddle();
    const alert = await screen.findByRole("alert");
    expect(exportHeld()).toBeGated();
    expectTip(exportHeld(), "Some chapter or clip changes are not saved.");
    await userEvent.click(
      within(alert).getByRole("button", { name: "Show the saved version" }),
    );
    await waitFor(() => expect(exportHeld()).toBeEnabled());
  });
});

describe("Deliver host clip removal", () => {
  const removeClip = async () => {
    await userEvent.click(
      screen.getByRole("button", { name: "More for A line" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Remove" }),
    );
  };

  it("takes the removal back through history when Undo is pressed", async () => {
    seedDeliverView("clips");
    render(<DeliverStage />);
    await removeClip();
    expect(screen.queryByDisplayValue("A line")).toBeNull();
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(screen.getByDisplayValue("A line")).toBeInTheDocument();
    await waitFor(() => expect(wire.post).toHaveBeenCalledTimes(2));
    expect(sent()[0]).toEqual(["DeleteSocialClip", { id: "s1" }]);
    expect(sent()[1]?.[0]).toBe("UndoHistory");
    expect(sent()[1]?.[1]).toMatchObject({ expected_head_id: "s1" });
    expect(server.held.social_clips).toEqual([CLIP]);
  });

  it("refuses the history undo when the role lost Editor access", async () => {
    seedDeliverView("clips");
    render(<DeliverStage />);
    await removeClip();
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    gate.deny = true;
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Undo needs Editor access",
    );
    expect(wire.post).toHaveBeenCalledOnce();
    expect(sent().map(([type]) => type)).not.toContain("UndoHistory");
  });

  it("sends the removal alone when Undo is not pressed", async () => {
    seedDeliverView("clips");
    render(<DeliverStage />);
    await removeClip();
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    expect(sent()).toEqual([["DeleteSocialClip", { id: "s1" }]]);
  });
});

describe("Deliver host values that follow the edits", () => {
  it("counts the chapters the page holds in Readiness", async () => {
    seedDeliverView("chapters", { readinessOpen: true });
    network.mode = "down";
    const { container } = render(<DeliverStage />);
    const chapters = () =>
      within(container.querySelector<HTMLElement>(".dv-readiness") ?? container)
        .getByText("Chapters", { selector: ".sys-status-title" })
        .closest("li");
    expect(chapters()).toHaveTextContent("2");
    await userEvent.click(
      screen.getByRole("button", { name: /Add at playhead/ }),
    );
    expect(chapters()).toHaveTextContent("3");
    await removeMiddle();
    expect(chapters()).toHaveTextContent("2");
  });

  it("plays a trimmed clip from its new start", async () => {
    seedDeliverView("clips");
    network.mode = "down";
    render(<DeliverStage />);
    await userEvent.click(
      screen.getByRole("button", { name: "More for A line" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Trim" }),
    );
    await userEvent.click(
      screen.getByRole("spinbutton", { name: "In of A line" }),
    );
    await userEvent.keyboard("{Control>}a{/Control}0:15{Enter}");
    await userEvent.click(screen.getByRole("button", { name: "Play A line" }));
    expect(wire.seek).toHaveBeenCalledWith(15, null);
  });
});

describe("Deliver host refused-save banner", () => {
  const refusedAt = (
    createdAt: number,
    extra: { type?: string; dismissed?: boolean } = {},
  ) => ({
    kind: "refused" as const,
    reason: "refused",
    recovery: "edit-and-resubmit" as const,
    ...(extra.dismissed === undefined ? {} : { dismissed: extra.dismissed }),
    command: {
      command_id: `refused-${createdAt}-${extra.type ?? "DeleteChapter"}`,
      client_id: "tab-1",
      client_seq: 1,
      type: extra.type ?? "DeleteChapter",
      payload: { time: 120, title: "Middle" },
      structural_mode: "apply" as const,
      created_at: createdAt,
    },
  });
  const seed = (...conflicts: unknown[]) => {
    wire.conflicts[PATH] = conflicts;
  };
  const later = () => Date.now() + 60_000;

  it("shows a refused Deliver save made after the page opened", async () => {
    seed(refusedAt(later()));
    render(<DeliverStage />);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Could not save your changes",
    );
  });

  it.each([
    {
      name: "dismissed",
      conflict: () => refusedAt(later(), { dismissed: true }),
    },
    { name: "older than the page", conflict: () => refusedAt(1) },
    {
      name: "not a refusal",
      conflict: () => ({
        ...refusedAt(later()),
        kind: "unknown" as const,
        recovery: "inspect-history" as const,
      }),
    },
    {
      name: "not a Deliver command",
      conflict: () => refusedAt(later(), { type: "SetTrackMeta" }),
    },
  ])("stays quiet for a refused save that is $name", async ({ conflict }) => {
    seedDeliverView("chapters");
    seed(conflict());
    render(<DeliverStage />);
    await screen.findByRole("textbox", { name: "Title of Middle" });
    await act(async () => requestHostDrain(PATH));
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("shows a refused clip title or approval save, as it is a Deliver command", async () => {
    seed(refusedAt(later(), { type: "UpdateSocialClipDetails" }));
    render(<DeliverStage />);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Could not save your changes",
    );
  });

  it("stays quiet for a refused save the person already acknowledged", async () => {
    seedDeliverView("chapters");
    const at = later();
    seed(refusedAt(at));
    patchDeliverDraft(PATH, () => ({ ackedAt: at }));
    render(<DeliverStage />);
    await screen.findByRole("textbox", { name: "Title of Middle" });
    await act(async () => requestHostDrain(PATH));
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("Deliver host readiness facts", () => {
  it("reports the seconds the edits removed as the Edits saved row", async () => {
    const base = projectAt("h1");
    useDawStore.getState().setProject({
      ...base,
      edit_impact: { ...base.edit_impact, total_removed_sec: 23.6 },
    });
    render(<DeliverStage />);
    const row = (await screen.findByText("Edits saved")).closest("li");
    expect(row).not.toBeNull();
    expect(row).toHaveTextContent("24 s shorter");
    expect(row).not.toHaveTextContent("23.6");
  });

  it("says No cuts yet when the edits removed nothing", async () => {
    const base = projectAt("h1");
    useDawStore.getState().setProject({
      ...base,
      edit_impact: { ...base.edit_impact, total_removed_sec: 0 },
    });
    render(<DeliverStage />);
    const row = (await screen.findByText("Edits saved")).closest("li");
    expect(row).not.toBeNull();
    expect(row).toHaveTextContent("No cuts yet");
    expect(row).not.toHaveTextContent("0.0 s");
  });

  it("links the Edits saved row to Edit with the primary restorable track selected when no review items are pending", async () => {
    const base = projectAt("h1");
    useDawStore.setState({
      stage: "deliver",
      selection: null,
      inspectorKey: null,
    });
    useDawStore.getState().setProject({
      ...base,
      edit_impact: {
        ...base.edit_impact,
        pending_review_count: 0,
        total_removed_sec: 0,
      },
      applied_edits: {
        count: 1,
        records: [
          {
            id: "gf-1",
            applied_at: "2026-12-05T12:00:00Z",
            operation: "fill_gate_holes",
            track_ids: ["host"],
            timeline_start: null,
            timeline_end: null,
            source_start: null,
            source_end: null,
            reason: "mode auto",
            params: { mode: "auto" },
            restore: { state: "ready" },
          },
        ],
      },
    });
    render(<DeliverStage />);
    const row = (await screen.findByText("Edits saved")).closest("li");
    expect(row).not.toBeNull();
    const inspectBtn = within(row!).getByRole("button", {
      name: "Inspect in Edit",
    });
    await userEvent.click(inspectBtn);
    await waitFor(() => {
      expect(useDawStore.getState().stage).toBe("edit");
    });
    expect(useDawStore.getState().selection).toEqual({
      kind: "track",
      trackId: "host",
    });
    expect(useDawStore.getState().inspectorKey).toBe("track:host");
  });
});

describe("Deliver host clip titles and approvals", () => {
  const titleField = () =>
    screen.getByRole("textbox", { name: "Title of A line" });

  it("saves a retitle once, when Enter ends it, and the project shows it", async () => {
    seedDeliverView("clips");
    render(<DeliverStage />);
    const title = titleField();
    await userEvent.clear(title);
    await userEvent.type(title, "  A better line ");
    expect(wire.post).not.toHaveBeenCalled();
    await userEvent.keyboard("{Enter}");
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    expect(sent()).toEqual([
      ["UpdateSocialClipDetails", { id: "s1", title: "A better line" }],
    ]);
    await waitFor(() =>
      expect(useDawStore.getState().project?.social_clips[0]).toMatchObject({
        title_suggestion: "A better line",
      }),
    );
    expect(screen.queryByRole("status")).toBeNull();
    expect(screen.queryByRole("alert")).toBeNull();
    expect(screen.getByDisplayValue("A better line")).toBeInTheDocument();
  });

  it("saves a retitle when the field is left, and sends a cleared one as empty", async () => {
    seedDeliverView("clips");
    render(<DeliverStage />);
    await userEvent.clear(titleField());
    await userEvent.tab();
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    expect(sent()).toEqual([
      ["UpdateSocialClipDetails", { id: "s1", title: "" }],
    ]);
  });

  it("clears a title to the project's Untitled clip, with no second save", async () => {
    seedDeliverView("clips");
    render(<DeliverStage />);
    await userEvent.clear(titleField());
    await userEvent.keyboard("{Enter}");
    await waitFor(() =>
      expect(
        useDawStore.getState().project?.social_clips[0]?.title_suggestion,
      ).toBeNull(),
    );
    await act(async () => requestHostDrain(PATH));
    expect(wire.post).toHaveBeenCalledOnce();
    expect(sent()).toEqual([
      ["UpdateSocialClipDetails", { id: "s1", title: "" }],
    ]);
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("discards a title typed and sent away with Escape, and sends nothing", async () => {
    seedDeliverView("clips");
    const view = render(<DeliverStage />);
    await userEvent.type(titleField(), "zzz{Escape}");
    expect(screen.getByDisplayValue("A line")).toBeInTheDocument();
    await userEvent.tab();
    view.unmount();
    expect(wire.post).not.toHaveBeenCalled();
  });

  it("sends nothing for a title put back to what it was", async () => {
    seedDeliverView("clips");
    render(<DeliverStage />);
    await userEvent.type(titleField(), "x{Backspace}{Enter}");
    expect(wire.post).not.toHaveBeenCalled();
  });

  it("uses a clip with one command and shows it Used", async () => {
    seedDeliverView("clips");
    render(<DeliverStage />);
    await userEvent.click(
      screen.getByRole("button", { name: "Use clip A line" }),
    );
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    expect(sent()).toEqual([
      ["UpdateSocialClipDetails", { id: "s1", approved: true }],
    ]);
    await waitFor(() =>
      expect(useDawStore.getState().project?.social_clips[0]?.approved).toBe(
        true,
      ),
    );
    expect(screen.getByText("Used")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("unuses a used clip with one command", async () => {
    seedDeliverView("clips");
    server.held.social_clips = [APPROVED];
    useDawStore
      .getState()
      .setProject(projectAt("h1", { social_clips: [APPROVED] }));
    render(<DeliverStage />);
    await userEvent.click(
      screen.getByRole("button", { name: "Don't use A line" }),
    );
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    expect(sent()).toEqual([
      ["UpdateSocialClipDetails", { id: "s1", approved: false }],
    ]);
    await waitFor(() =>
      expect(useDawStore.getState().project?.social_clips[0]?.approved).toBe(
        false,
      ),
    );
    expect(
      screen.getByRole("button", { name: "Use clip A line" }),
    ).toBeVisible();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("queues a Don't use command while the server is busy, and sends once it can", async () => {
    seedDeliverView("clips");
    network.mode = "down";
    server.held.social_clips = [APPROVED];
    useDawStore
      .getState()
      .setProject(projectAt("h1", { social_clips: [APPROVED] }));
    render(<DeliverStage />);
    await userEvent.click(
      screen.getByRole("button", { name: "Don't use A line" }),
    );
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Not saved yet",
    );
    expect(wire.rows).toHaveLength(1);
    network.mode = "up";
    await act(async () => requestHostDrain(PATH));
    await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
    expect(useDawStore.getState().project?.social_clips[0]?.approved).toBe(
      false,
    );
    expect(wire.rows).toHaveLength(0);
  });

  it("says it is waiting when the server is busy, and sends once it can", async () => {
    seedDeliverView("clips");
    network.mode = "down";
    render(<DeliverStage />);
    await userEvent.click(
      screen.getByRole("button", { name: "Use clip A line" }),
    );
    const status = await screen.findByRole("status");
    expect(status).toHaveTextContent("Not saved yet");
    expect(screen.getByText("Used")).toBeInTheDocument();
    expect(wire.rows).toHaveLength(1);
    network.mode = "up";
    await act(async () => requestHostDrain(PATH));
    await waitFor(() => expect(screen.queryByRole("status")).toBeNull());
    expect(useDawStore.getState().project?.social_clips[0]?.approved).toBe(
      true,
    );
    expect(wire.rows).toHaveLength(0);
  });

  it("keeps the page's retitle and says so when the project refuses it", async () => {
    seedDeliverView("clips");
    network.mode = "refusing";
    render(<DeliverStage />);
    const title = titleField();
    await userEvent.clear(title);
    await userEvent.type(title, "Mine{Enter}");
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Could not save your changes");
    expect(screen.getByDisplayValue("Mine")).toBeInTheDocument();
    await userEvent.click(
      within(alert).getByRole("button", { name: "Show the saved version" }),
    );
    expect(await screen.findByDisplayValue("A line")).toBeInTheDocument();
    expect(screen.queryByDisplayValue("Mine")).toBeNull();
    expect(
      useDawStore.getState().project?.social_clips[0]?.title_suggestion,
    ).toBe("A line");
  });

  it("sends a title typed but not yet finished when the stage is left", async () => {
    seedDeliverView("clips");
    const view = render(<DeliverStage />);
    await userEvent.type(titleField(), " two");
    expect(wire.post).not.toHaveBeenCalled();
    view.unmount();
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    expect(sent()).toEqual([
      ["UpdateSocialClipDetails", { id: "s1", title: "A line two" }],
    ]);
  });
});

describe("Deliver host Find clips", () => {
  it("proposes through the document command and shows the clips it returns, sending no deletes", async () => {
    seedDeliverView("clips");
    render(<DeliverStage />);
    await userEvent.click(
      screen.getByRole("button", { name: "Find clips in this episode" }),
    );
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    expect(sent()).toEqual([["ProposeSocialClips", {}]]);
    expect(await screen.findByDisplayValue("A new idea")).toBeInTheDocument();
    expect(screen.queryByDisplayValue("A line")).toBeNull();
    expect(sent()).toEqual([["ProposeSocialClips", {}]]);
  });

  it("reads unavailable with the reason while it runs, then recovers", async () => {
    seedDeliverView("clips");
    let release: () => void = () => {};
    wire.post.mockImplementation(
      (_path: string, body: Parameters<typeof answer>[0]) =>
        new Promise((resolve) => {
          release = () => resolve(answer(body));
        }),
    );
    render(<DeliverStage />);
    await userEvent.click(
      screen.getByRole("button", { name: "Find clips in this episode" }),
    );
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    await waitFor(() =>
      expect(screen.getByRole("button", { name: /Find clips/ })).toBeGated(),
    );
    expectTip(
      screen.getByRole("button", { name: /Find clips/ }),
      "Finding clips…",
    );
    release();
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Find clips in this episode" }),
      ).toBeEnabled(),
    );
  });

  it("keeps the existing clips when the proposal is refused", async () => {
    seedDeliverView("clips");
    network.mode = "refusing";
    render(<DeliverStage />);
    await userEvent.click(
      screen.getByRole("button", { name: "Find clips in this episode" }),
    );
    await waitFor(() => expect(wire.post).toHaveBeenCalledOnce());
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Find clips in this episode" }),
      ).toBeEnabled(),
    );
    expect(await screen.findByDisplayValue("A line")).toBeInTheDocument();
    expect(useDawStore.getState().statusAnnouncement).toContain("Find clips");
    expect(screen.queryByText("Could not save your changes")).toBeNull();
  });

  it("says so when a removed clip can't come back, and shows the saved version", async () => {
    seedDeliverView("clips");
    const second = {
      ...CLIP,
      id: "s2",
      start: 100,
      end: 130,
      title_suggestion: "Second",
    };
    server.held.social_clips = [CLIP, second];
    setProject(projectAt("h1", { social_clips: [CLIP, second] }));
    render(<DeliverStage />);
    await userEvent.click(
      screen.getByRole("button", { name: "More for A line" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Remove" }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Use clip Second" }),
    );
    await waitFor(() => expect(wire.post).toHaveBeenCalledTimes(2));
    wire.post.mockResolvedValueOnce({
      ok: false,
      status: 409,
      failure: new ApiError("stale", "history_stale", 409),
    });
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toContain("Can't undo"),
    );
    await waitFor(() =>
      expect(screen.queryByDisplayValue("A line")).toBeNull(),
    );
    expect(screen.getByDisplayValue("Second")).toBeInTheDocument();
    expect(screen.queryByText("Could not save your changes")).toBeNull();
  });

  it("keeps another edit that is not saved when a removed clip can't come back", async () => {
    seedDeliverView("clips");
    const second = { ...CLIP, id: "s2", title_suggestion: "Second" };
    server.held.social_clips = [CLIP, second];
    setProject(projectAt("h1", { social_clips: [CLIP, second] }));
    render(<DeliverStage />);
    await userEvent.click(
      screen.getByRole("button", { name: "More for A line" }),
    );
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Remove" }),
    );
    await waitFor(() => expect(wire.post).toHaveBeenCalledTimes(1));
    network.mode = "refusing";
    const title = screen.getByDisplayValue("Second");
    fireEvent.change(title, { target: { value: "Renamed" } });
    fireEvent.blur(title);
    await screen.findByText("Could not save your changes");
    wire.post.mockResolvedValueOnce({
      ok: false,
      status: 409,
      failure: new ApiError("stale", "history_stale", 409),
    });
    await userEvent.click(screen.getByRole("button", { name: "Undo" }));
    await waitFor(() =>
      expect(screen.queryByDisplayValue("A line")).toBeNull(),
    );
    expect(screen.getByDisplayValue("Renamed")).toBeInTheDocument();
    expect(screen.getByText("Could not save your changes")).toBeInTheDocument();
  });
});
