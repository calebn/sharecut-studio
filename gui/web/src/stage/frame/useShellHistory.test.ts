import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  createShellHistoryController,
  readShellHistoryState,
  SHELL_HISTORY_MARKER,
  stripShellHistoryMarker,
  useShellHistory,
} from "./useShellHistory";

function makeFakeWindow(initialState: unknown = null) {
  const stack: Array<{ state: unknown }> = [{ state: initialState }];
  let index = 0;

  const history = {
    get state() {
      return stack[index]?.state ?? null;
    },
    pushState: vi.fn((state: unknown) => {
      stack.splice(index + 1);
      stack.push({ state });
      index = stack.length - 1;
    }),
    replaceState: vi.fn((state: unknown) => {
      stack[index] = { state };
    }),
    back: vi.fn(() => {
      if (index > 0) index -= 1;
    }),
    go: vi.fn((delta: number) => {
      index = Math.max(0, Math.min(stack.length - 1, index + delta));
    }),
  } as unknown as Window["history"];

  return {
    history,
    currentIndex: () => index,
    stackLength: () => stack.length,
    at: (i: number) => stack[i]?.state ?? null,
  };
}

describe("readShellHistoryState and stripShellHistoryMarker", () => {
  it("validates deliver-page markers and preserves unrelated state fields", () => {
    expect(
      readShellHistoryState({
        keep: "yes",
        sharecut: SHELL_HISTORY_MARKER,
        output: "chapters",
        from: "edit",
        depth: 2,
      }),
    ).toEqual({
      sharecut: SHELL_HISTORY_MARKER,
      output: "chapters",
      from: "edit",
      depth: 2,
    });

    expect(
      readShellHistoryState({
        sharecut: SHELL_HISTORY_MARKER,
        output: "bogus",
      }),
    ).toBeNull();
    expect(
      stripShellHistoryMarker({
        keep: 1,
        sharecut: SHELL_HISTORY_MARKER,
        output: "episode",
        from: null,
        depth: 1,
      }),
    ).toEqual({ keep: 1 });
    expect(
      stripShellHistoryMarker({
        sharecut: SHELL_HISTORY_MARKER,
        output: "episode",
      }),
    ).toBeNull();
  });
});

