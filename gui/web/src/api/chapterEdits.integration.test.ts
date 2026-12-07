import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { commandLocks } from "../test/commandLocks";
import { ApiError } from "../utils/apiError";

const enqueueHostCommand = vi.fn();
const loadHostCommandQueue = vi.fn();
const settleHostCommandOutcome = vi.fn();
const postHostDocumentCommand = vi.fn();

vi.mock("../document/applyDocumentUpdate", () => ({
  applyDocumentResult: vi.fn(),
  refreshDocumentDisplay: vi.fn(),
}));
vi.mock("./documentTransport", () => ({
  postHostDocumentCommand,
  postGuestDocumentCommand: vi.fn(),
}));
vi.mock("../services/offlineQueue/requestDrainLazy", () => ({
  requestHostDrainLazy: vi.fn(),
  requestGuestDrainLazy: vi.fn(),
}));
vi.mock("../services/offlineQueue/offlineStore", () => ({
  loadHostCommandQueue,
  loadCommandQueue: vi.fn(),
  enqueueHostCommand,
  enqueueCommand: vi.fn(),
  removeHostConflictsWhere: vi.fn(),
  removeConflictsWhere: vi.fn(),
  removeHostQueuedCommand: vi.fn(),
  removeQueuedCommand: vi.fn(),
  settleHostCommandOutcome,
  settleGuestCommandOutcome: vi.fn(),
}));

const PATH = "/tmp/episode.sharecut";

function refuse(message: string, code: string) {
  postHostDocumentCommand.mockResolvedValue({
    ok: false,
    status: 400,
    failure: new ApiError(message, code, 400),
  });
}

function filed() {
  return settleHostCommandOutcome.mock.calls[0]?.[2] ?? null;
}

describe("a live chapter refusal is answered where it was made", () => {
  beforeEach(() => {
    Object.defineProperty(navigator, "locks", {
      configurable: true,
      value: commandLocks(),
    });
    sessionStorage.clear();
    vi.resetModules();
    vi.clearAllMocks();
    enqueueHostCommand.mockResolvedValue({
      persisted: true,
      hadPredecessor: false,
    });
    loadHostCommandQueue.mockResolvedValue([]);
    settleHostCommandOutcome.mockResolvedValue(undefined);
  });
  afterEach(() => vi.unstubAllGlobals());

  it.each([
    ["Intro already starts at 0:12", "chapter_time_taken"],
    ["A chapter needs a title", "chapter_title_required"],
  ])(
    "addChapter files no Needs attention row for %s",
    async (message, code) => {
      refuse(message, code);
      const { addChapter } = await import("../api");
      await expect(addChapter(PATH, 12.4, "New")).rejects.toMatchObject({
        code,
        message,
      });
      expect(settleHostCommandOutcome).toHaveBeenCalledTimes(1);
      expect(filed()).toBeNull();
    },
  );

  it.each([
    ["Intro already starts at 0:12", "chapter_time_taken"],
    ["A chapter needs a title. Kept A", "chapter_title_required"],
  ])(
    "updateChapter files no Needs attention row for %s",
    async (message, code) => {
      refuse(message, code);
      const { updateChapter } = await import("../api");
      await expect(
        updateChapter(PATH, 2, "A", 12.4, "A"),
      ).rejects.toMatchObject({ code, message });
      expect(filed()).toBeNull();
    },
  );

  it("still files any other refusal of a chapter send", async () => {
    refuse("No chapter is titled A", "chapter_not_found");
    const { updateChapter } = await import("../api");
    await expect(updateChapter(PATH, 2, "A", 30, "A")).rejects.toBeTruthy();
    expect(filed()).toMatchObject({
      kind: "refused",
      code: "chapter_not_found",
    });
  });

  it("files a chapter refusal when the send was an offline replay", async () => {
    refuse("Intro already starts at 0:12", "chapter_time_taken");
    const { submitDocumentCommand } = await import("../api");
    await expect(
      submitDocumentCommand(
        PATH,
        "AddChapter",
        { time: 12.4, title: "New" },
        {
          refusalInline: ["chapter_time_taken", "chapter_title_required"],
          client_id: "c",
          command_id: "cmd-1",
          client_seq: 3,
          replaying: true,
        },
      ),
    ).rejects.toMatchObject({ code: "chapter_time_taken" });
    expect(filed()).toMatchObject({
      kind: "refused",
      reason: "Intro already starts at 0:12",
      code: "chapter_time_taken",
    });
  });
});
