import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { commandLocks } from "../test/commandLocks";
import { ApiError } from "../utils/apiError";

const settleHostCommandOutcome = vi.fn();
const settleGuestCommandOutcome = vi.fn();
const postHostDocumentCommand = vi.fn();
const postGuestDocumentCommand = vi.fn();
const requestHostDrainLazy = vi.fn();
const requestGuestDrainLazy = vi.fn();

vi.mock("../document/applyDocumentUpdate", () => ({
  applyDocumentResult: vi.fn(),
  refreshDocumentDisplay: vi.fn(),
}));
vi.mock("../api/documentTransport", () => ({
  postHostDocumentCommand,
  postGuestDocumentCommand,
}));
vi.mock("./offlineQueue/requestDrainLazy", () => ({
  requestHostDrainLazy,
  requestGuestDrainLazy,
}));
vi.mock("./offlineQueue/offlineStore", () => ({
  loadHostCommandQueue: vi.fn().mockResolvedValue([]),
  loadCommandQueue: vi.fn().mockResolvedValue([]),
  enqueueHostCommand: vi
    .fn()
    .mockResolvedValue({ persisted: true, hadPredecessor: false }),
  enqueueCommand: vi
    .fn()
    .mockResolvedValue({ persisted: true, hadPredecessor: false }),
  markHostRoomToneWait: vi.fn(),
  markGuestRoomToneWait: vi.fn(),
  removeHostConflictsWhere: vi.fn(),
  removeConflictsWhere: vi.fn(),
  removeHostQueuedCommand: vi.fn(),
  removeQueuedCommand: vi.fn(),
  settleHostCommandOutcome,
  settleGuestCommandOutcome,
}));

const measuring = {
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

describe.each([
  { side: "host", path: "/tmp/episode.sharecut" },
  { side: "guest", path: "share:tok" },
])("an approval waiting for room tone on the $side", ({ side, path }) => {
  const host = side === "host";
  const settle = host ? settleHostCommandOutcome : settleGuestCommandOutcome;
  const post = host ? postHostDocumentCommand : postGuestDocumentCommand;
  const drain = host ? requestHostDrainLazy : requestGuestDrainLazy;

  beforeEach(() => {
    Object.defineProperty(navigator, "locks", {
      configurable: true,
      value: commandLocks(),
    });
    sessionStorage.clear();
    vi.resetModules();
    vi.clearAllMocks();
    vi.useFakeTimers();
    settle.mockResolvedValue(undefined);
    post.mockResolvedValue(measuring);
  });
  afterEach(() => vi.useRealTimers());

  it("stays queued with no outcome and retries after Retry-After", async () => {
    const { submitDocumentCommand } = await import("../api");
    await expect(
      submitDocumentCommand(path, "ApproveEdits", { ids: ["f1"] }),
    ).resolves.toMatchObject({ queued: true });
    expect(settle.mock.calls.map((c) => c[2])).toEqual([null]);
    expect(settle.mock.calls[0]?.[3]).toBe(false);
    await vi.advanceTimersByTimeAsync(1_999);
    expect(drain).not.toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(1);
    expect(drain).toHaveBeenCalledOnce();
  });

  it("asks for a quick refusal and hands back the landing", async () => {
    const { submitDocumentCommand } = await import("../api");
    const identity = { client_id: "c", command_id: "cmd-1", client_seq: 3 };
    const first = await submitDocumentCommand(
      path,
      "ApproveEdits",
      { ids: ["f1"] },
      identity,
    );
    expect(post.mock.calls[0]?.at(-1)).toBe(true);
    post.mockResolvedValue({ ok: true, data: { history_head_id: "h1" } });
    await submitDocumentCommand(
      path,
      "ApproveEdits",
      { ids: ["f1"] },
      { ...identity, replaying: true },
    );
    await expect(first.landing).resolves.toMatchObject({
      history_head_id: "h1",
    });
  });
});
