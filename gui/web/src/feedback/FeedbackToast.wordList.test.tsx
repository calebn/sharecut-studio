import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  addGlossaryEntry,
  listGlossaryEntries,
  removeGlossaryEntry,
} from "../api";
import { buildCommandContext } from "../commands/context";
import { clearRegisteredCommands, execute } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { _resetQueuedMovesForTests, queueMove } from "../commands/undoWait";
import { paletteCommands } from "../stage/dialogs/commandPaletteRows";
import { LearnedWordsHost } from "../stages/prepare/LearnedWordsHost";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import {
  ADD_LABEL,
  REMOVE_LABEL,
  UNDO_ADD_NAME,
  UNDO_REMOVE_NAME,
} from "../transcript/wordListOffer";
import type { HistoryEntryId } from "../types/project";
import { BUSY_REASON } from "../ui/disabledReason";
import { FeedbackToast } from "./FeedbackToast";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  undoHistory: vi.fn(async () => null),
  listGlossaryEntries: vi.fn(),
  removeGlossaryEntry: vi.fn(),
  addGlossaryEntry: vi.fn(),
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

  describe("keyboard focus through Add and Remove", () => {
    const gate = () => {
      let open: () => void = () => {};
      const wait = new Promise<void>((resolve) => {
        open = resolve;
      });
      return { wait, open };
    };

    function withWord() {
      const view = render(
        <>
          <button type="button">word</button>
          <FeedbackToast />
        </>,
      );
      const word = screen.getByRole("button", { name: "word" });
      word.focus();
      return { word, view };
    }

    const added = () =>
      useDawStore
        .getState()
        .announceStatus("Added “Wazzu” to this episode's word list", {
          returnFocus: () => screen.getByRole("button", { name: "word" }),
          reverse: {
            run: async () => true,
            done: "Removed “Wazzu” from the word list",
            undoAriaLabel: UNDO_ADD_NAME,
          },
        });

    it("keeps focus on the word while Add runs and after Added posts", async () => {
      const user = userEvent.setup();
      const { word } = withWord();
      const { wait, open } = gate();
      act(() => {
        useDawStore.getState().announceStatus("Text fixed: Wazzu", {
          undo: head,
          returnFocus: () => word,
          action: {
            label: ADD_LABEL,
            run: async () => {
              await wait;
              added();
            },
          },
        });
      });
      await execute("feedback.focusToast");
      expect(screen.getByRole("button", { name: ADD_LABEL })).toHaveFocus();
      await user.keyboard("{Enter}");
      expect(word).toHaveFocus();
      await act(async () => {
        open();
        await wait;
      });
      expect(
        screen.getByRole("button", { name: UNDO_ADD_NAME }),
      ).toBeInTheDocument();
      expect(word).toHaveFocus();
      await expectNoA11yViolations(document.body);
    });

    it("keeps focus on the word while Remove runs", async () => {
      const user = userEvent.setup();
      const { word } = withWord();
      const { wait, open } = gate();
      act(() => {
        useDawStore
          .getState()
          .announceStatus("Undid the fix. “Wazzu” stays in the word list", {
            action: {
              label: REMOVE_LABEL,
              run: async () => {
                await wait;
                useDawStore
                  .getState()
                  .announceStatus("Removed “Wazzu” from the word list", {
                    reverse: {
                      run: async () => true,
                      done: "Added “Wazzu” back to the word list",
                    },
                  });
              },
            },
          });
      });
      await execute("feedback.focusToast");
      await user.keyboard("{Enter}");
      expect(word).toHaveFocus();
      await act(async () => {
        open();
        await wait;
      });
      expect(screen.getByText(/^Removed/)).toBeInTheDocument();
      expect(word).toHaveFocus();
    });

    it("returns focus to the word after Undo on the Added toast", async () => {
      const user = userEvent.setup();
      const { word } = withWord();
      act(() => added());
      await execute("feedback.focusToast");
      expect(screen.getByRole("button", { name: UNDO_ADD_NAME })).toHaveFocus();
      await user.keyboard("{Enter}");
      await act(async () => {});
      expect(word).toHaveFocus();
    });
  });

  describe("Undo and Add guard each other", () => {
    afterEach(() => _resetQueuedMovesForTests());

    it("disables Undo while Add runs", async () => {
      const user = userEvent.setup();
      let open: () => void = () => {};
      offer(
        vi.fn(
          () =>
            new Promise<void>((resolve) => {
              open = resolve;
            }),
        ),
      );
      await user.click(screen.getByRole("button", { name: ADD_LABEL }));
      const undo = screen.getByRole("button", { name: "Undo" });
      expect(undo).toBeDisabled();
      expect(undo).toHaveAttribute("data-tip", BUSY_REASON);
      await act(async () => open());
    });

    it("disables Add while the fix's own Undo is queued", () => {
      offer();
      act(() => {
        queueMove("/tmp/ep", "undo", head);
      });
      const add = screen.getByRole("button", { name: ADD_LABEL });
      expect(add).toBeDisabled();
      expect(add).toHaveAttribute("data-tip", BUSY_REASON);
    });

    it("keeps Add live while a different step's Undo is queued", () => {
      offer();
      act(() => {
        queueMove("/tmp/ep", "undo", "other" as HistoryEntryId);
      });
      expect(screen.getByRole("button", { name: ADD_LABEL })).toBeEnabled();
    });
  });

  describe("Undo of a word list removal puts focus on the restored Remove", () => {
    const entry = (n: number) => ({
      id: `w${n}`,
      match: `heard ${n}`,
      replace: `Fixed ${n}`,
      match_type: "word" as const,
      scope: "episode" as const,
      added_at: `2026-01-${String(10 + n).padStart(2, "0")}T00:00:00Z`,
      active: true,
    });

    async function open(count: number) {
      const entries = Array.from({ length: count }, (_, at) => entry(at + 1));
      vi.mocked(listGlossaryEntries).mockResolvedValue({
        scope: "episode",
        limit: 200,
        entries,
      });
      vi.mocked(removeGlossaryEntry).mockResolvedValue({
        removed: true,
      } as Awaited<ReturnType<typeof removeGlossaryEntry>>);
      vi.mocked(addGlossaryEntry).mockImplementation(
        async (_path, heard) =>
          ({
            added: true,
            already: false,
            message: "",
            entry: entries.find((one) => one.match === heard)!,
          }) as Awaited<ReturnType<typeof addGlossaryEntry>>,
      );
      render(
        <>
          <LearnedWordsHost />
          <FeedbackToast />
        </>,
      );
      await screen.findAllByRole("button", { name: /^Remove “heard \d/ });
    }

    const removeOf = (n: number) =>
      screen.getByRole("button", {
        name: `Remove “heard ${n} → Fixed ${n}” from the word list`,
      });

    it.each([
      ["newest first", false, 8],
      ["A to Z", true, 1],
    ])(
      "restores focus to the row's Remove with 8 words, %s",
      async (_name, az, n) => {
        const user = userEvent.setup();
        await open(8);
        if (az)
          await user.selectOptions(
            screen.getByRole("combobox", { name: "Sort" }),
            "az",
          );
        await user.click(removeOf(n));
        const undo = await screen.findByRole("button", {
          name: UNDO_REMOVE_NAME,
        });
        await user.click(undo);
        const back = await screen.findByRole("button", {
          name: new RegExp(`^Remove “heard ${n} `),
        });
        expect(document.activeElement).toBe(back);
      },
    );

    it("restores focus to the row's Remove with 3 words", async () => {
      const user = userEvent.setup();
      await open(3);
      await user.click(removeOf(3));
      await user.click(
        await screen.findByRole("button", { name: UNDO_REMOVE_NAME }),
      );
      const back = await screen.findByRole("button", {
        name: /^Remove “heard 3/,
      });
      expect(document.activeElement).toBe(back);
    });
  });
});
