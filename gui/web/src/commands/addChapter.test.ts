import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import { useDawStore } from "../state/dawStore";
import { deferred } from "../test/deferred";
import { minimalProject } from "../test/fixtures";
import type { ChapterMarker, HistoryEntryId } from "../types/project";
import { ApiError } from "../utils/apiError";
import { mountDeliverChapterAdd } from "./deliverChapterAdd";
import { clearRegisteredCommands, execute } from "./execute";
import { registerDawCommands } from "./register";

vi.mock("../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../api")>();
  return { ...actual, addChapter: vi.fn() };
});

const queue = vi.hoisted(() => ({ count: 0, busy: false }));
vi.mock(
  "../services/offlineQueue/offlineAttention",
  async (importOriginal) => ({
    ...(await importOriginal<
      typeof import("../services/offlineQueue/offlineAttention")
    >()),
    queuedCommandCount: () => queue.count,
  }),
);
vi.mock("../state/documentSendOrder", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../state/documentSendOrder")>()),
  documentActivityBusy: () => queue.busy,
}));

function withChapters(chapters: ChapterMarker[]): void {
  useDawStore.getState().hydrate("/tmp/p.json", {
    ...minimalProject(),
    chapters,
  });
}

describe("edit.addChapter", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    vi.mocked(api.addChapter).mockReset();
    queue.count = 0;
    queue.busy = false;
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
  });

  it.each([
    ["a write waits offline", { count: 1, busy: false }],
    ["a write is still sending", { count: 0, busy: true }],
  ])("lets the server decide the second while %s", async (_name, state) => {
    vi.mocked(api.addChapter).mockResolvedValue(null);
    Object.assign(queue, state);
    withChapters([{ time: 12.1, title: "Cold open" }]);
    useDawStore.getState().setPlayheadSec(12.6);
    const result = await execute("edit.addChapter", {}, { skipWhen: true });
    expect(result).toEqual({ status: "ok" });
    expect(api.addChapter).toHaveBeenCalledWith(
      "/tmp/p.json",
      12.6,
      "Chapter 2",
    );
  });

  it("still refuses a blank title while a write waits offline", async () => {
    queue.count = 2;
    const result = await execute(
      "edit.addChapter",
      { title: " " },
      { skipWhen: true },
    );
    expect(result).toMatchObject({ reason: "A chapter needs a title" });
    expect(api.addChapter).not.toHaveBeenCalled();
  });

  it("says the server's title refusal as is and selects nothing", async () => {
    vi.mocked(api.addChapter).mockRejectedValue(
      new ApiError("A chapter needs a title", "chapter_title_required", 400),
    );
    withChapters([{ time: 12.1, title: "Cold open" }]);
    useDawStore.setState({ selection: null });
    useDawStore.getState().setPlayheadSec(30);
    const result = await execute(
      "edit.addChapter",
      { title: "Late" },
      { skipWhen: true },
    );
    expect(result).toEqual({
      status: "disabled",
      reason: "A chapter needs a title",
      told: true,
    });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "A chapter needs a title",
    );
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      tone: "status",
    });
    expect(useDawStore.getState().selection).toBeNull();
  });

  it("is host-only: disabled with 'No project loaded' when no project is loaded", async () => {
    useDawStore.setState({ project: null });
    const result = await execute("edit.addChapter", {}, { skipWhen: true });
    expect(result).toEqual({ status: "disabled", reason: "No project loaded" });
    expect(api.addChapter).not.toHaveBeenCalled();
  });

  it("treats explicit { title: undefined } as omitted and picks the next chapter title (#3074)", async () => {
    vi.mocked(api.addChapter).mockResolvedValue("h1" as HistoryEntryId);
    useDawStore.getState().setPlayheadSec(12);
    const result = await execute(
      "edit.addChapter",
      { title: undefined } as never,
      { skipWhen: true },
    );
    expect(result).toEqual({ status: "ok" });
    expect(api.addChapter).toHaveBeenCalledWith("/tmp/p.json", 12, "Chapter 1");
  });

  it("adds Chapter N at the playhead, selects it and offers Undo", async () => {
    vi.mocked(api.addChapter).mockResolvedValue("h1" as HistoryEntryId);
    useDawStore.getState().setPlayheadSec(12.34);
    const result = await execute("edit.addChapter", {}, { skipWhen: true });
    expect(result).toEqual({ status: "ok" });
    expect(api.addChapter).toHaveBeenCalledWith(
      "/tmp/p.json",
      12.34,
      "Chapter 1",
    );
    expect(useDawStore.getState().selection).toEqual({
      kind: "chapter",
      id: "Chapter 1",
      time: 12.34,
    });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Added Chapter 1 at 0:12",
    );
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      message: "Added Chapter 1 at 0:12",
      tone: "status",
    });
    expect(useDawStore.getState().feedbackToast?.undo).toBeTruthy();
  });

  it("numbers past a title another chapter already has", async () => {
    vi.mocked(api.addChapter).mockResolvedValue(null);
    withChapters([
      { time: 1, title: "Intro" },
      { time: 30, title: "Chapter 3" },
    ]);
    useDawStore.getState().setPlayheadSec(60);
    await execute("edit.addChapter", {}, { skipWhen: true });
    expect(api.addChapter).toHaveBeenCalledWith("/tmp/p.json", 60, "Chapter 4");
  });

  it("refuses a second another chapter starts in and selects that chapter", async () => {
    withChapters([{ time: 12.1, title: "Cold open" }]);
    useDawStore.getState().setPlayheadSec(12.6);
    const result = await execute("edit.addChapter", {}, { skipWhen: true });
    expect(result).toEqual({
      status: "disabled",
      reason: "Cold open already starts at 0:12",
      told: true,
    });
    expect(api.addChapter).not.toHaveBeenCalled();
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Cold open already starts at 0:12",
    );
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      tone: "status",
    });
    expect(useDawStore.getState().selection).toEqual({
      kind: "chapter",
      id: "Cold open",
      time: 12.1,
    });
    expect(useDawStore.getState().chapterAddPending).toBe(false);
  });

  it.each(["", "   ", "\ufeff\u0085\u001f", null, 7])(
    "refuses explicit invalid title %s before any request",
    async (title) => {
      const result = await execute(
        "edit.addChapter",
        { title },
        { skipWhen: true },
      );
      expect(result).toEqual({
        status: "disabled",
        reason: "A chapter needs a title",
        told: true,
      });
      expect(api.addChapter).not.toHaveBeenCalled();
      expect(useDawStore.getState().chapterAddPending).toBe(false);
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "A chapter needs a title",
      );
    },
  );

  it("says the server's chapter refusal as is, with no failed prefix or error tone", async () => {
    vi.mocked(api.addChapter).mockRejectedValue(
      new ApiError(
        "Cold open already starts at 0:12",
        "chapter_time_taken",
        400,
      ),
    );
    useDawStore.getState().setPlayheadSec(12.5);
    const result = await execute("edit.addChapter", {}, { skipWhen: true });
    expect(result).toEqual({
      status: "disabled",
      reason: "Cold open already starts at 0:12",
      told: true,
    });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Cold open already starts at 0:12",
    );
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      tone: "status",
    });
    expect(useDawStore.getState().chapterAddPending).toBe(false);
  });

  it("is single-flight: a second call while one is in flight is disabled", async () => {
    const pending = deferred<HistoryEntryId | null>();
    vi.mocked(api.addChapter).mockReturnValue(pending.promise);
    const first = execute("edit.addChapter", {}, { skipWhen: true });
    expect(useDawStore.getState().chapterAddPending).toBe(true);
    const second = await execute("edit.addChapter", {}, { skipWhen: true });
    expect(second).toEqual({
      status: "disabled",
      reason: "Add already in progress",
    });
    expect(api.addChapter).toHaveBeenCalledTimes(1);
    pending.resolve(null);
    await first;
    expect(useDawStore.getState().chapterAddPending).toBe(false);
  });

  it("announces and reports another failure, clearing chapterAddPending", async () => {
    vi.mocked(api.addChapter).mockRejectedValue(new Error("locked"));
    const result = await execute("edit.addChapter", {}, { skipWhen: true });
    expect(result).toEqual({
      status: "disabled",
      reason: "locked",
      told: true,
    });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Add chapter failed: locked",
    );
    expect(useDawStore.getState().chapterAddPending).toBe(false);
  });

  it("does not select, announce or clear pending for a settled add whose project has since changed", async () => {
    useDawStore.setState({ selection: null, statusAnnouncement: "" });
    const pending = deferred<HistoryEntryId | null>();
    vi.mocked(api.addChapter).mockReturnValue(pending.promise);
    const run = execute("edit.addChapter", {}, { skipWhen: true });
    await vi.waitFor(() => expect(api.addChapter).toHaveBeenCalledOnce());

    useDawStore.getState().hydrate("/tmp/other.json", minimalProject());
    useDawStore.getState().setChapterAddPending(true);
    pending.resolve(null);
    expect((await run).status).toBe("ok");

    expect(useDawStore.getState().projectPath).toBe("/tmp/other.json");
    expect(useDawStore.getState().selection).toBeNull();
    expect(useDawStore.getState().statusAnnouncement).not.toContain("Added");
    expect(useDawStore.getState().chapterAddPending).toBe(true);
  });

  it("stays silent for a failed add whose project has since changed, still reporting it told", async () => {
    useDawStore.setState({ selection: null, statusAnnouncement: "" });
    const pending = deferred<HistoryEntryId | null>();
    vi.mocked(api.addChapter).mockReturnValue(pending.promise);
    const run = execute("edit.addChapter", {}, { skipWhen: true });
    await vi.waitFor(() => expect(api.addChapter).toHaveBeenCalledOnce());

    useDawStore.getState().hydrate("/tmp/other.json", minimalProject());
    useDawStore.getState().setChapterAddPending(true);
    pending.reject(new Error("locked"));

    expect(await run).toEqual({
      status: "disabled",
      reason: "locked",
      told: true,
    });
    const said = useDawStore.getState().statusAnnouncement;
    expect(said).not.toContain("Add chapter failed");
    expect(said).not.toContain("locked");
    expect(useDawStore.getState().chapterAddPending).toBe(true);
  });

  it("uses a trimmed explicit title at the requested time", async () => {
    vi.mocked(api.addChapter).mockResolvedValue(null);
    await execute(
      "edit.addChapter",
      { atTime: 7, title: "  Opening  " },
      { skipWhen: true },
    );
    expect(api.addChapter).toHaveBeenCalledExactlyOnceWith(
      "/tmp/p.json",
      7,
      "Opening",
    );
    expect(useDawStore.getState().selection).toEqual({
      kind: "chapter",
      id: "Opening",
      time: 7,
    });
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Added Opening at 0:07",
    );
  });

  describe("in Deliver", () => {
    beforeEach(() => {
      useDawStore.setState({ stage: "deliver" });
    });

    it("runs the stage's own Add when it is mounted and no args are given", async () => {
      const adder = vi.fn();
      const unmount = mountDeliverChapterAdd(adder);
      try {
        expect(
          await execute("edit.addChapter", {}, { skipWhen: true }),
        ).toEqual({ status: "ok" });
        expect(adder).toHaveBeenCalledOnce();
        expect(api.addChapter).not.toHaveBeenCalled();
      } finally {
        unmount();
      }
    });

    it("takes the command path for an explicit time", async () => {
      vi.mocked(api.addChapter).mockResolvedValue(null);
      const adder = vi.fn();
      const unmount = mountDeliverChapterAdd(adder);
      try {
        await execute("edit.addChapter", { atTime: 40 }, { skipWhen: true });
        expect(adder).not.toHaveBeenCalled();
        expect(api.addChapter).toHaveBeenCalledWith(
          "/tmp/p.json",
          40,
          "Chapter 1",
        );
      } finally {
        unmount();
      }
    });

    it("takes the command path when no stage Add is mounted", async () => {
      vi.mocked(api.addChapter).mockResolvedValue(null);
      useDawStore.getState().setPlayheadSec(3);
      await execute("edit.addChapter", {}, { skipWhen: true });
      expect(api.addChapter).toHaveBeenCalledWith(
        "/tmp/p.json",
        3,
        "Chapter 1",
      );
    });
  });
});
