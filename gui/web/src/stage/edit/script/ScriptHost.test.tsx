import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import {
  act,
  fireEvent,
  render,
  renderHook,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../../../.storybook/preview";
import { NOTICE_SETTLE_MS } from "../../../hooks/useTranscriptStaleNotice";
import { useDawStore } from "../../../state/dawStore";
import {
  reconcileOnly,
  scriptUtterance,
  scriptUtterances,
  scriptWord,
  seedScript,
  setTranscriptLoading,
  transcribeRun,
} from "../../../test/scriptHostKit";
import { selectWord } from "../../../test/selectWord";
import {
  _resetCoachTipsForTests,
  coachTipOwner,
} from "../../../utils/coachTip";
import { ScriptHost } from "./ScriptHost";
import * as stories from "./ScriptHost.stories";
import { useScriptModel } from "./useScriptModel";

const seekTransport = vi.hoisted(() => vi.fn());
vi.mock("../../../commands/seek", () => ({ seekTransport }));
const runPointerCommand = vi.hoisted(() => vi.fn());
vi.mock("../../../commands/pointer", () => ({ runPointerCommand }));
const lastProps = vi.hoisted(() => ({
  current: null as null | import("../../../system/ScriptPane").ScriptPaneProps,
}));
const paneRenders = vi.hoisted(() => vi.fn());
vi.mock("../../../system/ScriptPane", async (original) => {
  const actual = await original<typeof import("../../../system/ScriptPane")>();
  const { forwardRef } = await import("react");
  return {
    ...actual,
    ScriptPane: forwardRef<
      import("../../../system/ScriptPane").ScriptPaneHandle,
      import("../../../system/ScriptPane").ScriptPaneProps
    >((props, ref) => {
      paneRenders();
      lastProps.current = props;
      return <actual.ScriptPane {...props} ref={ref} />;
    }),
  };
});

const word = (name: string) => screen.getByRole("button", { name });
const selection = () => useDawStore.getState().selection;

afterEach(() => {
  useDawStore.setState({ viewerMute: {} });
});

beforeEach(() => {
  localStorage.clear();
  _resetCoachTipsForTests();
  useDawStore.setState({ pointerKind: "fine" });
  seekTransport.mockReset();
  seedScript();
});

describe("ScriptHost reading", () => {
  it("draws the transcript as turns by speaker", () => {
    render(<ScriptHost />);
    expect(word("Welcome")).toBeInTheDocument();
    expect(word("Thanks")).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Script" })).toHaveAttribute(
      "data-layout",
      "desktop",
    );
  });

  it("notes a muted track's turns", () => {
    useDawStore.setState({ viewerMute: { host: true } });
    render(<ScriptHost />);
    expect(
      screen.getAllByRole("group", { name: /^Maya \(muted\), / })[0],
    ).toBeInTheDocument();
    expect(
      screen.getAllByRole("group", { name: /^Anneke, / })[0],
    ).toBeInTheDocument();
  });

  it("follows the shell breakpoint unless told", () => {
    useDawStore.setState({ shellBreakpoint: "phone" });
    const { rerender } = render(<ScriptHost />);
    expect(screen.getByRole("region", { name: "Script" })).toHaveAttribute(
      "data-layout",
      "phone",
    );
    rerender(<ScriptHost layout="desktop" />);
    expect(screen.getByRole("region", { name: "Script" })).toHaveAttribute(
      "data-layout",
      "desktop",
    );
    useDawStore.setState({ shellBreakpoint: "desktop" });
  });

  it("toggles show cut text through the store", async () => {
    render(<ScriptHost />);
    const toggle = screen.getByRole("button", { name: "Show cut text" });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    await userEvent.click(toggle);
    expect(useDawStore.getState().showCutAwayUtterances).toBe(true);
    expect(
      screen.getByRole("button", { name: "Show cut text" }),
    ).toHaveAttribute("aria-pressed", "true");
  });
});

