import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { listGlossaryEntries } from "../../api";
import { execute } from "../../commands/execute";
import { setWordListApplying } from "../../commands/wordListApplying";
import { useDawStore } from "../../state/dawStore";
import { minimalProject } from "../../test/fixtures";
import { notifyWordListChanged } from "../../transcript/wordListChanged";
import { removeWordFromList } from "../../transcript/wordListOffer";
import type {
  GlossaryListEntryResponse,
  GlossaryListResponse,
} from "../../types/api.generated";
import type { HistoryEntryId } from "../../types/project";
import { sortWordRows, useWordList, WORD_LIST_REFETCH_MS } from "./useWordList";

vi.mock("../../api", async (original) => ({
  ...(await original<typeof import("../../api")>()),
  listGlossaryEntries: vi.fn(),
}));

vi.mock("../../commands/execute", () => ({ execute: vi.fn() }));

vi.mock("../../transcript/wordListOffer", () => ({
  removeWordFromList: vi.fn(),
}));

const list = vi.mocked(listGlossaryEntries);
const removeFromList = vi.mocked(removeWordFromList);
const applyToTranscript = vi.mocked(execute);

const row = (
  id: string,
  addedAt: string,
  over: Partial<GlossaryListEntryResponse> = {},
): GlossaryListEntryResponse => ({
  id,
  match: `heard ${id}`,
  replace: `Fixed ${id}`,
  match_type: "word",
  scope: "episode",
  added_at: addedAt,
  active: true,
  ...over,
});

const reply = (
  entries: GlossaryListEntryResponse[],
  limit = 200,
): GlossaryListResponse => ({ scope: "episode", entries, limit });

const A = row("a", "2026-01-01T00:00:00Z");
const B = row("b", "2026-01-02T00:00:00Z");
const C = row("c", "2026-01-03T00:00:00Z");

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (error: unknown) => void;
  const promise = new Promise<T>((ok, no) => {
    resolve = ok;
    reject = no;
  });
  return { promise, resolve, reject };
}

const ids = (rows: readonly GlossaryListEntryResponse[]) =>
  rows.map((one) => one.id);

beforeEach(() => {
  vi.clearAllMocks();
  list.mockResolvedValue(reply([A, B, C]));
  removeFromList.mockResolvedValue("removed");
  applyToTranscript.mockResolvedValue({ status: "ok" });
});

afterEach(() => vi.useRealTimers());

describe("sortWordRows", () => {
  it("puts the newest first and breaks a tie by the later stored position", () => {
    const same = "2026-01-05T00:00:00Z";
    const rows = [A, row("x", same), row("y", same), C];
    expect(ids(sortWordRows(rows))).toEqual(["y", "x", "c", "a"]);
  });
});

