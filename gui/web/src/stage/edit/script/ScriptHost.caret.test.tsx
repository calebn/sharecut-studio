import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../../../api/documentEdits";
import { clearRegisteredCommands, execute } from "../../../commands/execute";
import { registerDawCommands } from "../../../commands/register";
import { FeedbackToast } from "../../../feedback/FeedbackToast";
import { useDawKeymapListener } from "../../../keymap/listener";
import { useDawStore } from "../../../state/dawStore";
import { resetFeedbackRepeatForTests } from "../../../state/uiSlice";
import { COMMENTER_CAPABILITIES, clipRow } from "../../../test/fixtures";
import {
  scriptUtterance,
  scriptWord,
  seedScript,
} from "../../../test/scriptHostKit";
import { selectWord } from "../../../test/selectWord";
import type { EditBoundaryView, HistoryEntryId } from "../../../types/project";
import { _resetCoachTipsForTests } from "../../../utils/coachTip";
import { toastCopy } from "../../../utils/toastCatalog";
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

const words = () => [
  scriptUtterance("host", "Maya", [
    scriptWord("you", 0, 10),
    scriptWord("know", 1, 10.5),
    scriptWord("so", 2, 11),
    scriptWord("you", 3, 12),
    scriptWord("know", 4, 12.5),
    scriptWord("and", 5, 13),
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
const wordButton = (text: string, at = 0) =>
  screen.getAllByRole("button", { name: new RegExp(`^${text}\\b`) })[at]!;
const caretBefore = () =>
  document.querySelector(".sys-script-caret[data-own]")?.nextElementSibling
    ?.textContent ?? null;
const sentCuts = () =>
  vi.mocked(submitDocumentCommand).mock.calls.map(([, type, payload]) => ({
    type: type as string,
    starts: (
      (payload as { targets?: { intervals: { start: number }[] }[] }).targets ??
      []
    ).flatMap((target) => target.intervals.map((interval) => interval.start)),
  }));

function cutOutWord(index: number, text: string, newHead: string) {
  const { project } = state();
  const boundary = {
    id: `b${index}`,
    track_id: "host",
    timeline_join_sec: 10,
    has_cutaway: true,
    cutaway_source_start: 10,
    cutaway_source_end: 10.4,
    cutaway_word_ids: [
      {
        track_id: "host",
        source_id: null,
        word_index: -1 - index,
        text,
        start: 10,
        end: 10.4,
      },
    ],
  } as unknown as EditBoundaryView;
  useDawStore.setState({
    project: {
      ...project!,
      history: { ...project!.history!, head_id: head(newHead) },
      edit_boundaries: [...(project!.edit_boundaries ?? []), boundary],
      transcript: {
        utterances: project!.transcript!.utterances.map((u) => ({
          ...u,
          words: u.words!.filter((w) => w.word_index !== index),
        })),
      },
    },
  });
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
  seedScript({ utterances: words(), project: { clips: clips() } });
  useDawStore.setState({
    stage: "edit",
    projectEpoch: 1,
    rangeBusy: false,
    shellBreakpoint: "desktop",
    feedbackToast: null,
    afterCut: null,
    isPlaying: false,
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

describe("a click in the Script", () => {
  it("places a caret before the word and selects nothing", async () => {
    render(<Harness />);
    await userEvent.click(wordButton("so"));
    expect(state().selection).toBeNull();
    expect(caretBefore()).toBe("so");
  });

  it("ends a selection and a live after-cut chain", async () => {
    render(<Harness />);
    await selectWord(userEvent, wordButton("know"));
    expect(state().selection?.kind).toBe("transcriptRange");
    act(() =>
      state().setAfterCut({
        words: "you know",
        cutKeys: [],
        from: { trackId: "host", sourceId: null, wordIndex: 0 },
        head: null,
        baseHead: null,
        epoch: 1,
        focused: true,
        holdUntil: 0,
        selected: null,
        at: null,
        startedAt: null,
        direction: null,
      } as never),
    );
    await userEvent.click(wordButton("and"));
    expect(state().selection).toBeNull();
    expect(state().afterCut).toBeNull();
    expect(caretBefore()).toBe("and");
  });

  it("keeps the caret on its word when words are added before it", async () => {
    render(<Harness />);
    await userEvent.click(wordButton("so"));
    act(() => {
      const { project } = state();
      useDawStore.setState({
        project: {
          ...project!,
          transcript: {
            utterances: [
              scriptUtterance("guest", "Anneke", [
                scriptWord("hello", 0, 1),
                scriptWord("there", 1, 2),
              ]),
              ...project!.transcript!.utterances,
            ],
          },
        },
      });
    });
    expect(caretBefore()).toBe("so");
  });

  it("puts the caret at the start of a selection that Escape clears", async () => {
    render(<Harness />);
    await selectWord(userEvent, wordButton("and"));
    await userEvent.keyboard("{Escape}");
    expect(state().selection).toBeNull();
    expect(caretBefore()).toBe("and");
  });
});

describe("Backspace with only a caret", () => {
  it("cuts the word before it as one undoable cut with the toast and the Tab chain", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(wordButton("so"));
    await user.keyboard("{Backspace}");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(1));
    expect(sentCuts()).toEqual([{ type: "EditSelectedRange", starts: [10.5] }]);
    await waitFor(() => expect(state().afterCut).not.toBeNull());
    expect(state().feedbackToast).toMatchObject({
      message: expect.stringContaining('"know"'),
      undo: "h1",
    });
    expect(screen.getByRole("button", { name: "Undo" })).toBeInTheDocument();
  });

  it("walks back one word per press over the cut it left", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(wordButton("so"));
    await user.keyboard("{Backspace}");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(1));
    cutOutWord(1, "know", "h1");
    await waitFor(() => expect(state().rangeBusy).toBe(false));
    await user.keyboard("{Backspace}");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(2));
    expect(sentCuts().map((c) => c.starts)).toEqual([[10.5], [10]]);
  });

  it("keeps the caret before its word when cutting shifts subsequent word_index values", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(wordButton("and"));
    await user.keyboard("{Backspace}");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(1));
    cutOutWord(4, "know", "h1");
    // Simulate backend word_index renumbering on the active utterance words.
    useDawStore.setState({
      project: {
        ...state().project!,
        transcript: {
          utterances: state().project!.transcript!.utterances.map((u) => ({
            ...u,
            words: u.words!.map((w, word_index) => ({ ...w, word_index })),
          })),
        },
      },
    });
    await waitFor(() => expect(state().rangeBusy).toBe(false));
    expect(caretBefore()).toBe("and");
    await user.keyboard("{Backspace}");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(2));
    expect(sentCuts().map((c) => c.starts)).toEqual([[12.5], [12]]);
  });

  it("cuts one word per press when a press lands while a cut is in flight", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(wordButton("and"));
    let release: () => void = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    vi.mocked(submitDocumentCommand).mockImplementationOnce(async () => {
      await gate;
      return { type: "Applied", history_head_id: head("h1") };
    });
    await user.keyboard("{Backspace}{Backspace}");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(1));
    expect(submitDocumentCommand).toHaveBeenCalledTimes(1);
    release();
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(2));
    expect(sentCuts().map((c) => c.starts)).toEqual([[12.5], [12]]);
  });

  it("starts a new after-cut chain instead of extending the last one", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(wordButton("so"));
    act(() =>
      state().setAfterCut({
        words: "stale",
        cutKeys: ["stale"],
        from: { trackId: "host", sourceId: null, wordIndex: 5 },
        head: null,
        baseHead: null,
        epoch: 1,
        focused: true,
        holdUntil: 0,
        selected: null,
        at: null,
        startedAt: null,
        direction: null,
      } as never),
    );
    await user.keyboard("{Backspace}");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(1));
    await waitFor(() => expect(state().afterCut?.words).toBe("know"));
  });

  it("says so, and cuts nothing, with no word before the caret", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(wordButton("you"));
    await user.keyboard("{Backspace}");
    expect(submitDocumentCommand).not.toHaveBeenCalled();
    expect(state().statusAnnouncement).toBe(
      "Nothing before the caret in this turn",
    );
  });

  it("does nothing on a held key", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(wordButton("so"));
    const focused = document.activeElement as HTMLElement;
    focused.dispatchEvent(
      new KeyboardEvent("keydown", {
        key: "Backspace",
        repeat: true,
        bubbles: true,
        cancelable: true,
      }),
    );
    expect(submitDocumentCommand).not.toHaveBeenCalled();
  });

  it("leaves the Script alone once focus is elsewhere", async () => {
    const user = userEvent.setup();
    render(
      <>
        <Harness />
        <button type="button">elsewhere</button>
      </>,
    );
    await user.click(wordButton("so"));
    await user.click(screen.getByRole("button", { name: "elsewhere" }));
    await user.keyboard("{Backspace}");
    expect(submitDocumentCommand).not.toHaveBeenCalled();
  });

  it("while playing, pauses and selects the word under the playhead, whatever the caret", async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(wordButton("and"));
    act(() => useDawStore.setState({ isPlaying: true, playheadSec: 10.6 }));
    await user.keyboard("{Backspace}");
    expect(submitDocumentCommand).not.toHaveBeenCalled();
    expect(state().isPlaying).toBe(false);
    expect(state().selection).toMatchObject({
      kind: "transcriptRange",
      startWordIndex: 1,
      endWordIndex: 1,
    });
  });

  it("is a suggestion for a Commenter on an Edit link", async () => {
    seedScript({
      utterances: words(),
      project: { clips: clips() },
      projectPath: "share:abc",
      guestMode: "comment",
      shareCapabilities: COMMENTER_CAPABILITIES,
    });
    useDawStore.setState({ stage: "edit" });
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(wordButton("so"));
    await user.keyboard("{Backspace}");
    await waitFor(() => expect(submitDocumentCommand).toHaveBeenCalledTimes(1));
    expect(state().feedbackToast?.message).toBe(
      toastCopy("range.suggestionSent"),
    );
  });

  it("is not swallowed for a Viewer, who has no caret to delete at", async () => {
    seedScript({
      utterances: words(),
      project: { clips: clips() },
      projectPath: "share:abc",
      guestMode: "view",
      shareCapabilities: ["play", "view"],
    });
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(wordButton("so"));
    await user.keyboard("{Backspace}");
    expect(submitDocumentCommand).not.toHaveBeenCalled();
  });
});