describe("ScriptHost statuses", () => {
  it("shows loading while the words are still hydrating", () => {
    seedScript({
      project: {
        meta: {
          name: "x",
          workspace_dir: "/t",
          hydration: { transcript_words: false },
        } as never,
      },
    });
    render(<ScriptHost />);
    expect(screen.queryByRole("button", { name: "Welcome" })).toBeNull();
    expect(document.querySelector(".sys-skeleton, [aria-busy]")).not.toBeNull();
  });

  it("shows the empty state when there are no words, and asks to transcribe", async () => {
    seedScript({ utterances: [] });
    const onTranscribe = vi.fn();
    render(<ScriptHost onTranscribe={onTranscribe} />);
    await userEvent.click(
      screen.getByRole("button", { name: "Transcribe this episode" }),
    );
    expect(onTranscribe).toHaveBeenCalledOnce();
  });

  it("shows a Script asked for from another stage at once when there are no words, not later", () => {
    seedScript({ utterances: [] });
    useDawStore.setState({
      stage: "edit",
      scriptFocus: false,
      scriptYields: true,
      pendingScriptShow: true,
    });
    render(<ScriptHost />);
    expect(useDawStore.getState()).toMatchObject({
      scriptFocus: true,
      pendingScriptShow: false,
    });
    act(() => useDawStore.getState().setScriptFocus(false));
    act(() => seedScript());
    expect(useDawStore.getState().scriptFocus).toBe(false);
  });

  it("shows Transcribing over the words while the run reports no percent", () => {
    useDawStore.setState({ pipelineJob: transcribeRun() });
    render(<ScriptHost />);
    expect(screen.getByText("Transcribing")).toBeInTheDocument();
    expect(screen.queryByText(/%/)).toBeNull();
    expect(word("Welcome")).toBeInTheDocument();
  });

  it("goes from empty to Transcribing with a percent once a run starts", () => {
    seedScript({ utterances: [] });
    render(<ScriptHost />);
    expect(screen.getByText("No transcript yet")).toBeInTheDocument();
    act(() =>
      useDawStore.setState({
        pipelineJob: transcribeRun({
          step_progress: {
            step: "transcribe_tracks",
            unit: "tracks",
            current: 1,
            total: 2,
            fraction: 0.5,
            eta_sec: null,
          },
        }),
      }),
    );
    expect(screen.queryByText("No transcript yet")).toBeNull();
    expect(screen.getByText("Transcribing")).toBeInTheDocument();
    expect(screen.getByText("50%")).toBeInTheDocument();
  });

  it("shows out of date with an Update action", async () => {
    const onUpdate = vi.fn();
    render(<ScriptHost status={{ kind: "outOfDate", onUpdate }} />);
    expect(screen.getByText("Transcript out of date")).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Update transcript" }),
    );
    expect(onUpdate).toHaveBeenCalledOnce();
  });
});

