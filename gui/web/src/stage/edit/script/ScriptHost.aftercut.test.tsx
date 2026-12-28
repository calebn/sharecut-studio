import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../../../api/documentEdits";
import { clearRegisteredCommands, execute } from "../../../commands/execute";
import { registerDawCommands } from "../../../commands/register";
import { FeedbackToast } from "../../../feedback/FeedbackToast";
import { useDawKeymapListener } from "../../../keymap/listener";
import { batchDawWrites, useDawStore } from "../../../state/dawStore";
import { resetFeedbackRepeatForTests } from "../../../state/uiSlice";
import { first } from "../../../test/at";
import { deferred } from "../../../test/deferred";
import { COMMENTER_CAPABILITIES, clipRow } from "../../../test/fixtures";
import {
  scriptUtterance,
  scriptWord,
  seedScript,
} from "../../../test/scriptHostKit";
import { bubble, withTooltips } from "../../../test/tooltip";
import type { EditBoundaryView, HistoryEntryId } from "../../../types/project";
import { closeOverlay, noteMenuOpen, openOverlay } from "../../../ui/modalGate";
import { registerAfterCutNav } from "./afterCutNav";
import { resetQueuedCutsForTests } from "./cutHits";
import { registerCutToast } from "./cutToast";
import { ScriptHost } from "./ScriptHost";

vi.mock("../../../api/documentEdits", async (orig) => ({
  ...(await orig<typeof import("../../../api/documentEdits")>()),
  submitDocumentCommand: vi.fn(),
}));
vi.mock("../../../commands/seek", () => ({ seekTransport: vi.fn() }));

const head = (id: string) => id as HistoryEntryId;

const knows = () => [
  scriptUtterance("host", "Maya", [
    scriptWord("you", 0, 10),
    scriptWord("know", 1, 10.5),
    scriptWord("so", 2, 11),
    scriptWord("you", 3, 12),
    scriptWord("know", 4, 12.5),
    scriptWord("and", 5, 13),
    scriptWord("you", 6, 14),
    scriptWord("know", 7, 14.5),
  ]),
];

const clips = () => ({
  clip_count: 1,
  tracks: {
    host: [
      clipRow({
        id: "host-clip",
        track_id: "host",
        source_end: 200,
        timeline_end: 200,
      }),
    ],
  },
});

function Harness() {
  useDawKeymapListener();
  return (
    <>
      <ScriptHost />
      <FeedbackToast />
    </>
  );
}

const state = () => useDawStore.getState();
const range = (start: number, end: number) => ({
  kind: "transcriptRange" as const,
  trackId: "host",
  sourceId: null,
  startWordIndex: start,
  endWordIndex: end,
});
const selected = () => {
  const s = state().selection;
  return s?.kind === "transcriptRange"
    ? [s.startWordIndex, s.endWordIndex]
    : null;
};

function cutAway(upTo: readonly number[], newHead: string) {
  const { project } = state();
  useDawStore.setState({
    project: {
      ...project!,
      history: {
        ...project!.history!,
        head_id: head(newHead),
        edit_head_id: head(newHead),
      },
      transcript: {
        utterances: project!.transcript!.utterances.map((u) => ({
          ...u,
          words: u.words!.map((w) =>
            upTo.includes(w.word_index!)
              ? {
                  ...w,
                  mappable: false,
                  timeline_start: null,
                  timeline_end: null,
                }
              : w,
          ),
        })),
      },
    },
  });
}

function hydrating(loading: boolean) {
  const { project } = state();
  useDawStore.setState({
    project: {
      ...project!,
      meta: {
        ...project!.meta,
        hydration: { transcript_words: !loading },
      },
    },
  });
}

async function startCut(start = 0, end = 1) {
  const user = userEvent.setup();
  render(<Harness />);
  await user.click(
    await screen
      .findByRole("button", { name: "you", hidden: true })
      .catch(() => first(screen.getAllByRole("button", { name: "you" }))),
  );
  act(() => state().setSelection(range(start, end), null));
  await user.keyboard("{Backspace}");
  await waitFor(() => {
    expect(state().rangeBusy).toBe(false);
    expect(state().afterCut).not.toBeNull();
  });
  return user;
}

