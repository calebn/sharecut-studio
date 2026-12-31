import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { commandLocks } from "../test/commandLocks";
import { ApiError } from "../utils/apiError";

const enqueueCommand = vi.fn();
const enqueueHostCommand = vi.fn();
const loadCommandQueue = vi.fn();
const settleGuestCommandOutcome = vi.fn();
const postGuestDocumentCommand = vi.fn();
const postHostDocumentCommand = vi.fn();
const settleHostCommandOutcome = vi.fn();

vi.mock("../document/applyDocumentUpdate", () => ({
  applyDocumentResult: vi.fn(),
  refreshDocumentDisplay: vi.fn(),
}));
vi.mock("../api/documentTransport", () => ({
  postHostDocumentCommand,
  postGuestDocumentCommand,
}));
vi.mock("./offlineQueue/requestDrainLazy", () => ({
  requestHostDrainLazy: vi.fn(),
  requestGuestDrainLazy: vi.fn(),
}));
vi.mock("./offlineQueue/offlineStore", () => ({
  loadHostCommandQueue: vi.fn().mockResolvedValue([]),
  loadCommandQueue,
  enqueueHostCommand,
  enqueueCommand,
  removeHostConflictsWhere: vi.fn(),
  removeConflictsWhere: vi.fn(),
  removeHostQueuedCommand: vi.fn(),
  removeQueuedCommand: vi.fn(),
  settleHostCommandOutcome,
  settleGuestCommandOutcome,
}));

const PUBLISHED =
  "This version is a published copy. Ask the host for the latest version to do that.";
const identity = { client_id: "c", command_id: "cmd-1", client_seq: 3 };

describe("a command refused because the link plays a published copy", () => {
  beforeEach(() => {
    Object.defineProperty(navigator, "locks", {
      configurable: true,
      value: commandLocks(),
    });
    sessionStorage.clear();
    vi.resetModules();
    vi.clearAllMocks();
    enqueueCommand.mockResolvedValue({
      persisted: true,
      hadPredecessor: false,
    });
    enqueueHostCommand.mockResolvedValue({
      persisted: true,
      hadPredecessor: false,
    });
    loadCommandQueue.mockResolvedValue([]);
    settleGuestCommandOutcome.mockResolvedValue(undefined);
    settleHostCommandOutcome.mockResolvedValue(undefined);
    refuse("frozen_review_view");
  });
  const refuse = (code: string) => {
    const refusal = {
      ok: false,
      status: 403,
      failure: new ApiError(PUBLISHED, code, 403),
    };
    postGuestDocumentCommand.mockResolvedValue(refusal);
    postHostDocumentCommand.mockResolvedValue(refusal);
  };
  const send = async (key: string) => {
    const { submitDocumentCommand } = await import("../api");
    await expect(
      submitDocumentCommand(key, "EditSelectedRange", { label: "x" }, identity),
    ).rejects.toMatchObject({ message: PUBLISHED });
  };
  afterEach(() => vi.unstubAllGlobals());

  it("files no Needs attention row for a share link and still throws the sentence", async () => {
    await send("share:tok");
    expect(settleGuestCommandOutcome).toHaveBeenCalledTimes(1);
    expect(settleGuestCommandOutcome).toHaveBeenCalledWith(
      "tok",
      "cmd-1",
      null,
      expect.any(Boolean),
    );
  });

  it("still files a row for another refusal code on the same share link", async () => {
    refuse("some_other_refusal");
    await send("share:tok");
    expect(settleGuestCommandOutcome).toHaveBeenCalledTimes(1);
    expect(settleGuestCommandOutcome.mock.calls[0]?.[2]).toMatchObject({
      kind: "refused",
      code: "some_other_refusal",
    });
  });

  it("never says that an Undo refused by a pause may have been applied", async () => {
    const { settleHistoryFailure } = await import("./commandQueuePolicy");
    const { guestQueueNamespace } = await import(
      "./offlineQueue/queueNamespace"
    );
    const { editHoldOf } = await import("../state/editHold");
    // The modules are reset for each test, so their error class is a fresh one.
    const { ApiError } = await import("../utils/apiError");
    const paused = new ApiError(
      "Live updates are paused.",
      "share_paused",
      409,
    );
    const command = {
      ...identity,
      type: "UndoHistory",
      payload: {},
      created_at: 1,
    };
    expect(
      await settleHistoryFailure(guestQueueNamespace("tok"), command, {
        ok: false,
        status: 409,
        failure: paused,
      }),
    ).toBe(paused);
    expect(settleGuestCommandOutcome).toHaveBeenCalledExactlyOnceWith(
      "tok",
      "cmd-1",
      null,
      true,
    );
    expect(editHoldOf("tok")).toBe("paused");
  });

  it("still files a row for the same code on the host", async () => {
    await send("/tmp/ep.project.json");
    expect(settleGuestCommandOutcome).not.toHaveBeenCalled();
    expect(settleHostCommandOutcome).toHaveBeenCalledTimes(1);
    expect(settleHostCommandOutcome.mock.calls[0]?.[2]).toMatchObject({
      code: "frozen_review_view",
    });
  });
});