describe("useWordList loading", () => {
  it("starts loading, then shows the rows newest first with the limit", async () => {
    list.mockResolvedValue(reply([A, B, C], 50));
    const { result } = renderHook(() => useWordList("/p", 1, true));
    expect(result.current.state).toEqual({
      status: "loading",
      rows: [],
      limit: 200,
    });
    await waitFor(() => expect(result.current.state.status).toBe("ready"));
    expect(ids(result.current.state.rows)).toEqual(["c", "b", "a"]);
    expect(result.current.state.limit).toBe(50);
    expect(list).toHaveBeenCalledTimes(1);
    expect(list.mock.calls[0]?.[0]).toBe("/p");
  });

  it("sends no request when disabled", () => {
    const { result } = renderHook(() => useWordList("share:abc", 1, false));
    expect(list).not.toHaveBeenCalled();
    expect(result.current.state.status).toBe("loading");
  });

  it("fails, then loads again on retry", async () => {
    list.mockRejectedValueOnce(new Error("down"));
    const { result } = renderHook(() => useWordList("/p", 1, true));
    await waitFor(() => expect(result.current.state.status).toBe("failed"));
    act(() => result.current.retry());
    expect(result.current.state.status).toBe("loading");
    await waitFor(() => expect(result.current.state.status).toBe("ready"));
    expect(list).toHaveBeenCalledTimes(2);
  });

  it("drops a late reply after the project changed", async () => {
    const slow = deferred<GlossaryListResponse>();
    list.mockReturnValueOnce(slow.promise);
    list.mockResolvedValueOnce(reply([B]));
    const { result, rerender } = renderHook(
      ({ path }) => useWordList(path, 1, true),
      { initialProps: { path: "/one" } },
    );
    rerender({ path: "/two" });
    await waitFor(() => expect(ids(result.current.state.rows)).toEqual(["b"]));
    await act(async () => slow.resolve(reply([A])));
    expect(ids(result.current.state.rows)).toEqual(["b"]);
  });

  it("reloads when the project epoch moves and shows loading meanwhile", async () => {
    const { result, rerender } = renderHook(
      ({ epoch }) => useWordList("/p", epoch, true),
      { initialProps: { epoch: 1 } },
    );
    await waitFor(() => expect(result.current.state.status).toBe("ready"));
    const slow = deferred<GlossaryListResponse>();
    list.mockReturnValueOnce(slow.promise);
    rerender({ epoch: 2 });
    expect(result.current.state.status).toBe("loading");
    await act(async () => slow.resolve(reply([A])));
    expect(ids(result.current.state.rows)).toEqual(["a"]);
  });

  it("aborts the request on unmount and ignores its reply", async () => {
    const slow = deferred<GlossaryListResponse>();
    list.mockReturnValueOnce(slow.promise);
    const { unmount } = renderHook(() => useWordList("/p", 1, true));
    const signal = list.mock.calls[0]?.[1] as AbortSignal;
    expect(signal.aborted).toBe(false);
    unmount();
    expect(signal.aborted).toBe(true);
    await act(async () => slow.resolve(reply([A])));
  });
});

describe("useWordList remove", () => {
  async function ready() {
    const hook = renderHook(() => useWordList("/p", 1, true));
    await waitFor(() => expect(hook.result.current.state.status).toBe("ready"));
    return hook;
  }

  it("drops the row at once and keeps it gone after a removal", async () => {
    const { result } = await ready();
    const slow = deferred<"removed">();
    removeFromList.mockReturnValueOnce(slow.promise);
    act(() => result.current.remove(B));
    expect(ids(result.current.state.rows)).toEqual(["c", "a"]);
    expect(removeFromList).toHaveBeenCalledWith(
      { projectPath: "/p", projectEpoch: 1 },
      B,
      expect.objectContaining({ returnFocus: expect.any(Function) }),
    );
    await act(async () => slow.resolve("removed"));
    expect(ids(result.current.state.rows)).toEqual(["c", "a"]);
  });

  describe("Undo focus", () => {
    afterEach(() => {
      document.body.innerHTML = "";
    });

    const restore = async (markup: string) => {
      const { result, unmount } = await ready();
      document.body.innerHTML = markup;
      removeFromList.mockReturnValueOnce(Promise.resolve("removed"));
      act(() => result.current.remove(B));
      const options = removeFromList.mock.calls.at(-1)?.[2] as {
        returnFocus: () => HTMLElement | null;
      };
      return { options, result, unmount };
    };
    const back = () =>
      act(() => notifyWordListChanged("/p", { kind: "added", entry: B }));
    const input = '<input type="search">';
    const rowB =
      '<ul><li data-word-id="b"><button class="sys-wordlist-remove"></button></li></ul>';

    it("gives nothing while the word is still removed, even with a search input", async () => {
      const { options } = await restore(
        `<div data-word-list><h3 tabindex="-1"></h3>${input}</div>`,
      );
      expect(options.returnFocus()).toBeNull();
    });

    it("gives the row's Remove button once the word is back on screen", async () => {
      const { options } = await restore(
        `<div data-word-list><h3 tabindex="-1"></h3>${input}${rowB}</div>`,
      );
      back();
      expect(options.returnFocus()?.className).toBe("sys-wordlist-remove");
    });

    it("still gives the row's Remove button when the list remounts before Undo", async () => {
      const first = await restore(
        `<div data-word-list><h3 tabindex="-1"></h3>${input}${rowB}</div>`,
      );
      first.unmount();
      const second = renderHook(() => useWordList("/p", 1, true));
      await waitFor(() =>
        expect(second.result.current.state.status).toBe("ready"),
      );
      back();
      expect(first.options.returnFocus()?.className).toBe(
        "sys-wordlist-remove",
      );
    });

    it("gives the search input once the word is back but hidden", async () => {
      const { options } = await restore(
        `<div data-word-list><h3 tabindex="-1"></h3>${input}</div>`,
      );
      back();
      expect(options.returnFocus()?.tagName).toBe("INPUT");
    });

    it("gives the title once the word is back with no tools or row", async () => {
      const { options } = await restore(
        '<div data-word-list><h3 tabindex="-1"></h3></div>',
      );
      back();
      expect(options.returnFocus()?.tagName).toBe("H3");
    });
  });

  it("ignores a second remove of the same row", async () => {
    const { result } = await ready();
    removeFromList.mockReturnValue(new Promise(() => undefined));
    act(() => {
      result.current.remove(B);
      result.current.remove(B);
    });
    expect(removeFromList).toHaveBeenCalledTimes(1);
  });

  it("puts the row back in its sorted place when the removal fails", async () => {
    const { result } = await ready();
    removeFromList.mockResolvedValueOnce("failed");
    await act(async () => result.current.remove(B));
    expect(ids(result.current.state.rows)).toEqual(["c", "b", "a"]);
  });

  it("does not bring a removing row back when a refetch still lists it", async () => {
    const { result } = await ready();
    removeFromList.mockReturnValue(new Promise(() => undefined));
    act(() => result.current.remove(B));
    list.mockResolvedValue(reply([A, B, C]));
    act(() => notifyWordListChanged("/p", { kind: "removed", id: "zzz" }));
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
    await act(async () => undefined);
    expect(ids(result.current.state.rows)).toEqual(["c", "a"]);
  });

  it("keeps a removed row out of a stale reply that was already in flight", async () => {
    const { result } = await ready();
    const stale = deferred<GlossaryListResponse>();
    list.mockReturnValueOnce(stale.promise);
    list.mockResolvedValue(reply([A, C]));
    act(() => notifyWordListChanged("/p", { kind: "removed", id: "zzz" }));
    act(() => result.current.remove(B));
    act(() => notifyWordListChanged("/p", { kind: "removed", id: "b" }));
    await act(async () => stale.resolve(reply([A, B, C])));
    expect(ids(result.current.state.rows)).not.toContain("b");
  });
});

