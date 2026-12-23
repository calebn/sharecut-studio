import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { minimalProject } from "../../test/fixtures";
import type { HistoryEntryId, TrackView } from "../../types/project";

const load = vi.hoisted(() => vi.fn());
vi.mock("../../api", async (orig) => ({
  ...(await orig<object>()),
  loadProjectTopology: load,
}));

const tracks = ["a", "b"].map((id) => ({
  id,
  label: id,
  role: "dialogue",
})) as unknown as TrackView[];
const project = (head: string, dialogue: number) => ({
  ...minimalProject(),
  tracks: tracks.slice(0, dialogue),
  history: { ...minimalProject().history, head_id: head as HistoryEntryId },
});
const report = {
  schema: "track_topology.v1",
  window: { clock: "timeline", start: 0, end: 1, truncated: false },
  pairs: [],
  findings: [
    {
      kind: "duplicate",
      track_id: "a",
      peer_id: "b",
      message: "same",
      actions: [],
      preview: { track_id: "a", clips: [] },
    },
  ],
  summary: { pair_count: 1, finding_count: 1 },
};

let sent: {
  path: string;
  answer: (r: unknown) => void;
  fail: () => void;
}[];
let useProjectTopology: typeof import("./useProjectTopology").useProjectTopology;
let hydrate: (path: string, head: string, dialogue?: number) => void;

describe("useProjectTopology", () => {
  beforeEach(async () => {
    sent = [];
    load.mockReset();
    load.mockImplementation(
      (path: string, { signal }: { signal: AbortSignal }) =>
        new Promise((answer, reject) => {
          const fail = () => reject(new Error("x"));
          signal.addEventListener("abort", fail);
          sent.push({ path, answer, fail });
        }),
    );
    vi.resetModules();
    ({ useProjectTopology } = await import("./useProjectTopology"));
    const { useDawStore } = await import("../../state/dawStore");
    hydrate = (path, head, dialogue = 2) =>
      act(() => useDawStore.getState().hydrate(path, project(head, dialogue)));
    hydrate("/tmp/p", "h1");
  });

  it("sends one request for six visits and shows its cards on the next", async () => {
    for (let i = 0; i < 6; i++)
      renderHook(() => useProjectTopology()).unmount();
    expect(sent).toHaveLength(1);
    await act(async () => sent[0]!.answer(report));
    const { result } = renderHook(() => useProjectTopology());
    expect(result.current).toHaveLength(1);
    expect(sent).toHaveLength(1);
  });

  it("asks once more after the answer when edits arrive meanwhile", async () => {
    const { result } = renderHook(() => useProjectTopology());
    for (const head of ["h2", "h3", "h4"]) hydrate("/tmp/p", head);
    expect(sent).toHaveLength(1);
    await act(async () => sent[0]!.answer(report));
    expect(sent).toHaveLength(2);
    expect(result.current).toHaveLength(1);
    await act(async () => sent[1]!.answer({ ...report, findings: [] }));
    expect(result.current).toHaveLength(0);
    expect(sent).toHaveLength(2);
  });

  it("asks again on the next visit after a failure, and not before", async () => {
    const first = renderHook(() => useProjectTopology());
    await act(async () => sent[0]!.fail());
    expect(sent).toHaveLength(1);
    first.unmount();
    const next = renderHook(() => useProjectTopology());
    expect(sent).toHaveLength(2);
    await act(async () => sent[1]!.answer(report));
    expect(next.result.current).toHaveLength(1);
  });

  it("never shows one project's cards in another", async () => {
    const { result } = renderHook(() => useProjectTopology());
    await act(async () => sent[0]!.answer(report));
    hydrate("/tmp/q", "h1");
    expect(result.current).toHaveLength(0);
    hydrate("/tmp/p", "h1");
    await act(async () => sent[1]!.answer(report));
    expect(result.current).toHaveLength(0);
    expect(sent.map((s) => s.path)).toEqual(["/tmp/p", "/tmp/q", "/tmp/p"]);
    await act(async () => sent[2]!.answer(report));
    expect(result.current).toHaveLength(1);
  });

  it("asks again when the project changed under a request, even if undone", async () => {
    const { result } = renderHook(() => useProjectTopology());
    hydrate("/tmp/p", "h2");
    hydrate("/tmp/p", "h1");
    await act(async () => sent[0]!.answer(report));
    expect(sent).toHaveLength(2);
    await act(async () => sent[1]!.answer({ ...report, findings: [] }));
    expect(result.current).toHaveLength(0);
    expect(sent).toHaveLength(2);
  });

  it("leaves an edit made after Prepare closed for the next visit", async () => {
    const first = renderHook(() => useProjectTopology());
    hydrate("/tmp/p", "h2");
    first.unmount();
    hydrate("/tmp/p", "h3");
    await act(async () => sent[0]!.answer(report));
    expect(sent).toHaveLength(1);
    hydrate("/tmp/p", "h1");
    renderHook(() => useProjectTopology());
    expect(sent).toHaveLength(2);
  });

  it("asks nothing more once the open project has one speaker", async () => {
    const { result } = renderHook(() => useProjectTopology());
    hydrate("/tmp/p", "h2");
    hydrate("/tmp/q", "h1", 1);
    await act(async () => sent[0]!.answer(report));
    expect(sent).toHaveLength(1);
    expect(result.current).toHaveLength(0);
  });

  it("gives up on a request that never answers", async () => {
    vi.useFakeTimers();
    try {
      renderHook(() => useProjectTopology());
      hydrate("/tmp/q", "h1");
      expect(sent).toHaveLength(1);
      await act(() => vi.advanceTimersByTimeAsync(600_000));
      expect(sent.map((s) => s.path)).toEqual(["/tmp/p", "/tmp/q"]);
    } finally {
      vi.useRealTimers();
    }
  });
});
