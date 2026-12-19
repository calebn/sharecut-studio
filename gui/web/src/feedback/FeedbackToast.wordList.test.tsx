import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { buildCommandContext } from "../commands/context";
import { clearRegisteredCommands, execute } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { paletteCommands } from "../stage/dialogs/commandPaletteRows";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import {
  ADD_LABEL,
  REMOVE_LABEL,
  UNDO_ADD_NAME,
} from "../transcript/wordListOffer";
import type { HistoryEntryId } from "../types/project";
import { FeedbackToast } from "./FeedbackToast";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  undoHistory: vi.fn(async () => null),
}));

const head = "entry-1" as HistoryEntryId;

function buttonNames() {
  return screen.getAllByRole("button").map((b) => b.textContent);
}

describe("FeedbackToast word list states", () => {
  beforeEach(() => {
    clearRegisteredCommands();
    registerDawCommands();
    useDawStore
      .getState()
      .hydrate("/tmp/ep", minimalProject({ tracks: [sampleTrack()] }));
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
    document.body.replaceChildren();
  });

  function offer(run = vi.fn()) {
    render(<FeedbackToast />);
    act(() => {
      useDawStore.getState().announceStatus("Text fixed: Wazzu", {
        undo: head,
        action: { label: ADD_LABEL, run },
      });
    });
    return run;
  }

  it("lists Add, Undo and Dismiss in that order and passes axe", async () => {
    offer();
    expect(buttonNames()).toEqual([ADD_LABEL, "Undo", "Dismiss"]);
    await expectNoA11yViolations(document.body);
  });

  it("moves F8 to Add and runs it once on Enter", async () => {
    const user = userEvent.setup();
    const run = offer();
    expect(await execute("feedback.focusToast")).toEqual({ status: "ok" });
    expect(screen.getByRole("button", { name: ADD_LABEL })).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(run).toHaveBeenCalledTimes(1);
  });

  it("names the Added toast Undo for the word list and lists it in Commands", async () => {
    render(<FeedbackToast />);
    act(() => {
      useDawStore
        .getState()
        .announceStatus("Added “Wazzu” to this episode's word list", {
          reverse: {
            run: async () => true,
            done: "Removed “Wazzu” from the word list",
            undoAriaLabel: UNDO_ADD_NAME,
          },
        });
    });
    expect(
      screen.getByRole("button", { name: UNDO_ADD_NAME }),
    ).toHaveTextContent("Undo");
    expect(buttonNames()).toEqual(["Undo", "Dismiss"]);
    const rows = paletteCommands(buildCommandContext());
    expect(rows[0]).toMatchObject({
      id: "feedback.undoToast",
      label: "Undo: Added “Wazzu” to this episode's word list",
    });
    await expectNoA11yViolations(document.body);
  });

  it("shows Remove from word list before Dismiss and passes axe", async () => {
    render(<FeedbackToast />);
    act(() => {
      useDawStore
        .getState()
        .announceStatus("Undid the fix. “Wazzu” stays in the word list", {
          action: { label: REMOVE_LABEL, run: vi.fn() },
        });
    });
    expect(buttonNames()).toEqual([REMOVE_LABEL, "Dismiss"]);
    await expectNoA11yViolations(document.body);
  });
});