describe("ScriptHost transcript out of date from the store", () => {
  beforeEach(() => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    runPointerCommand.mockReset();
    useDawStore.setState({ activityJob: null, renderPreviewBusy: false });
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  const settled = () => {
    act(() => {
      vi.advanceTimersByTime(NOTICE_SETTLE_MS);
    });
  };
  const notice = () => screen.queryByText("Transcript out of date");

  it("shows the notice when the words are ready and the reconcile has stayed stale", () => {
    seedScript({ project: reconcileOnly() });
    render(<ScriptHost />);
    expect(notice()).toBeNull();
    settled();
    expect(notice()).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Update transcript" }),
    ).toHaveTextContent("Update");
  });

  it("lets loading, transcribing and empty win over the store notice and the prop", () => {
    seedScript({ project: reconcileOnly(), utterances: [] });
    const { unmount } = render(
      <ScriptHost status={{ kind: "outOfDate", onUpdate: () => {} }} />,
    );
    settled();
    expect(notice()).toBeNull();
    expect(screen.getByText("No transcript yet")).toBeInTheDocument();
    unmount();

    seedScript({ project: reconcileOnly() });
    useDawStore.setState({ pipelineJob: transcribeRun() });
    const second = render(
      <ScriptHost status={{ kind: "outOfDate", onUpdate: () => {} }} />,
    );
    settled();
    expect(notice()).toBeNull();
    expect(screen.getByText("Transcribing")).toBeInTheDocument();
    second.unmount();

    seedScript({ project: reconcileOnly() });
    setTranscriptLoading(true);
    render(<ScriptHost />);
    settled();
    expect(notice()).toBeNull();
  });

  it("leaves Fix text, replace, cut and speaker available while the notice shows", () => {
    seedScript({ project: reconcileOnly() });
    render(<ScriptHost />);
    settled();
    expect(notice()).toBeInTheDocument();
    expect(lastProps.current?.onFixText).toBeDefined();
    expect(lastProps.current?.onSpeaker).toBeDefined();
  });

  it("keeps an open Fix field when the notice appears", async () => {
    seedScript({ project: reconcileOnly() });
    render(<ScriptHost />);
    await selectWord(userEvent, word("friends"));
    await userEvent.keyboard("{Enter}");
    expect(
      screen.getByRole("textbox", { name: /^Fix text/ }),
    ).toBeInTheDocument();
    settled();
    expect(notice()).toBeInTheDocument();
    expect(
      screen.getByRole("textbox", { name: /^Fix text/ }),
    ).toBeInTheDocument();
  });

  it("runs Refresh mix once, as a manual command, and moves focus to Find", async () => {
    seedScript({ project: reconcileOnly() });
    render(<ScriptHost />);
    settled();
    const update = screen.getByRole("button", { name: "Update transcript" });
    update.focus();
    await userEvent.click(update);
    expect(runPointerCommand).toHaveBeenCalledTimes(1);
    expect(runPointerCommand).toHaveBeenCalledWith("render.refreshMix", {
      subject: "transcript",
    });
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: /^Find/ }),
    );
  });

  it("moves focus to Find even when the click never focused the button", () => {
    seedScript({ project: reconcileOnly() });
    render(<ScriptHost />);
    settled();
    (document.activeElement as HTMLElement | null)?.blur();
    expect(document.activeElement).toBe(document.body);
    fireEvent.click(screen.getByRole("button", { name: "Update transcript" }));
    expect(runPointerCommand).toHaveBeenCalledTimes(1);
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: /^Find/ }),
    );
  });

  it("leaves focus alone when it sits on a word outside the notice", () => {
    seedScript({ project: reconcileOnly() });
    render(<ScriptHost />);
    settled();
    word("friends").focus();
    fireEvent.click(screen.getByRole("button", { name: "Update transcript" }));
    expect(document.activeElement).toBe(word("friends"));
  });

  it("drops the notice as soon as a render starts", () => {
    seedScript({ project: reconcileOnly() });
    render(<ScriptHost />);
    settled();
    expect(notice()).toBeInTheDocument();
    act(() => useDawStore.setState({ renderPreviewBusy: true }));
    expect(notice()).toBeNull();
  });
});

describe("ScriptHost selection", () => {
  it("writes a transcriptRange for words on one track", async () => {
    render(<ScriptHost />);
    await selectWord(userEvent, word("back"));
    expect(selection()).toEqual({
      kind: "transcriptRange",
      trackId: "host",
      sourceId: null,
      startWordIndex: 1,
      endWordIndex: 1,
    });
    await userEvent.keyboard("{Shift>}{ArrowRight}{ArrowRight}{/Shift}");
    expect(selection()).toMatchObject({
      kind: "transcriptRange",
      startWordIndex: 1,
      endWordIndex: 3,
    });
  });

  it("writes a time range over both tracks for a selection across speakers", async () => {
    render(<ScriptHost />);
    await userEvent.click(word("friends"));
    await userEvent.keyboard("{Shift>}{ArrowRight}{/Shift}");
    const now = selection();
    expect(now?.kind).toBe("range");
    if (now?.kind !== "range") return;
    expect([...now.target.track_ids].sort()).toEqual(["guest", "host"]);
    expect(now.target.intervals[0]?.start).toBeCloseTo(12.5);
  });

  it("shows a stored word selection and clears it with Escape", async () => {
    useDawStore.getState().setSelection(
      {
        kind: "transcriptRange",
        trackId: "guest",
        sourceId: null,
        startWordIndex: 0,
        endWordIndex: 1,
      },
      null,
    );
    render(<ScriptHost />);
    expect(word("Thanks (selected)")).toBeInTheDocument();
    expect(word("so (selected)")).toBeInTheDocument();
    word("Thanks (selected)").focus();
    await userEvent.keyboard("{Escape}");
    expect(selection()).toBeNull();
  });

  it("seeks on a click to the word's timeline start", async () => {
    render(<ScriptHost />);
    await userEvent.click(word("Thanks"));
    expect(seekTransport).toHaveBeenCalledWith(14, { shownOn: ["script"] });
  });

  it("does not seek a cut word", async () => {
    seedScript({
      utterances: [
        {
          ...scriptUtterances()[0]!,
          words: [
            scriptWord("Welcome", 0, 10),
            scriptWord("gone", 1, 10.5, {
              mappable: false,
              timeline_start: null,
              timeline_end: null,
            }),
          ],
        },
      ],
    });
    useDawStore.setState({ showCutAwayUtterances: true });
    render(<ScriptHost />);
    seekTransport.mockClear();
    await userEvent.click(word("Welcome"));
    expect(seekTransport).toHaveBeenCalledTimes(1);
  });

  it("seeks to the turn when its time is pressed", async () => {
    render(<ScriptHost />);
    await userEvent.click(screen.getByRole("button", { name: "Go to 0:14" }));
    expect(seekTransport).toHaveBeenCalled();
  });
});