describe("createShellHistoryController", () => {
  it("scrubs an orphaned deliver-page marker when landing mounts with no open page", () => {
    const win = makeFakeWindow({
      preserve: true,
      sharecut: SHELL_HISTORY_MARKER,
      output: "listen",
      from: null,
      depth: 1,
    });
    const controller = createShellHistoryController(win);
    controller.scrubOrphan(false);
    expect(win.history.replaceState).toHaveBeenCalledWith(
      { preserve: true },
      "",
    );
    expect(controller.pushedDepth()).toBe(0);
  });

  it("pushes, pops one level cleanly, and suppresses duplicate self-popstate notifications", () => {
    const win = makeFakeWindow(null);
    const controller = createShellHistoryController(win);
    const onNavigate = vi.fn();

    controller.pushPage("feed", null);
    expect(controller.pushedDepth()).toBe(1);
    expect(readShellHistoryState(win.history.state)).toMatchObject({
      output: "feed",
      depth: 1,
    });

    controller.pushSecondLevel("chapters", null);
    expect(controller.pushedDepth()).toBe(2);
    expect(win.stackLength()).toBe(3);

    expect(controller.backOne()).toBe(true);
    expect(controller.pushedDepth()).toBe(1);
    // Simulate async browser popstate delivering the entry backOne stepped to.
    controller.handlePopState(win.history.state, {
      active: true,
      page: { output: "feed", from: null, depth: 1 },
      onNavigate,
    });
    expect(onNavigate).not.toHaveBeenCalled();

    // Hardware Back from feed -> landing notifies onNavigate(null).
    win.history.back();
    controller.handlePopState(win.history.state, {
      active: true,
      page: { output: "feed", from: null, depth: 1 },
      onNavigate,
    });
    expect(onNavigate).toHaveBeenCalledExactlyOnceWith(null);
    expect(controller.pushedDepth()).toBe(0);
  });

  it("dismisses an open sheet/popover before leaving the page on hardware Back (4.8a)", () => {
    const win = makeFakeWindow(null);
    const controller = createShellHistoryController(win);
    const onNavigate = vi.fn();
    const onDismissOverlay = vi.fn();

    controller.pushPage("episode", null);
    win.history.back();
    controller.handlePopState(win.history.state, {
      active: true,
      page: { output: "episode", from: null, depth: 1 },
      hasOpenOverlay: () => true,
      onDismissOverlay,
      onNavigate,
    });

    expect(onDismissOverlay).toHaveBeenCalledOnce();
    expect(onNavigate).not.toHaveBeenCalled();
    expect(controller.pushedDepth()).toBe(1);
    expect(readShellHistoryState(win.history.state)?.output).toBe("episode");
  });

  it("consumes all pushed entries in one history.go(-n) call", () => {
    const win = makeFakeWindow(null);
    const controller = createShellHistoryController(win);
    const onNavigate = vi.fn();

    controller.pushPage("feed", null);
    controller.pushSecondLevel("chapters", null);
    controller.consumeAll();

    expect(win.history.go).toHaveBeenCalledWith(-2);
    expect(win.currentIndex()).toBe(0);
    expect(controller.pushedDepth()).toBe(0);
    controller.handlePopState(win.history.state, {
      active: true,
      page: null,
      onNavigate,
    });
    expect(onNavigate).not.toHaveBeenCalled();
  });

  it("queues replace and push operations until an in-flight popstate settles", () => {
    const win = makeFakeWindow(null);
    const controller = createShellHistoryController(win);
    const onNavigate = vi.fn();

    controller.pushPage("feed", null);
    controller.pushSecondLevel("chapters", null);
    // Navigating from depth-2 directly to another depth-1 output pops level 2 first, then replaces.
    controller.backAndReplace("episode", null);
    expect(win.history.back).toHaveBeenCalledOnce();
    expect(win.history.replaceState).not.toHaveBeenCalled();

    // When the back() popstate arrives at level 1, pendingOp replaces cleanly at depth 1.
    controller.handlePopState(win.history.state, {
      active: true,
      page: { output: "episode", from: null, depth: 1 },
      onNavigate,
    });
    expect(onNavigate).not.toHaveBeenCalled();
    expect(controller.pushedDepth()).toBe(1);
    expect(readShellHistoryState(win.history.state)).toMatchObject({
      output: "episode",
      depth: 1,
    });

    // If a new output pushes while consumeAll is in flight, push runs after popstate lands at [B].
    controller.consumeAll();
    controller.pushStack([
      { output: "feed", from: "edit" },
      { output: "chapters", from: "edit" },
    ]);
    controller.handlePopState(win.history.state, {
      active: true,
      page: { output: "chapters", from: "edit", depth: 2 },
      onNavigate,
    });
    expect(controller.pushedDepth()).toBe(2);
    expect(readShellHistoryState(win.history.state)).toMatchObject({
      output: "chapters",
      from: "edit",
      depth: 2,
    });
  });
});

describe("useShellHistory hook", () => {
  beforeEach(() => {
    window.history.replaceState(null, "", "/");
  });
  afterEach(() => {
    window.history.replaceState(null, "", "/");
    vi.restoreAllMocks();
  });

  it("syncs wide <-> narrow layout transitions without leaving orphan entries", () => {
    const onNavigate = vi.fn();
    const backSpy = vi
      .spyOn(window.history, "back")
      .mockImplementation(() => undefined);

    const { rerender } = renderHook(
      ({
        active,
        page,
      }: {
        active: boolean;
        page: { output: "clips"; from: null; depth: number } | null;
      }) =>
        useShellHistory({
          active,
          page,
          onNavigate,
        }),
      {
        initialProps: {
          active: false,
          page: { output: "clips" as const, from: null, depth: 1 },
        },
      },
    );

    // Wide -> narrow with a person-opened page pushes a marker entry.
    rerender({
      active: true,
      page: { output: "clips" as const, from: null, depth: 1 },
    });
    expect(readShellHistoryState(window.history.state)?.output).toBe("clips");

    // Narrow -> wide consumes the pushed entry cleanly.
    rerender({
      active: false,
      page: { output: "clips" as const, from: null, depth: 1 },
    });
    expect(backSpy).toHaveBeenCalledOnce();
    act(() => {
      window.dispatchEvent(new PopStateEvent("popstate", { state: null }));
    });
  });

  it("dispatches popstate navigation in the browser listener", () => {
    const onNavigate = vi.fn();
    renderHook(() =>
      useShellHistory({
        active: true,
        page: { output: "chapters", from: null, depth: 1 },
        onNavigate,
      }),
    );

    act(() => {
      window.dispatchEvent(new PopStateEvent("popstate", { state: null }));
    });
    expect(onNavigate).toHaveBeenCalledWith(null);
  });
});