describe("useWordList freshness", () => {
  async function ready() {
    const hook = renderHook(() => useWordList("/p", 1, true));
    await waitFor(() => expect(hook.result.current.state.status).toBe("ready"));
    list.mockClear();
    return hook;
  }

  it("puts an added word at the top before any request returns, then asks once", async () => {
    const { result } = await ready();
    const fresh = row("n", "2026-02-01T00:00:00Z");
    const slow = deferred<GlossaryListResponse>();
    list.mockReturnValueOnce(slow.promise);
    act(() => {
      notifyWordListChanged("/p", {
        kind: "added",
        entry: {
          id: fresh.id,
          match: fresh.match,
          replace: fresh.replace,
          match_type: "word",
          scope: "episode",
          added_at: fresh.added_at,
        },
      });
    });
    expect(ids(result.current.state.rows)).toEqual(["n", "c", "b", "a"]);
    expect(list).toHaveBeenCalledTimes(1);
    await act(async () => slow.resolve(reply([A, B, C, fresh])));
    expect(ids(result.current.state.rows)).toEqual(["n", "c", "b", "a"]);
  });

  it("drops a removed word at once", async () => {
    const { result } = await ready();
    act(() => notifyWordListChanged("/p", { kind: "removed", id: "b" }));
    expect(ids(result.current.state.rows)).toEqual(["c", "a"]);
  });

  it("coalesces three events into at most two requests", async () => {
    await ready();
    const slow = deferred<GlossaryListResponse>();
    list.mockReturnValueOnce(slow.promise);
    act(() => {
      notifyWordListChanged("/p", { kind: "removed", id: "x" });
      notifyWordListChanged("/p", { kind: "removed", id: "y" });
      notifyWordListChanged("/p", { kind: "removed", id: "z" });
    });
    expect(list).toHaveBeenCalledTimes(1);
    await act(async () => slow.resolve(reply([A, B, C])));
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
    await act(async () => undefined);
    expect(list).toHaveBeenCalledTimes(2);
  });

  it("keeps the rows when a background refresh fails", async () => {
    const { result } = await ready();
    list.mockRejectedValueOnce(new Error("down"));
    act(() => notifyWordListChanged("/p", { kind: "removed", id: "x" }));
    await act(async () => undefined);
    expect(result.current.state.status).toBe("ready");
    expect(ids(result.current.state.rows)).toEqual(["c", "b", "a"]);
  });

  describe("a reply that was already in flight when a change event fired", () => {
    const entryOf = (one: GlossaryListEntryResponse) => ({
      id: one.id,
      match: one.match,
      replace: one.replace,
      match_type: "word" as const,
      scope: "episode" as const,
      added_at: one.added_at,
    });
    const removed = (id: string) =>
      act(() => notifyWordListChanged("/p", { kind: "removed", id }));
    const added = (one: GlossaryListEntryResponse) =>
      act(() =>
        notifyWordListChanged("/p", { kind: "added", entry: entryOf(one) }),
      );

    async function removedAndRefreshed(id: string, rest: (typeof A)[]) {
      list.mockResolvedValueOnce(reply(rest));
      removed(id);
      await act(async () => undefined);
    }

    function startInFlight() {
      const stale = deferred<GlossaryListResponse>();
      list.mockReturnValueOnce(stale.promise);
      list.mockReturnValue(new Promise(() => undefined));
      removed("unrelated");
      return stale;
    }

    it("keeps a restored row when the older reply lacks it", async () => {
      const { result } = await ready();
      await removedAndRefreshed("b", [A, C]);
      const stale = startInFlight();
      added(B);
      expect(ids(result.current.state.rows)).toContain("b");
      await act(async () => stale.resolve(reply([A, C])));
      expect(ids(result.current.state.rows)).toEqual(["c", "b", "a"]);
    });

    it("keeps a removed row out when the older reply still lists it", async () => {
      const { result } = await ready();
      const stale = startInFlight();
      removed("b");
      await act(async () => stale.resolve(reply([A, B, C])));
      expect(ids(result.current.state.rows)).toEqual(["c", "a"]);
    });

    it("still applies unrelated rows from the older reply", async () => {
      const { result } = await ready();
      const fresh = row("n", "2026-02-01T00:00:00Z");
      const stale = startInFlight();
      removed("b");
      await act(async () => stale.resolve(reply([A, B, C, fresh])));
      expect(ids(result.current.state.rows)).toEqual(["n", "c", "a"]);
    });

    it("lets a reply sent after the change win over it", async () => {
      const { result } = await ready();
      const first = deferred<GlossaryListResponse>();
      const second = deferred<GlossaryListResponse>();
      list.mockReturnValueOnce(first.promise);
      list.mockReturnValueOnce(second.promise);
      removed("unrelated");
      removed("b");
      await act(async () => first.resolve(reply([A, B, C])));
      expect(ids(result.current.state.rows)).toEqual(["c", "a"]);
      await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
      await act(async () => second.resolve(reply([A, B, C])));
      expect(ids(result.current.state.rows)).toEqual(["c", "b", "a"]);
    });

    it("follows the last change when a row is removed and then restored", async () => {
      const { result } = await ready();
      const stale = startInFlight();
      removed("b");
      added(B);
      await act(async () => stale.resolve(reply([A, C])));
      expect(ids(result.current.state.rows)).toEqual(["c", "b", "a"]);
    });

    it("follows the last change when a row is restored and then removed", async () => {
      const { result } = await ready();
      await removedAndRefreshed("b", [A, C]);
      const stale = startInFlight();
      added(B);
      removed("b");
      await act(async () => stale.resolve(reply([A, B, C])));
      expect(ids(result.current.state.rows)).toEqual(["c", "a"]);
    });

    it("shows a row again after its removal failed, even for an older reply", async () => {
      const { result } = await ready();
      const failing = deferred<"failed">();
      removeFromList.mockReturnValueOnce(failing.promise);
      const stale = startInFlight();
      act(() => result.current.remove(B));
      expect(ids(result.current.state.rows)).toEqual(["c", "a"]);
      await act(async () => failing.resolve("failed"));
      expect(ids(result.current.state.rows)).toEqual(["c", "b", "a"]);
      await act(async () => stale.resolve(reply([A, B, C])));
      expect(ids(result.current.state.rows)).toEqual(["c", "b", "a"]);
    });
  });

  it("stops listening after unmount", async () => {
    const hook = await ready();
    hook.unmount();
    notifyWordListChanged("/p", { kind: "removed", id: "x" });
    expect(list).not.toHaveBeenCalled();
  });
});

