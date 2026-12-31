import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { undoHistory } from "../api";
import { clearRegisteredCommands } from "../commands/execute";
import {
  _resetHistoryMovesForTests,
  registerHistoryCommands,
} from "../commands/history";
import { activateDocumentScope } from "../document/authorityState";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import type { HistoryEntryId } from "../types/project";
import { FeedbackToast } from "./FeedbackToast";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  undoHistory: vi.fn(async () => null),
}));

const entry = (id: string) => id as HistoryEntryId;

describe("FeedbackToast invalidated_run preservation", () => {
  afterEach(() => {
    vi.unstubAllGlobals();
    document.body.replaceChildren();
  });

  beforeEach(() => {
    vi.stubGlobal(
      "IntersectionObserver",
      class {
        callback: (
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
    clearRegisteredCommands();
    registerHistoryCommands();
    _resetHistoryMovesForTests();
    vi.mocked(undoHistory).mockReset();

    const project = minimalProject();
    useDawStore.setState({
      projectPath: "/tmp/ep",
      project: {
        ...project,
        history: {
          ...project.history,
          cursor: 1,
          head_id: entry("host-reorder"),
          can_undo: true,
        },
      },
      guestMode: null,
      shareCapabilities: [],
      feedbackToast: null,
      statusAnnouncement: "",
    });
  });

  it("keeps the Run again action toast when Toast Undo triggers an invalidated_run notice", async () => {
    const user = userEvent.setup();
    const rerun = vi.fn();
    const stopNotice =
      "Undid a change the running processing used, so it stopped. Run again to update it.";

    vi.mocked(undoHistory).mockImplementationOnce(async () => {
      useDawStore.getState().announceStatus(stopNotice, {
        action: { label: "Run again", run: rerun },
      });
      return entry("before-host-reorder");
    });

    render(<FeedbackToast />);
    act(() => {
      useDawStore
        .getState()
        .announceStatus("Removed Host", { undo: entry("host-reorder") });
    });

    activateDocumentScope("/tmp/ep");
    await user.click(screen.getByRole("button", { name: "Undo" }));

    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Undone: Removed Host",
    );
    expect(useDawStore.getState().feedbackToast?.message).toBe(stopNotice);
    expect(useDawStore.getState().feedbackToast?.action?.label).toBe(
      "Run again",
    );
    expect(screen.getByText(stopNotice)).toBeVisible();

    await user.click(screen.getByRole("button", { name: "Run again" }));
    expect(rerun).toHaveBeenCalledTimes(1);
  });
});