function tab(init: KeyboardEventInit = {}) {
  const event = new KeyboardEvent("keydown", {
    key: "Tab",
    bubbles: true,
    cancelable: true,
    ...init,
  });
  act(() => {
    (document.activeElement ?? document.body).dispatchEvent(event);
  });
  return event;
}

function stubObserver() {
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
}

beforeEach(() => {
  stubObserver();
  vi.resetAllMocks();
  clearRegisteredCommands();
  registerDawCommands();
  registerCutToast();
  registerAfterCutNav();
  resetQueuedCutsForTests();
  resetFeedbackRepeatForTests();
  seedScript({ utterances: knows(), project: { clips: clips() } });
  useDawStore.setState({
    stage: "edit",
    projectEpoch: 1,
    rangeBusy: false,
    shellBreakpoint: "desktop",
    feedbackToast: null,
    afterCut: null,
    scriptCollapsed: false,
    editSurface: "text",
  });
  let cuts = 0;
  vi.mocked(submitDocumentCommand).mockImplementation(async () => ({
    type: "Applied",
    history_head_id: head(`h${++cuts}`),
  }));
});

afterEach(() => {
  vi.unstubAllGlobals();
});

withTooltips();

describe("Tab after a words cut", () => {
  it("steps through the other occurrences and ends when none are left", async () => {
    const user = await startCut();
    expect(state().feedbackToast?.message).toContain("2 more");
    expect(state().afterCut?.focused).toBe(true);
    cutAway([0, 1], "h1");
    act(() => state().openStage("edit", { sheet: "history" }));
    expect(tab().defaultPrevented).toBe(true);
    expect(selected()).toEqual([3, 4]);
    expect(state().statusAnnouncement).toBe('"you know", 1 of 2');
    await waitFor(() =>
      expect(document.activeElement).toHaveTextContent("you"),
    );
    expect(document.activeElement?.closest(".sys-script-body")).not.toBeNull();
    await user.keyboard("{Backspace}");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(2));
    cutAway([0, 1, 3, 4], "h2");
    expect(tab().defaultPrevented).toBe(true);
    expect(selected()).toEqual([6, 7]);
    await user.keyboard("{Backspace}");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(3));
    cutAway([0, 1, 3, 4, 6, 7], "h3");
    expect(tab().defaultPrevented).toBe(false);
  });

  it("holds Tab while the cut's refresh has not landed and picks once it has", async () => {
    await startCut();
    cutAway([0, 1], "h1");
    hydrating(true);
    await act(async () => {});
    expect(document.activeElement).toBe(document.body);
    expect(tab().defaultPrevented).toBe(true);
    expect(selected()).toBeNull();
    expect(state().afterCut).not.toBeNull();
    hydrating(false);
    await waitFor(() => expect(selected()).toEqual([3, 4]));
    await waitFor(() =>
      expect(document.activeElement).toHaveTextContent("you"),
    );
    expect(document.activeElement?.closest(".sys-script-body")).not.toBeNull();
  });

  it("leaves Tab native while the refresh is pending when focus is on another control", async () => {
    await startCut();
    cutAway([0, 1], "h1");
    hydrating(true);
    await act(async () => {});
    screen.getByRole("button", { name: "Undo" }).focus();
    expect(tab().defaultPrevented).toBe(false);
    screen.getByRole("button", { name: "Cut all" }).focus();
    expect(tab().defaultPrevented).toBe(false);
    expect(state().afterCut).not.toBeNull();
  });

  describe("when the refresh never lands", () => {
    beforeEach(() => {
      vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout", "Date"] });
    });
    afterEach(() => {
      vi.useRealTimers();
    });

    it("hands Tab back and clears the chain after the cap", async () => {
      await act(async () => {
        render(<Harness />);
      });
      act(() => {
        screen.getAllByRole("button", { name: "you" })[0]!.click();
        state().setSelection(range(0, 1), null);
      });
      act(() => {
        document.body.dispatchEvent(
          new KeyboardEvent("keydown", {
            key: "Backspace",
            bubbles: true,
            cancelable: true,
          }),
        );
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      expect(state().afterCut).not.toBeNull();
      cutAway([0, 1], "h1");
      hydrating(true);
      expect(tab().defaultPrevented).toBe(true);
      expect(tab().defaultPrevented).toBe(true);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_001);
      });
      expect(state().afterCut).toBeNull();
      expect(vi.getTimerCount()).toBe(0);
      expect(selected()).toBeNull();
      expect(tab().defaultPrevented).toBe(false);
    });

    it("stops holding after the cap even if the chain is still set", async () => {
      await act(async () => {
        render(<Harness />);
      });
      act(() => {
        screen.getAllByRole("button", { name: "you" })[0]!.click();
        state().setSelection(range(0, 1), null);
      });
      act(() => {
        document.body.dispatchEvent(
          new KeyboardEvent("keydown", {
            key: "Backspace",
            bubbles: true,
            cancelable: true,
          }),
        );
      });
      await act(async () => {
        await vi.advanceTimersByTimeAsync(0);
      });
      cutAway([0, 1], "h1");
      hydrating(true);
      await act(async () => {
        await vi.advanceTimersByTimeAsync(10_001);
      });
      expect(tab().defaultPrevented).toBe(false);
    });
  });

  it("does not pick once focus has moved to another control while Tab waited", async () => {
    await startCut();
    cutAway([0, 1], "h1");
    hydrating(true);
    await act(async () => {});
    expect(tab().defaultPrevented).toBe(true);
    screen.getByRole("button", { name: "Undo" }).focus();
    hydrating(false);
    await act(async () => {});
    expect(selected()).toBeNull();
    expect(document.activeElement).toHaveTextContent("Undo");
  });

  it("ends the chain on the first Escape after Tab picked a word", async () => {
    const user = await startCut();
    cutAway([0, 1], "h1");
    expect(tab().defaultPrevented).toBe(true);
    await waitFor(() =>
      expect(
        document.activeElement?.closest(".sys-script-body"),
      ).not.toBeNull(),
    );
    await user.keyboard("{Escape}");
    expect(selected()).toBeNull();
    expect(state().afterCut).toBeNull();
    expect(tab().defaultPrevented).toBe(false);
  });

  it("closes an unselected seam tooltip and ends the chain on one Escape", async () => {
    const user = await startCut();
    act(() => {
      cutAway([0, 1], "h1");
      const { project } = state();
      const cut = project!.transcript!.utterances[0]!.words!.slice(0, 2);
      useDawStore.setState({
        project: {
          ...project!,
          edit_boundaries: [
            {
              id: "cut-join",
              track_id: "host",
              left_clip_id: "left",
              right_clip_id: "right",
              timeline_join_sec: 10,
              has_cutaway: true,
              cutaway_source_start: 10,
              cutaway_source_end: 11,
              cutaway_word_ids: cut.map((word) => ({
                track_id: "host",
                source_id: null,
                word_index: word.word_index,
                text: word.text,
                start: word.start,
                end: word.end,
              })),
            } as EditBoundaryView,
          ],
        },
      });
    });
    const seam = await screen.findByRole("button", {
      name: /^Cut, .* removed$/,
    });
    seam.focus();
    await user.hover(seam);
    await waitFor(() => expect(bubble()).toHaveTextContent("you know"));
    expect(state().selection).toBeNull();
    expect(state().afterCut).not.toBeNull();

    await user.keyboard("{Escape}");
    expect(bubble()).toBeNull();
    expect(state().afterCut).toBeNull();
    expect(seam).toHaveFocus();
    expect(tab().defaultPrevented).toBe(false);
  });

  it("drops a held Tab when another key ends the chain before the refresh lands", async () => {
    const user = await startCut();
    cutAway([0, 1], "h1");
    hydrating(true);
    await act(async () => {});
    expect(tab().defaultPrevented).toBe(true);
    await user.keyboard("x");
    hydrating(false);
    await act(async () => {});
    expect(selected()).toBeNull();
    expect(state().afterCut).toBeNull();
  });

  it("keeps the selection and uses native Tab after leaving and re-entering Edit", async () => {
    await startCut();
    cutAway([0, 1], "h1");
    expect(tab().defaultPrevented).toBe(true);
    expect(selected()).toEqual([3, 4]);

    act(() => {
      state().openStage("review");
      state().openStage("edit");
    });
    await waitFor(() =>
      expect(document.activeElement).toHaveTextContent("you"),
    );
    expect(tab().defaultPrevented).toBe(false);
    expect(selected()).toEqual([3, 4]);
    expect(state().project?.history?.head_id).toBe(head("h1"));
  });

  it("finishes a delayed cut without starting a chain after a stage round trip", async () => {
    const reply = deferred<Awaited<ReturnType<typeof submitDocumentCommand>>>();
    vi.mocked(submitDocumentCommand).mockReturnValueOnce(reply.promise);
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getAllByRole("button", { name: "you" })[0]!);
    act(() => state().setSelection(range(0, 1), null));
    await user.keyboard("{Backspace}");
    expect(submitDocumentCommand).toHaveBeenCalledTimes(1);

    act(() => {
      state().openStage("review");
      state().openStage("edit");
    });
    expect(selected()).toEqual([0, 1]);
    await act(async () => {
      reply.resolve({ type: "Applied", history_head_id: head("h1") });
    });
    cutAway([0, 1], "h1");
    expect(state().feedbackToast?.message).toContain("2 more");
    expect(screen.getByRole("button", { name: "Undo" })).toBeEnabled();
    expect(selected()).toBeNull();
    await act(async () => {});
    const nextWord = screen.getAllByRole("button", { name: "you" })[0]!;
    nextWord.focus();
    expect(nextWord).toHaveFocus();
    expect(tab().defaultPrevented).toBe(false);
    expect(selected()).toBeNull();
  });

  it("settles a held Tab when leaving Edit while the transcript still loads", async () => {
    await startCut();
    cutAway([0, 1], "h1");
    hydrating(true);
    await act(async () => {});
    const settled = vi.fn();
    const tab = execute("edit.nextOccurrence").then(settled);
    try {
      expect(settled).not.toHaveBeenCalled();
      await act(async () => {
        state().openStage("review");
        state().openStage("edit");
      });
      expect(settled).toHaveBeenCalledExactlyOnceWith(
        expect.objectContaining({ status: "disabled" }),
      );
      expect(selected()).toBeNull();
    } finally {
      hydrating(false);
      await act(async () => {
        await tab;
      });
    }
  });

  it("leaves Tab native while the refresh is pending when the cut did not start in the Script", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(first(screen.getAllByRole("button", { name: "you" })));
    act(() => state().setSelection(range(0, 1), null));
    act(() => (document.activeElement as HTMLElement | null)?.blur());
    expect(document.activeElement).toBe(document.body);
    fireEvent.keyDown(document.body, { key: "Backspace" });
    await waitFor(() => expect(state().afterCut).not.toBeNull());
    expect(state().afterCut?.focused).toBe(false);
    cutAway([0, 1], "h1");
    hydrating(true);
    await act(async () => {});
    expect(tab().defaultPrevented).toBe(false);
  });

  it("does not select the words just cut before the project absorbs the cut", async () => {
    await startCut();
    tab();
    expect(selected()).toEqual([3, 4]);
  });

  it("goes back with Shift+Tab and wraps past the first", async () => {
    await startCut(3, 4);
    cutAway([3, 4], "h1");
    expect(tab({ shiftKey: true }).defaultPrevented).toBe(true);
    expect(selected()).toEqual([0, 1]);
    expect(tab({ shiftKey: true }).defaultPrevented).toBe(true);
    expect(selected()).toEqual([6, 7]);
  });

  it("lets Tab leave once it would come back to where it started", async () => {
    await startCut();
    cutAway([0, 1], "h1");
    expect(tab().defaultPrevented).toBe(true);
    expect(tab().defaultPrevented).toBe(true);
    expect(selected()).toEqual([6, 7]);
    expect(tab().defaultPrevented).toBe(false);
    expect(selected()).toEqual([6, 7]);
    expect(tab({ shiftKey: true }).defaultPrevented).toBe(true);
    expect(selected()).toEqual([3, 4]);
  });

  describe("ends", () => {
    it.each([
      ["undo", () => cutAway([], "h0")],
      ["another edit", () => cutAway([2], "h9")],
      [
        "an undo back to the head before the cut",
        () => {
          const { project } = state();
          useDawStore.setState({
            project: {
              ...project!,
              history: {
                ...project!.history!,
                head_id: head("root"),
                edit_head_id: head("root"),
                can_redo: true,
              },
            },
          });
        },
      ],
      [
        "a click on a word",
        async () => {
          await userEvent.click(
            first(screen.getAllByRole("button", { name: "and" })),
          );
        },
      ],
      [
        "a changed selection",
        () => act(() => state().setSelection(range(2, 2), null)),
      ],
      ["a new project epoch", () => useDawStore.setState({ projectEpoch: 2 })],
      ["leaving Edit", () => useDawStore.setState({ stage: "mix" as never })],
    ])("%s", async (_name, end) => {
      await startCut();
      cutAway([0, 1], "h1");
      await Promise.resolve(end());
      await act(async () => {});
      document.querySelector<HTMLElement>(".sys-script-word")?.focus();
      expect(tab().defaultPrevented).toBe(false);
    });

    it.each([
      [
        "the phone layout",
        () => useDawStore.setState({ shellBreakpoint: "phone" }),
      ],
      [
        "a suggest-only session",
        () =>
          useDawStore.setState({
            shareCapabilities: COMMENTER_CAPABILITIES,
            projectPath: "share:tok",
            guestMode: "comment",
          }),
      ],
    ])("is left native on %s", async (_name, change) => {
      await startCut();
      cutAway([0, 1], "h1");
      document.querySelector<HTMLElement>(".sys-script-word")?.focus();
      act(() => {
        change();
      });
      expect(tab().defaultPrevented).toBe(false);
    });

    it.each([
      ["another source", { ...range(3, 4), sourceId: "s2" }],
      ["more words", range(3, 5)],
    ])("a Tab-picked selection moved to %s", async (_name, moved) => {
      await startCut();
      cutAway([0, 1], "h1");
      expect(tab().defaultPrevented).toBe(true);
      expect(selected()).toEqual([3, 4]);
      act(() => state().setSelection(moved, null));
      expect(tab().defaultPrevented).toBe(false);
    });

    it.each([
      ["Escape", "{Escape}"],
      ["a letter", "x"],
    ])("%s", async (_name, keys) => {
      const user = await startCut();
      cutAway([0, 1], "h1");
      await user.keyboard(keys);
      expect(state().afterCut).toBeNull();
      expect(tab().defaultPrevented).toBe(false);
    });

    it.each([
      ["Delete", { key: "Delete" }],
      ["Control", { key: "Control", ctrlKey: true }],
      ["Alt", { key: "Alt", altKey: true }],
      ["Meta", { key: "Meta", metaKey: true }],
      ["CapsLock", { key: "CapsLock" }],
      ["Shift+Space", { key: " ", shiftKey: true }],
    ])("keeps the chain across %s", async (_name, init) => {
      await startCut();
      cutAway([0, 1], "h1");
      act(() => {
        document.body.dispatchEvent(
          new KeyboardEvent("keydown", {
            ...init,
            bubbles: true,
            cancelable: true,
          }),
        );
      });
      expect(state().afterCut).not.toBeNull();
    });

    it("keeps the chain across a bare Shift press", async () => {
      const user = await startCut();
      cutAway([0, 1], "h1");
      await user.keyboard("{Shift>}");
      expect(state().afterCut).not.toBeNull();
      await user.keyboard("{/Shift}");
    });
  });

  it("keeps Tab native on a toast button or the Find button", async () => {
    await startCut();
    cutAway([0, 1], "h1");
    screen.getByRole("button", { name: "Find in transcript" }).focus();
    expect(tab().defaultPrevented).toBe(false);
    screen.getByRole("button", { name: "Cut all" }).focus();
    expect(tab().defaultPrevented).toBe(false);
    expect(selected()).toBeNull();
  });

  it("keeps focus in the Script body after the cut", async () => {
    await startCut();
    cutAway([0, 1], "h1");
    await waitFor(() =>
      expect(
        document.activeElement?.closest(".sys-script-body"),
      ).not.toBeNull(),
    );
    expect(tab().defaultPrevented).toBe(true);
  });

  it("keeps focus in the Script body after a cut of a Tab-selected occurrence", async () => {
    const user = await startCut();
    cutAway([0, 1], "h1");
    await waitFor(() =>
      expect(
        document.activeElement?.closest(".sys-script-body"),
      ).not.toBeNull(),
    );
    expect(tab().defaultPrevented).toBe(true);
    await waitFor(() =>
      expect(document.activeElement).toHaveTextContent("you"),
    );
    const stale = document.querySelector<HTMLElement>(
      ".sys-script-body .sys-seam-hit, .sys-script-body button:not(.sys-script-word)",
    );
    expect(stale).not.toBeNull();
    stale!.dispatchEvent(new FocusEvent("focusout", { bubbles: true }));
    await act(async () => {});
    await user.keyboard("{Backspace}");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(2));
    const { project } = state();
    useDawStore.setState({
      project: {
        ...project!,
        history: {
          ...project!.history!,
          head_id: head("h2"),
          edit_head_id: head("h2"),
        },
        transcript: {
          utterances: project!.transcript!.utterances.map((u) => ({
            ...u,
            words: u.words!.filter(
              (w) => ![0, 1, 3, 4].includes(w.word_index!),
            ),
          })),
        },
      },
    });
    await act(async () => {});
    await waitFor(() =>
      expect(
        document.activeElement?.closest(".sys-script-body"),
      ).not.toBeNull(),
    );
    expect(tab().defaultPrevented).toBe(true);
    expect(selected()).toEqual([6, 7]);
  });

  it("puts focus on the word it picks", async () => {
    await startCut();
    cutAway([0, 1], "h1");
    const pill = document.createElement("button");
    pill.className = "sys-seam-hit";
    document.querySelector(".sys-script-body")!.append(pill);
    pill.focus();
    expect(tab().defaultPrevented).toBe(true);
    await waitFor(() =>
      expect(document.activeElement).toHaveAttribute("data-selected"),
    );
    pill.remove();
  });

  it("is left native while a menu holds the keyboard", async () => {
    await startCut();
    cutAway([0, 1], "h1");
    await waitFor(() =>
      expect(
        document.activeElement?.closest(".sys-script-body"),
      ).not.toBeNull(),
    );
    act(() => noteMenuOpen(true));
    try {
      expect(tab().defaultPrevented).toBe(false);
      expect(state().afterCut).not.toBeNull();
    } finally {
      act(() => noteMenuOpen(false));
    }
    expect(tab().defaultPrevented).toBe(true);
  });

  it("is left native while a modal holds the keyboard", async () => {
    await startCut();
    cutAway([0, 1], "h1");
    await waitFor(() =>
      expect(
        document.activeElement?.closest(".sys-script-body"),
      ).not.toBeNull(),
    );
    const layer = openOverlay(true);
    try {
      expect(tab().defaultPrevented).toBe(false);
      expect(state().afterCut).not.toBeNull();
    } finally {
      closeOverlay(layer);
    }
    expect(tab().defaultPrevented).toBe(true);
  });

  it("is left native on a button in the Script that is not a word", async () => {
    await startCut();
    cutAway([0, 1], "h1");
    const other = document.createElement("button");
    document.querySelector(".sys-script-body")!.append(other);
    other.focus();
    expect(tab().defaultPrevented).toBe(false);
    expect(selected()).toBeNull();
    other.remove();
  });

  it("keeps Tab ours on a seam pill in the Script", async () => {
    await startCut();
    cutAway([0, 1], "h1");
    const pill = document.createElement("button");
    pill.className = "sys-seam-hit";
    document.querySelector(".sys-script-body")!.append(pill);
    pill.focus();
    expect(tab().defaultPrevented).toBe(true);
    expect(selected()).not.toBeNull();
    pill.remove();
  });

  it("carries earlier cuts across a chain so Tab never comes back to them", async () => {
    const user = await startCut();
    expect(tab().defaultPrevented).toBe(true);
    expect(selected()).toEqual([3, 4]);
    await user.keyboard("{Backspace}");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(selected()).toBeNull());
    expect(tab().defaultPrevented).toBe(true);
    expect(selected()).toEqual([6, 7]);
    expect(tab().defaultPrevented).toBe(false);
    expect(selected()).toEqual([6, 7]);
  });

  it("holds Tab while a later cut is in flight and picks once its reply lands", async () => {
    const user = await startCut();
    expect(tab().defaultPrevented).toBe(true);
    let release: () => void = () => {};
    vi.mocked(submitDocumentCommand).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          release = () =>
            resolve({ type: "Applied", history_head_id: head("h2") });
        }),
    );
    await user.keyboard("{Backspace}");
    await waitFor(() => expect(state().rangeBusy).toBe(true));
    expect(tab().defaultPrevented).toBe(true);
    expect(selected()).toEqual([3, 4]);
    cutAway([0, 1, 3, 4], "h2");
    await act(async () => release());
    await waitFor(() => expect(selected()).toEqual([6, 7]));
  });

  it("gives a pending chained cut a fresh Tab hold that expires after ten seconds", async () => {
    const user = await startCut();
    cutAway([0, 1], "h1");
    expect(tab().defaultPrevented).toBe(true);
    expect(selected()).toEqual([3, 4]);

    const reply = deferred<Awaited<ReturnType<typeof submitDocumentCommand>>>();
    vi.mocked(submitDocumentCommand).mockReturnValueOnce(reply.promise);
    const startedAt = state().afterCut!.holdUntil - 1_000;
    const now = vi.spyOn(Date, "now").mockReturnValue(startedAt);
    try {
      await user.keyboard("{Backspace}");
      await waitFor(() => expect(state().rangeBusy).toBe(true));
      now.mockReturnValue(startedAt + 9_999);
      expect(tab().defaultPrevented).toBe(true);
      now.mockReturnValue(startedAt + 10_000);
      expect(state().rangeBusy).toBe(true);
      expect(tab().defaultPrevented).toBe(false);
    } finally {
      now.mockRestore();
      cutAway([0, 1, 3, 4], "h2");
      await act(async () =>
        reply.resolve({ type: "Applied", history_head_id: head("h2") }),
      );
    }
  });

  async function chainToLastOccurrence() {
    const user = await startCut();
    cutAway([0, 1], "h1");
    tab();
    await user.keyboard("{Backspace}");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(2));
    cutAway([0, 1, 3, 4], "h2");
    tab();
    expect(selected()).toEqual([6, 7]);
    return user;
  }

  it("lets Tab through natively while the last occurrence's cut is in flight", async () => {
    const user = await chainToLastOccurrence();
    let release: () => void = () => {};
    vi.mocked(submitDocumentCommand).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          release = () =>
            resolve({ type: "Applied", history_head_id: head("h3") });
        }),
    );
    await user.keyboard("{Backspace}");
    await waitFor(() => expect(state().rangeBusy).toBe(true));
    expect(tab().defaultPrevented).toBe(false);
    cutAway([0, 1, 3, 4, 6, 7], "h3");
    await act(async () => release());
    await waitFor(() => expect(state().rangeBusy).toBe(false));
    expect(state().afterCut).toBeNull();
    expect(tab().defaultPrevented).toBe(false);
  });

  it("keeps the chain when the last occurrence's cut fails", async () => {
    const user = await chainToLastOccurrence();
    vi.mocked(submitDocumentCommand).mockRejectedValueOnce(new Error("down"));
    await user.keyboard("{Backspace}");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(3));
    await waitFor(() => expect(state().rangeBusy).toBe(false));
    expect(state().afterCut).not.toBeNull();
    expect(selected()).toEqual([6, 7]);
  });

  it.each(["applied", "refused"] as const)(
    "holds the first repeated Cut's Tab until the request is %s",
    async (outcome) => {
      const user = userEvent.setup();
      render(<Harness />);
      await user.click(screen.getAllByRole("button", { name: "you" })[0]!);
      act(() => state().setSelection(range(0, 1), null));
      const reply =
        deferred<Awaited<ReturnType<typeof submitDocumentCommand>>>();
      vi.mocked(submitDocumentCommand).mockReturnValueOnce(reply.promise);
      await user.keyboard("{Backspace}");
      try {
        expect(tab().defaultPrevented).toBe(true);
        expect(selected()).toEqual([0, 1]);
      } finally {
        if (outcome === "applied") {
          cutAway([0, 1], "h1");
          await act(async () =>
            reply.resolve({ type: "Applied", history_head_id: head("h1") }),
          );
        } else {
          await act(async () => reply.reject(new Error("Cut refused")));
        }
      }

      if (outcome === "applied") {
        await waitFor(() => expect(selected()).toEqual([3, 4]));
      } else {
        expect(tab().defaultPrevented).toBe(false);
        expect(selected()).toEqual([0, 1]);
        expect(screen.getByText("Cut refused")).toBeVisible();
      }
    },
  );

  it("keeps the chain through a toolbar Undo and Redo of the cut", async () => {
    await startCut();
    cutAway([0, 1], "h1");
    const { project } = state();
    useDawStore.setState({
      project: {
        ...project!,
        history: {
          ...project!.history!,
          head_id: head("h0"),
          edit_head_id: head("h0"),
        },
      },
    });
    expect(tab().defaultPrevented).toBe(false);
    useDawStore.setState({ project });
    expect(tab().defaultPrevented).toBe(true);
    expect(selected()).toEqual([3, 4]);
  });

  it("leaves Tab native after a peer cut and Undo published together", async () => {
    await startCut();
    cutAway([0, 1], "h1");
    const original = state().project!;
    act(() =>
      batchDawWrites(() => {
        state().setProject({
          ...original,
          history: {
            ...original.history,
            head_id: head("h2"),
            edit_head_id: head("h2"),
          },
        });
        state().setProject({
          ...original,
          history: { ...original.history, can_redo: true },
        });
      }),
    );
    expect(tab().defaultPrevented).toBe(false);
    expect(selected()).toBeNull();
  });

  it("is never set for someone who may only suggest", async () => {
    useDawStore.setState({ shareCapabilities: COMMENTER_CAPABILITIES });
    useDawStore.setState({ projectPath: "share:tok", guestMode: "comment" });
    render(<Harness />);
    act(() => state().setSelection(range(0, 1), null));
    fireEvent.keyDown(document.body, { key: "Backspace" });
    await act(async () => {});
    expect(state().afterCut).toBeNull();
  });

  it("is never set on the phone", async () => {
    useDawStore.setState({ shellBreakpoint: "phone" });
    render(<Harness />);
    act(() => state().setSelection(range(0, 1), null));
    fireEvent.keyDown(document.body, { key: "Backspace" });
    await act(async () => {});
    expect(state().afterCut).toBeNull();
  });
});