describe("ScriptHost following", () => {
  it("ignores the return scroll but pauses Follow on fresh reader input", () => {
    seedScript({ playheadSec: 10.6, transcriptFollowPlayhead: true });
    render(<ScriptHost />);
    const body = document.querySelector(".sys-script-body") as HTMLElement;
    const follow = screen.getByRole("button", { name: "Follow the playhead" });
    fireEvent.wheel(body);
    fireEvent.scroll(body);
    expect(follow).toHaveAttribute("aria-pressed", "false");

    fireEvent.click(screen.getByRole("button", { name: "Back to playhead" }));
    fireEvent.scroll(body);
    expect(follow).toHaveAttribute("aria-pressed", "true");
    expect(
      screen.queryByRole("button", { name: "Back to playhead" }),
    ).toBeNull();

    fireEvent.wheel(body);
    fireEvent.scroll(body);
    expect(follow).toHaveAttribute("aria-pressed", "false");
    expect(
      screen.getByRole("button", { name: "Back to playhead" }),
    ).toBeVisible();
  });

  it("marks the playing word and moves it with the playhead", () => {
    seedScript({ playheadSec: 10.6 });
    render(<ScriptHost />);
    expect(word("back").closest("[data-playing]")).not.toBeNull();
    act(() => useDawStore.setState({ playheadSec: 14.1 }));
    expect(word("Thanks").closest("[data-playing]")).not.toBeNull();
    expect(word("back").closest("[data-playing]")).toBeNull();
  });

  it("renders the pane again only when the playing word changes", () => {
    seedScript({ playheadSec: 10.05 });
    render(<ScriptHost />);
    paneRenders.mockClear();
    act(() => useDawStore.setState({ playheadSec: 10.1 }));
    act(() => useDawStore.setState({ playheadSec: 10.3 }));
    expect(paneRenders).not.toHaveBeenCalled();
    act(() => useDawStore.setState({ playheadSec: 10.6 }));
    expect(paneRenders).toHaveBeenCalledTimes(1);
  });
});

describe("ScriptHost bleed-only rows", () => {
  it("does not silence a live word because an untimed bleed-only row sits on its track", () => {
    seedScript({
      utterances: [
        scriptUtterance("host", "Maya", [scriptWord("Hello", 0, 1)]),
        scriptUtterance("host", "Maya", [], { suppressed_only: true }),
      ],
    });
    const { result } = renderHook(() => useScriptModel());
    expect(result.current.silent.size).toBe(0);
  });
});