describe("the tapped word Select acts on", () => {
  const phone = () => useDawStore.setState({ shellBreakpoint: "phone" });
  const tapped = () => state().tappedWord;

  beforeEach(() => {
    state().setTappedWord(null);
    phone();
  });

  it("is written by a tap on the phone", async () => {
    render(<Harness />);
    await userEvent.click(wordButton("so"));
    expect(tapped()).toEqual({
      trackId: "host",
      sourceId: null,
      wordIndex: 2,
      start: 11,
    });
  });

  it("is dropped when the caret moves by keyboard", async () => {
    render(<Harness />);
    await userEvent.click(wordButton("so"));
    await userEvent.keyboard("{ArrowRight}");
    expect(tapped()).toBeNull();
  });

  it("is dropped by clearing a selection", async () => {
    render(<Harness />);
    await selectWord(userEvent, wordButton("and"));
    await userEvent.keyboard("{Escape}");
    expect(tapped()).toBeNull();
  });

  it("is dropped when the Script closes", async () => {
    const view = render(<Harness />);
    await userEvent.click(wordButton("so"));
    view.unmount();
    expect(tapped()).toBeNull();
  });

  it("is dropped on leaving the phone layout", async () => {
    render(<Harness />);
    await userEvent.click(wordButton("so"));
    act(() => useDawStore.setState({ shellBreakpoint: "desktop" }));
    expect(tapped()).toBeNull();
  });

  it("is never written for a cut word", async () => {
    render(<Harness />);
    act(() => cutOutWord(1, "know", "h1"));
    act(() => useDawStore.setState({ showCutAwayUtterances: true }));
    await userEvent.click(wordButton("know"));
    expect(tapped()).toBeNull();
  });

  it("is dropped, and not rewritten, while the Fix text field is open", async () => {
    render(<Harness />);
    await userEvent.click(wordButton("so"));
    await userEvent.keyboard("{F2}");
    expect(screen.getByRole("textbox", { name: "Fix text" })).toBeVisible();
    expect(tapped()).toBeNull();
  });

  it("is dropped when Find moves to a match", async () => {
    render(<Harness />);
    await userEvent.click(wordButton("so"));
    act(() => state().setTranscriptFindReplaceOpen(true));
    await userEvent.type(screen.getByRole("searchbox"), "and");
    expect(tapped()).toBeNull();
  });

  it("teaches the drag handles when Select selects it", async () => {
    _resetCoachTipsForTests();
    localStorage.clear();
    useDawStore.setState({ pointerKind: "coarse" });
    render(<Harness />);
    await userEvent.click(wordButton("so"));
    await act(() => execute("edit.selectWord", {}, { skipWhen: true }));
    expect(screen.getByText("Drag the handles to adjust")).toBeVisible();
  });

  it("is never written on desktop", async () => {
    useDawStore.setState({ shellBreakpoint: "desktop" });
    render(<Harness />);
    await userEvent.click(wordButton("so"));
    expect(tapped()).toBeNull();
  });
});