describe("useWordList focus and visibility", () => {
  async function ready() {
    vi.useFakeTimers({ toFake: ["Date"] });
    const hook = renderHook(() => useWordList("/p", 1, true));
    await waitFor(() => expect(hook.result.current.state.status).toBe("ready"));
    list.mockClear();
    return hook;
  }

  const setVisibility = (value: DocumentVisibilityState) =>
    Object.defineProperty(document, "visibilityState", {
      configurable: true,
      value,
    });

  afterEach(() => setVisibility("visible"));

  it("refetches on focus at most once per five seconds", async () => {
    await ready();
    act(() => {
      window.dispatchEvent(new Event("focus"));
    });
    expect(list).not.toHaveBeenCalled();
    vi.setSystemTime(Date.now() + WORD_LIST_REFETCH_MS);
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
    });
    expect(list).toHaveBeenCalledTimes(1);
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
    });
    expect(list).toHaveBeenCalledTimes(1);
  });

  it("refetches when the page becomes visible, not when it hides", async () => {
    await ready();
    vi.setSystemTime(Date.now() + WORD_LIST_REFETCH_MS);
    setVisibility("hidden");
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(list).not.toHaveBeenCalled();
    setVisibility("visible");
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(list).toHaveBeenCalledTimes(1);
    vi.setSystemTime(Date.now() + 1000);
    await act(async () => {
      document.dispatchEvent(new Event("visibilitychange"));
    });
    expect(list).toHaveBeenCalledTimes(1);
  });

  it("does not throttle an event refetch", async () => {
    await ready();
    await act(async () => {
      notifyWordListChanged("/p", { kind: "removed", id: "x" });
    });
    expect(list).toHaveBeenCalledTimes(1);
  });
});

