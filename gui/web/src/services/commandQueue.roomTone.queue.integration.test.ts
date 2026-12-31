import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { commandLocks } from "../test/commandLocks";
import { filed, rows } from "../test/roomToneQueue";
import { ApiError } from "../utils/apiError";

const post = vi.fn();
vi.mock("../document/applyDocumentUpdate", () => ({
  applyDocumentResult: vi.fn(),
  refreshDocumentDisplay: vi.fn(),
  recoverDocument: vi.fn(),
}));
vi.mock("../api/documentTransport", () => ({
  postHostDocumentCommand: post,
  postGuestDocumentCommand: post,
}));
vi.mock("./offlineQueue/offlineStore", async (importOriginal) => ({
  ...(await importOriginal<typeof import("./offlineQueue/offlineStore")>()),
  ...(await import("../test/roomToneQueue")).roomToneStore,
}));

const measuring = {
  ok: false,
  status: 503,
  failure: new ApiError("m", "room_tone_measuring", 503, null, null, 2),
};

describe.each([
  { side: "host", path: "/tmp/episode.sharecut" },
  { side: "guest", path: "share:tok" },
])("the queue is what waits on the $side", ({ side, path: base }) => {
  let path = base;
  let run = 0;
  beforeEach(() => {
    // Retry timers are kept per project, so each test gets its own.
    run += 1;
    path = `${base}-${run}`;
    Object.defineProperty(navigator, "locks", {
      configurable: true,
      value: commandLocks(),
    });
    rows.length = 0;
    filed.length = 0;
    sessionStorage.clear();
    vi.useFakeTimers();
    post.mockReset().mockResolvedValue(measuring);
  });
  afterEach(() => vi.useRealTimers());

  const approve = async (id: string) => {
    const { submitDocumentCommand } = await import("../api");
    return (await submitDocumentCommand(path, "ApproveEdits", {
      ids: [id],
    })) as { landing?: Promise<unknown> };
  };

  it("resolves the landing when another tab sends the approval", async () => {
    const first = await approve("f1");
    const landed = vi.fn();
    void first.landing?.then(landed);
    rows.length = 0;
    await vi.advanceTimersByTimeAsync(2_000);
    await vi.dynamicImportSettled();
    await vi.advanceTimersByTimeAsync(0);
    expect(landed).toHaveBeenCalledWith(null);
  });

  it("does not announce a duplicate retry after another tab won the approval", async () => {
    const first = await approve("f1");
    post.mockResolvedValue({
      ok: true,
      data: { idempotent: true, review_result: { count: 1 } },
    });
    const drain = await import("./offlineQueue/drainOfflineQueue");
    await (side === "host"
      ? drain.requestHostDrain(path)
      : drain.requestGuestDrain(path.slice("share:".length)));
    await expect(first.landing).resolves.toBeNull();
    expect(rows).toHaveLength(0);
  });

  it("waits with every approval queued behind the head", async () => {
    await approve("f1");
    const second = await approve("f2");
    expect(second.landing).toBeDefined();
    const { roomToneWaitingIds } = await import(
      "./offlineQueue/offlineStoreTypes"
    );
    expect(roomToneWaitingIds(rows)).toEqual({
      waitingEditIds: ["f1", "f2"],
      waitingCommandIds: rows.map((row) => row.command_id),
    });
  });

  it.each([
    {
      name: "a full disk",
      fail: () =>
        post.mockResolvedValue({
          ok: false,
          status: 507,
          failure: new ApiError("Disk full.", "disk_full", 507),
        }),
    },
    {
      name: "no connection",
      fail: () => post.mockRejectedValue(new TypeError("Failed to fetch")),
    },
  ])("stops waiting and files $name on a resend", async ({ fail }) => {
    await approve("f1");
    await approve("f2");
    fail();
    const drain = await import("./offlineQueue/drainOfflineQueue");
    await (side === "host"
      ? drain.requestHostDrain(path)
      : drain.requestGuestDrain(path.slice("share:".length)));
    expect(filed).toMatchObject([
      { kind: "unknown", recovery: "retry-same-command" },
    ]);
    expect(rows).toHaveLength(2);
    const { roomToneWaitingIds } = await import(
      "./offlineQueue/offlineStoreTypes"
    );
    expect(roomToneWaitingIds(rows)).toEqual({
      waitingEditIds: [],
      waitingCommandIds: [],
    });
    const sent = post.mock.calls.length;
    await vi.advanceTimersByTimeAsync(10_000);
    await vi.dynamicImportSettled();
    expect(post).toHaveBeenCalledTimes(sent);
  });

  it.runIf(side === "guest")(
    "keeps the landing while the host pauses the link",
    async () => {
      const first = await approve("f1");
      const landed = vi.fn();
      void first.landing?.then(landed);
      post.mockResolvedValue({
        ok: false,
        status: 403,
        failure: new ApiError("m", "share_paused", 403),
      });
      const drain = await import("./offlineQueue/drainOfflineQueue");
      await drain.requestGuestDrain(path.slice("share:".length));
      expect(post).toHaveBeenCalledTimes(2);
      expect(landed).not.toHaveBeenCalled();
      expect(rows).toHaveLength(1);
    },
  );
});