describe("ScriptHost handles tip", () => {
  const TIP = "Drag the handles to adjust";

  it("shows in the text after a touch selection and goes when a grip is taken", async () => {
    useDawStore.setState({ pointerKind: "coarse" });
    const { container } = render(<ScriptHost />);
    expect(screen.queryByRole("note")).toBeNull();
    await selectWord(userEvent, word("Welcome"));
    const note = await screen.findByRole("note");
    expect(note).toHaveTextContent(TIP);
    expect(container.querySelector(".sys-script")).toContainElement(note);
    const grip = container.querySelector<HTMLElement>(
      ".sys-handle[data-edge=end]",
    );
    if (!grip) throw new Error("No grip");
    fireEvent.pointerDown(grip, { pointerId: 1, clientX: 0, clientY: 0 });
    expect(screen.queryByRole("note")).toBeNull();
    expect(localStorage.getItem("sharecut.coachTipSeen.selectionHandles")).toBe(
      "1",
    );
  });

  it("frees the slot when the selection clears without a press", async () => {
    useDawStore.setState({ pointerKind: "coarse" });
    render(<ScriptHost />);
    await selectWord(userEvent, word("Welcome"));
    await screen.findByRole("note");
    expect(coachTipOwner()).not.toBeNull();
    act(() => useDawStore.getState().setSelection(null, null));
    expect(screen.queryByRole("note")).toBeNull();
    expect(coachTipOwner()).toBeNull();
    expect(
      localStorage.getItem("sharecut.coachTipSeen.selectionHandles"),
    ).toBeNull();
  });

  it("shows nothing for a mouse selection", async () => {
    render(<ScriptHost />);
    await selectWord(userEvent, word("Welcome"));
    expect(screen.queryByRole("note")).toBeNull();
  });
});

setProjectAnnotations(preview);

afterEach(() => {
  for (const canvas of document.querySelectorAll("[data-story-canvas]"))
    canvas.remove();
});

async function show(story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  canvasElement.dataset.storyCanvas = "";
  await story.run({ canvasElement });
  return canvasElement;
}

const hostStories = composeStories(stories);

