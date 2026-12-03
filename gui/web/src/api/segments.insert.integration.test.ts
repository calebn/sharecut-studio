import { afterEach, beforeEach, expect, it, vi } from "vitest";
import { commandLocks } from "../test/commandLocks";

vi.mock("../services/offlineQueue/offlineStore", () => ({
  enqueueHostCommand: async () => ({ persisted: true, hadPredecessor: false }),
  removeHostQueuedCommand: async () => undefined,
  removeHostQueuedCommands: async () => undefined,
  loadHostCommandQueue: async () => [],
  settleHostCommandOutcome: vi.fn().mockResolvedValue(undefined),
}));
vi.mock("../document/applyDocumentUpdate", () => ({
  applyDocumentResult: vi.fn(),
  applyDocumentSnapshot: vi.fn(),
  refreshDocumentDisplay: vi.fn(),
  redisplayDrafts: vi.fn(),
}));
vi.mock("../services/offlineQueue/requestDrainLazy", () => ({
  requestHostDrainLazy: vi.fn(),
  requestGuestDrainLazy: vi.fn(),
}));

beforeEach(() => {
  vi.resetModules();
  sessionStorage.clear();
  Object.defineProperty(navigator, "locks", {
    configurable: true,
    value: commandLocks(),
  });
});
afterEach(() => vi.unstubAllGlobals());

it.each([
  [
    "segment_hash_mismatch",
    "The audio changed.",
    expect.objectContaining({ code: "segment_hash_mismatch" }),
  ],
  ["segment_timeline_changed", "The dry run token changed.", null],
])(
  "keeps the %s code and settles only the card's stale refusal inline",
  async (code, detail, outcome) => {
    const path = "/tmp/insert-refusal.sharecut";
    const { useDawStore } = await import("../state/dawStore");
    const { minimalProject } = await import("../test/fixtures");
    const { settleHostCommandOutcome } = await import(
      "../services/offlineQueue/offlineStore"
    );
    vi.mocked(settleHostCommandOutcome).mockClear();
    useDawStore.setState({ projectPath: path, project: minimalProject() });
    const fetcher = vi.fn(
      async (_input: RequestInfo | URL, _init?: RequestInit) =>
        new Response(JSON.stringify({ detail }), {
          status: 400,
          headers: { "X-Sharecut-Error-Code": code },
        }),
    );
    vi.stubGlobal("fetch", fetcher);
    const { insertSegment, segmentInsertRefusal } = await import("./segments");
    const payload = {
      segment_id: "warm-intro-1",
      at: "end",
      version: 1,
      expected_revision: "tl-old",
    } as const;
    const caught = await insertSegment(path, payload, {
      refusalInline: "segment_timeline_changed",
    }).catch((error: unknown) => error);
    expect(segmentInsertRefusal(caught)).toBe(code);
    expect(settleHostCommandOutcome).toHaveBeenCalledWith(
      path,
      expect.any(String),
      outcome,
      true,
    );
    const sent = fetcher.mock.calls[0]?.[1]?.body;
    expect(typeof sent).toBe("string");
    const body = JSON.parse(sent as string);
    expect(body).toMatchObject({
      type: "InsertSegment",
      payload,
    });
  },
);