describe("useWordList apply", () => {
  it("sends the apply command, reports applying, and loads the list again", async () => {
    const slow = deferred<{ status: "ok" }>();
    applyToTranscript.mockImplementationOnce(() => {
      setWordListApplying(true);
      return slow.promise.finally(() => setWordListApplying(false));
    });
    const { result } = renderHook(() => useWordList("/p", 1, true));
    await waitFor(() => expect(result.current.state.status).toBe("ready"));
    expect(list).toHaveBeenCalledTimes(1);
    act(() => {
      result.current.apply();
    });
    expect(result.current.applying).toBe(true);
    expect(applyToTranscript).toHaveBeenCalledTimes(1);
    expect(applyToTranscript.mock.calls[0]?.[0]).toBe(
      "transcript.applyWordList",
    );
    await act(async () => slow.resolve({ status: "ok" }));
    expect(result.current.applying).toBe(false);
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
  });

  it("reports applying and loads the list again when an apply the toast started finishes", async () => {
    const { result } = renderHook(() => useWordList("/p", 1, true));
    await waitFor(() => expect(result.current.state.status).toBe("ready"));
    expect(list).toHaveBeenCalledTimes(1);
    act(() => setWordListApplying(true));
    expect(result.current.applying).toBe(true);
    expect(applyToTranscript).not.toHaveBeenCalled();
    act(() => setWordListApplying(false));
    expect(result.current.applying).toBe(false);
    await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
  });
});

describe("useWordList and History", () => {
  it("loads the list again when History moves", async () => {
    const headIs = (head: string) =>
      act(() => {
        const project = minimalProject();
        useDawStore.setState({
          project: {
            ...project,
            history: { ...project.history, head_id: head as HistoryEntryId },
          },
        });
      });
    headIs("one");
    const { result } = renderHook(() => useWordList("/p", 1, true));
    await waitFor(() => expect(result.current.state.status).toBe("ready"));
    list.mockResolvedValue(reply([A]));

    headIs("two");

    await waitFor(() => expect(ids(result.current.state.rows)).toEqual(["a"]));
  });
});