describe("ScriptHost stories", () => {
  const word = (name: RegExp) => screen.findByRole("button", { name });
  const selected = (canvas: HTMLElement) =>
    canvas.querySelectorAll(".sys-script-word[data-selected]");

  it("reads with speaker buttons and the unsure-word jump", async () => {
    await show(hostStories.Reading);
    expect(await word(/^Welcome/)).toBeVisible();
    expect(
      screen.getAllByRole("button", { name: /, change speaker$/ }).length,
    ).toBeGreaterThan(0);
    expect(
      screen.getByRole("button", { name: /unsure words?, go to the next/ }),
    ).toBeVisible();
  });

  it("walks the next occurrences with Tab and Shift+Tab after a cut", async () => {
    const canvas = await show(hostStories.AfterCutNextOccurrence);
    const selectedKey = () =>
      selected(canvas)[0]?.getAttribute("data-word-key");
    const [first] = screen.getAllByRole("button", { name: /^Let's/ });
    const cut = first?.getAttribute("data-word-key");
    await waitFor(() => expect(selectedKey()).toBeTruthy());
    const second = selectedKey();
    expect(second).not.toBe(cut);
    expect(document.activeElement).toHaveAttribute(
      "data-word-key",
      second ?? "",
    );
    await userEvent.keyboard("{Tab}");
    await waitFor(() => expect(selectedKey()).not.toBe(second));
    await userEvent.keyboard("{Shift>}{Tab}{/Shift}");
    await waitFor(() => expect(selectedKey()).toBe(second));
  });

  it("marks one current word while playing", async () => {
    await show(hostStories.Playing);
    await waitFor(() =>
      expect(screen.getAllByRole("button", { current: true })).toHaveLength(1),
    );
  });

  it("selects three words with Shift and the arrows", async () => {
    const canvas = await show(hostStories.Selected);
    await waitFor(() => expect(selected(canvas)).toHaveLength(3));
  });

  it.each(["FixText", "FixTextPhone"] as const)(
    "%s focuses the field Enter opens",
    async (name) => {
      await show(hostStories[name]);
      expect(
        await screen.findByRole("textbox", { name: /^Fix text/ }),
      ).toHaveFocus();
    },
  );

  it("counts matches and offers Cut all, Replace and Replace all", async () => {
    await show(hostStories.Find);
    await waitFor(() =>
      expect(screen.getByRole("search")).toHaveTextContent(/\d+ of \d+/),
    );
    expect(
      await screen.findByRole("button", { name: /^Cut all \d+$/ }),
    ).toBeVisible();
    expect(
      await screen.findByRole("button", { name: "Replace all" }),
    ).toBeVisible();
    expect(
      await screen.findByRole("button", { name: "Replace" }),
    ).toBeVisible();
  });

  it("checks the turn's speaker in the popover", async () => {
    await show(hostStories.Speaker);
    expect(await screen.findByRole("radio", { name: /Mira/ })).toBeChecked();
    await waitFor(() =>
      expect(screen.getByRole("radio", { name: /Tomas/ })).toBeVisible(),
    );
  });

  it("says Read only to a viewer, who gets no speaker button or field", async () => {
    await show(hostStories.GuestViewer);
    const first = await word(/^Welcome/);
    expect(first).toBeVisible();
    expect(
      screen.queryAllByRole("button", { name: /, change speaker$/ }),
    ).toHaveLength(0);
    await userEvent.dblClick(first);
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.getByText("Read only")).toBeVisible();
  });

  it("lets a commenter select by double-click, with no field", async () => {
    const canvas = await show(hostStories.GuestCommenter);
    await waitFor(() => expect(selected(canvas).length).toBeGreaterThan(0));
    expect(
      screen.queryAllByRole("button", { name: /, change speaker$/ }),
    ).toHaveLength(0);
    expect(screen.queryByRole("textbox")).toBeNull();
    expect(screen.getByText("You can comment and suggest edits")).toBeVisible();
  });

  it("gives an edit link speakers, Fix text and Show replace", async () => {
    await show(hostStories.EditShareGuest);
    expect(
      screen.getAllByRole("button", { name: /, change speaker$/ }).length,
    ).toBeGreaterThan(0);
    expect(
      await screen.findByRole("button", { name: "Show replace" }),
    ).toBeInTheDocument();
  });

  it("is busy with no words while loading", async () => {
    const canvas = await show(hostStories.Loading);
    expect(screen.queryByRole("button", { name: /^Welcome/ })).toBeNull();
    expect(canvas.querySelector("[aria-busy='true']")).not.toBeNull();
  });

  it("asks to transcribe from the empty state", async () => {
    await show(hostStories.Empty);
    await userEvent.click(
      await screen.findByRole("button", { name: /Transcribe/ }),
    );
    expect(hostStories.Empty.args.onTranscribe).toHaveBeenCalledOnce();
  });

  it("shows Transcribing with no percent and no Transcribe button", async () => {
    await show(hostStories.Transcribing);
    expect(await screen.findByText("Transcribing")).toBeVisible();
    expect(screen.queryByText(/%/)).toBeNull();
    expect(screen.queryByRole("button", { name: /Transcribe/ })).toBeNull();
    expect(hostStories.Transcribing.args.onTranscribe).not.toHaveBeenCalled();
  });

  it("opens no Fix text field while transcribing over words", async () => {
    await show(hostStories.TranscribingOverWords);
    expect(await screen.findByText("Transcribing")).toBeVisible();
    await userEvent.click(await word(/^Welcome/));
    await userEvent.keyboard("{Enter}");
    expect(screen.queryByRole("textbox", { name: /^Fix text/ })).toBeNull();
  });

  it("ignores another episode's run", async () => {
    await show(hostStories.NoTranscriptBusy);
    expect(
      await screen.findByRole("button", { name: /Transcribe/ }),
    ).toBeVisible();
    expect(screen.queryByText("Transcribing")).toBeNull();
  });

  it("offers Update when out of date", async () => {
    await show(hostStories.OutOfDate);
    expect(await screen.findByRole("button", { name: /Update/ })).toBeVisible();
  });

  it("draws a window of a long transcript", async () => {
    await show(hostStories.Windowed);
    const drawn = (await screen.findAllByRole("group", { name: /, \d+:\d+$/ }))
      .length;
    expect(drawn).toBeGreaterThan(0);
    expect(drawn).toBeLessThan(420);
  });

  it("draws the words on a phone", async () => {
    await show(hostStories.Phone);
    expect(await word(/^Welcome/)).toBeVisible();
  });

  it.each(["MutedTrack", "MutedTrackPhone"] as const)(
    "%s notes the muted track on its turns and speaker",
    async (name) => {
      await show(hostStories[name]);
      const [group] = await screen.findAllByRole("group", {
        name: /\(muted\), /,
      });
      expect(group).toHaveAttribute("data-track-muted", "");
      expect(
        screen.getAllByRole("button", { name: /\(muted\), change speaker$/ })
          .length,
      ).toBeGreaterThan(0);
    },
  );
});
