import { act, render, screen } from "@testing-library/react";
import { createElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FeedbackToast } from "../feedback/FeedbackToast";
import { paletteCommands } from "../stage/dialogs/commandPaletteRows";
import { useDawStore } from "../state/dawStore";
import { minimalProject, sampleTrack } from "../test/fixtures";
import type { HistoryEntryId } from "../types/project";
import { buildCommandContext, evaluateWhen } from "./context";
import { clearRegisteredCommands, execute } from "./execute";
import { registerDawCommands } from "./register";

const apiMocks = vi.hoisted(() => ({
  addChapter: vi.fn().mockResolvedValue(null),
  undoHistory: vi.fn().mockResolvedValue(undefined),
}));

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  addChapter: apiMocks.addChapter,
  undoHistory: apiMocks.undoHistory,
}));

describe("Deliver, Editor, and Toast commands", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    apiMocks.addChapter.mockClear();
    apiMocks.undoHistory.mockClear();
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        private callback: (
          entries: { isIntersecting: boolean; intersectionRatio: number }[],
        ) => void;
        constructor(
          callback: (
            entries: { isIntersecting: boolean; intersectionRatio: number }[],
          ) => void,
        ) {
          this.callback = callback;
        }
        observe() {
          this.callback([{ isIntersecting: true, intersectionRatio: 1 }]);
        }
        disconnect() {}
      },
    );
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    clearRegisteredCommands();
    useDawStore.setState({
      guestMode: null,
      guestExportGate: null,
      feedbackToast: null,
    });
  });

  it("opens deliver/episode/daw for export.dawSession", async () => {
    useDawStore
      .getState()
      .hydrate("/tmp/ep", minimalProject({ tracks: [sampleTrack()] }));
    useDawStore.setState({ stage: "edit" });
    expect(await execute("export.dawSession")).toEqual({ status: "ok" });
    expect(useDawStore.getState().stage).toBe("deliver");
    expect(useDawStore.getState().deliverView.open).toBe("episode");
    expect(useDawStore.getState().deliverView.expanded.daw).toBe(true);
    expect(useDawStore.getState().pendingDeliverItem).toMatchObject({
      output: "episode",
      item: "daw",
    });
  });

  it("allows Editor to run Shift+C and Mod+E when export can start, and blocks Mod+E when guest export is off", async () => {
    useDawStore
      .getState()
      .hydrate(
        "share:tok",
        minimalProject({ tracks: [sampleTrack()] }),
        "edit",
        ["edit"],
      );
    useDawStore.setState({ stage: "edit", guestMode: "edit" });

    expect(evaluateWhen("canEditChapters", buildCommandContext())).toEqual({
      ok: true,
    });
    expect(
      await execute("edit.addChapter", { atTime: 5, title: "Part 1" }),
    ).toEqual({
      status: "ok",
    });
    expect(apiMocks.addChapter).toHaveBeenCalledWith("share:tok", 5, "Part 1");

    expect(
      evaluateWhen("canExportDeliverables", buildCommandContext()),
    ).toEqual({ ok: true });
    expect(await execute("export.deliverables")).toEqual({ status: "ok" });
    expect(useDawStore.getState().stage).toBe("deliver");
    expect(useDawStore.getState().chrome.exportRequested).toBe(true);

    useDawStore.getState().setGuestExportGate({
      canStart: false,
      reason: "The host has not turned on exports from share links.",
    });
    expect(
      evaluateWhen("canExportDeliverables", buildCommandContext()),
    ).toEqual({
      ok: false,
      reason: "The host has not turned on exports from share links.",
    });
    expect(await execute("export.deliverables")).toEqual({
      status: "disabled",
      reason: "The host has not turned on exports from share links.",
    });
  });

  it("focuses the newest toast on F8 and exposes Undo: <toast> in the Palette", async () => {
    useDawStore
      .getState()
      .hydrate("/tmp/ep", minimalProject({ tracks: [sampleTrack()] }));
    render(createElement(FeedbackToast));

    act(() => {
      useDawStore.getState().announceStatus("Removed Chapter 1", {
        undo: "entry-1" as HistoryEntryId,
      });
    });

    expect(await execute("feedback.focusToast")).toEqual({ status: "ok" });
    expect(screen.getByRole("button", { name: "Undo" })).toHaveFocus();

    const rows = paletteCommands(buildCommandContext());
    expect(rows[0]).toMatchObject({
      id: "feedback.undoToast",
      label: "Undo: Removed Chapter 1",
    });
  });
});
