import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Profiler, StrictMode } from "react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../../../state/dawStore";
import { handScrollRegistry } from "../../../state/handScrollRegistry";
import { linkedRevealRegistry } from "../../../state/linkedRevealRegistry";
import { playheadScrollRegistry } from "../../../state/playheadScrollRegistry";
import {
  scriptUtterance,
  scriptWord,
  seedScript,
  setTranscriptLoading,
} from "../../../test/scriptHostKit";
import type { CombinedUtterance } from "../../../types/project";
import { ScriptHost } from "./ScriptHost";
import { WINDOW_LIMIT, WINDOW_MARGIN } from "./useScriptWindow";

const seekTransport = vi.hoisted(() => vi.fn());
vi.mock("../../../commands/seek", () => ({ seekTransport }));
const lastProps = vi.hoisted(() => ({
  current: null as null | import("../../../system/ScriptPane").ScriptPaneProps,
}));
/** When on, the pane says it could not find a word to scroll to, and the calls are counted. */
const scrolling = vi.hoisted(() => ({
  miss: false,
  calls: [] as number[],
  reveals: [] as Array<[number, number]>,
}));
vi.mock("../../../system/ScriptPane", async (original) => {
  const actual = await original<typeof import("../../../system/ScriptPane")>();
  const { forwardRef, useImperativeHandle, useLayoutEffect, useRef } =
    await import("react");
  return {
    ...actual,
    ScriptPane: forwardRef<
      import("../../../system/ScriptPane").ScriptPaneHandle,
      import("../../../system/ScriptPane").ScriptPaneProps
    >((props, ref) => {
      useLayoutEffect(() => {
        lastProps.current = props;
      });
      const inner =
        useRef<import("../../../system/ScriptPane").ScriptPaneHandle>(null);
      useImperativeHandle(
        ref,
        () => ({
          clearScrollIntent: () => inner.current?.clearScrollIntent(),
          focusFind: () => inner.current?.focusFind() ?? false,
          focusWord: (index) => inner.current?.focusWord(index) ?? false,
          wordStop: (index) => inner.current?.wordStop(index) ?? null,
          scrollToWord: (index, block) => {
            scrolling.calls.push(index);
            if (scrolling.miss) return false;
            return inner.current?.scrollToWord(index, block) ?? false;
          },
          revealWords: (first, last) => {
            scrolling.reveals.push([first, last]);
            if (scrolling.miss) return false;
            return inner.current?.revealWords(first, last) ?? false;
          },
        }),
        [],
      );
      return <actual.ScriptPane {...props} ref={inner} />;
    }),
  };
});

const TURNS = 400;
const drawnTurns = () => document.querySelectorAll(".sys-script-turn").length;
function scrollBody(top: number, height = 50000) {
  const body = document.querySelector(".sys-script-body") as HTMLElement;
  Object.defineProperty(body, "scrollHeight", {
    value: height,
    configurable: true,
  });
  Object.defineProperty(body, "clientHeight", {
    value: 600,
    configurable: true,
  });
  body.scrollTop = top;
  fireEvent.scroll(body);
  return body;
}
/** One two-word turn per speaker change; turn n holds words "a{n}" and "b{n}", and turns 5 and 350 each have an unsure word. */
function longTranscript(
  turns = TURNS,
  unsureAt: number[] = [5, 350],
): CombinedUtterance[] {
  return Array.from({ length: turns }, (_, n) => {
    const track = n % 2 === 0 ? "host" : "guest";
    const at = Math.floor(n / 2) * 2;
    return scriptUtterance(track, track === "host" ? "Maya" : "Anneke", [
      scriptWord(`a${n}`, at, n * 2, { unsure: unsureAt.includes(n) }),
      scriptWord(`b${n}`, at + 1, n * 2 + 1),
    ]);
  });
}

const has = (name: string) => screen.queryByRole("button", { name }) !== null;
const hasWord = (text: string) =>
  [...document.querySelectorAll(".sys-script-word")].some(
    (el) => el.textContent === text,
  );

beforeEach(() => {
  handScrollRegistry.clear();
  linkedRevealRegistry.reset();
  scrolling.miss = false;
  scrolling.calls = [];
  scrolling.reveals = [];
  seekTransport.mockReset();
  seedScript({ utterances: longTranscript() });
});

describe("ScriptHost unsure words", () => {
  it("reveals an exact far word once through the window retry in StrictMode", async () => {
    useDawStore.getState().requestEditWordReveal({
      trackId: "host",
      sourceId: null,
      wordIndex: 350,
    });
    useDawStore.setState({ stage: "edit" });
    render(
      <StrictMode>
        <ScriptHost />
      </StrictMode>,
    );

    expect(scrolling.calls).toContain(700);
    expect(useDawStore.getState().pendingEditWordReveal).toBeNull();
    expect(scrolling.calls.at(-1)).toBe(700);
    await waitFor(() => expect(hasWord("a350")).toBe(true));
  });

  it("holds the exact reveal until words are ready", async () => {
    const request = useDawStore.getState().requestEditWordReveal({
      trackId: "host",
      sourceId: null,
      wordIndex: 350,
    });
    useDawStore.setState({ stage: "edit" });
    setTranscriptLoading(true);
    render(<ScriptHost />);
    expect(useDawStore.getState().pendingEditWordReveal).toBe(request);
    expect(scrolling.calls).toEqual([]);

    act(() => setTranscriptLoading(false));
    expect(scrolling.calls).toContain(700);
    await waitFor(() => expect(hasWord("a350")).toBe(true));
    expect(useDawStore.getState().pendingEditWordReveal).toBeNull();
  });

  it("counts unsure words over the episode and leaves out a bleed-only row", () => {
    seedScript();
    render(<ScriptHost />);
    expect(
      screen.getByRole("button", { name: "2 unsure words, go to the next" }),
    ).toBeInTheDocument();
  });

  it("jumps to each unsure word in turn, wrapping, and says where it is", async () => {
    seedScript();
    render(<ScriptHost />);
    const chip = () =>
      screen.getByRole("button", { name: /unsure words, go to/ });
    await userEvent.click(chip());
    expect(useDawStore.getState().selection).toMatchObject({
      trackId: "host",
      startWordIndex: 2,
      endWordIndex: 2,
    });
    expect(seekTransport).toHaveBeenLastCalledWith(11, { shownOn: ["script"] });
    expect(screen.getAllByRole("status").map((r) => r.textContent)).toContain(
      "Unsure word 1 of 2: to",
    );
    await userEvent.click(chip());
    expect(useDawStore.getState().selection).toMatchObject({
      startWordIndex: 7,
    });
    await userEvent.click(chip());
    expect(useDawStore.getState().selection).toMatchObject({
      startWordIndex: 2,
    });
    expect(screen.getAllByRole("status").map((r) => r.textContent)).toContain(
      "Unsure word 1 of 2: to",
    );
  });

  it("never lands on the bleed-only row's unsure word", async () => {
    seedScript();
    render(<ScriptHost />);
    const chip = screen.getByRole("button", { name: /unsure words, go to/ });
    for (let n = 0; n < 4; n++) await userEvent.click(chip);
    expect(useDawStore.getState().selection).not.toMatchObject({
      trackId: "guest",
      startWordIndex: 4,
    });
  });
});

describe("ScriptHost window", () => {
  it("draws only a window of a long transcript, around the start", () => {
    render(<ScriptHost />);
    expect(TURNS).toBeGreaterThan(WINDOW_LIMIT);
    expect(hasWord("a0")).toBe(true);
    expect(hasWord(`a${WINDOW_MARGIN}`)).toBe(true);
    expect(hasWord(`a${WINDOW_MARGIN + 20}`)).toBe(false);
    expect(hasWord(`a${TURNS - 1}`)).toBe(false);
  });

  it("keeps the unsure count for the whole episode", () => {
    render(<ScriptHost />);
    expect(
      screen.getByRole("button", { name: "2 unsure words, go to the next" }),
    ).toBeInTheDocument();
  });

  it("widens to a far word when the jump needs it", async () => {
    render(<ScriptHost />);
    const chip = screen.getByRole("button", { name: /unsure words, go to/ });
    await userEvent.click(chip);
    await userEvent.click(chip);
    expect(hasWord("a350")).toBe(true);
    expect(useDawStore.getState().selection).toMatchObject({
      trackId: "host",
      startWordIndex: 350,
    });
  });

  it("replaces the window for a far range selected on the timeline and retries the reveal once", async () => {
    useDawStore.setState({ stage: "edit" });
    render(<ScriptHost />);
    act(() =>
      useDawStore.getState().setSelection(
        {
          kind: "transcriptRange",
          trackId: "host",
          startWordIndex: 350,
          endWordIndex: 351,
        },
        { shownOn: ["timeline"] },
      ),
    );
    await waitFor(() => expect(hasWord("a350")).toBe(true));
    expect(drawnTurns()).toBeLessThanOrEqual(WINDOW_LIMIT);
    expect(scrolling.reveals.at(-1)).toEqual([700, 701]);
    expect(scrolling.reveals.length).toBeLessThanOrEqual(2);
  });

  it.each([
    [2, "near", 10, "a10"],
    [3, "far", 350, "a350"],
  ])(
    "commits at most %i times for a %s request",
    async (budget, _name, word, text) => {
      useDawStore.setState({ stage: "edit" });
      const commits = vi.fn();
      render(
        <Profiler id="script" onRender={commits}>
          <ScriptHost />
        </Profiler>,
      );
      commits.mockClear();
      act(() =>
        useDawStore.getState().setSelection(
          {
            kind: "transcriptRange",
            trackId: "host",
            startWordIndex: word,
            endWordIndex: word + 1,
          },
          { shownOn: ["timeline"] },
        ),
      );
      await waitFor(() => expect(hasWord(text)).toBe(true));
      expect(commits.mock.calls.length).toBeLessThanOrEqual(budget);
    },
  );

  it("follows the playhead through a request that has no place in the Script", () => {
    seedScript({
      utterances: longTranscript(),
      playheadSec: 0,
      transcriptFollowPlayhead: true,
    });
    useDawStore.setState({ stage: "edit", linkedReveal: null });
    render(<ScriptHost />);
    scrolling.calls.length = 0;
    act(() => {
      useDawStore
        .getState()
        .setSelection(
          { kind: "chapter", id: "Ch", time: 600.2 },
          { shownOn: ["timeline"] },
        );
      useDawStore.setState({ playheadSec: 600.2 });
    });
    expect(scrolling.reveals).toEqual([]);
    expect([...new Set(scrolling.calls)]).toEqual([600]);
  });

  it("yields to a request that has a place in the Script and reveals it instead", async () => {
    seedScript({
      utterances: longTranscript(),
      playheadSec: 0,
      transcriptFollowPlayhead: true,
    });
    useDawStore.setState({ stage: "edit", linkedReveal: null });
    render(<ScriptHost />);
    await waitFor(() => expect(hasWord("a0")).toBe(true));
    scrolling.calls.length = 0;
    act(() => {
      useDawStore.getState().setSelection(
        {
          kind: "transcriptRange",
          trackId: "host",
          startWordIndex: 350,
          endWordIndex: 351,
        },
        { shownOn: ["timeline"] },
      );
      useDawStore.getState().setPlayheadSec(350.2, "seek", { mergeSeek: true });
    });
    await waitFor(() => expect(scrolling.reveals.at(-1)).toEqual([700, 701]));
    expect(scrolling.calls).not.toContain(700);
  });

  it("keeps the window on the last word spoken when the playhead is in a pause", () => {
    seedScript({
      utterances: longTranscript(),
      playheadSec: 600.7,
      transcriptFollowPlayhead: true,
    });
    render(<ScriptHost />);
    expect(hasWord("a300")).toBe(true);
  });

  it("follows the playhead and moves the window with it", () => {
    seedScript({
      utterances: longTranscript(),
      playheadSec: 600.2,
      transcriptFollowPlayhead: true,
    });
    render(<ScriptHost />);
    expect(hasWord("a300")).toBe(true);
    expect(hasWord("a0")).toBe(false);
  });

  it("scrolls to the playhead word and follows again when the Edit stage is re-selected", () => {
    seedScript({
      utterances: longTranscript(),
      playheadSec: 600.2,
      transcriptFollowPlayhead: false,
    });
    render(<ScriptHost />);
    scrolling.calls.length = 0;
    let scrolled = false;
    act(() => {
      scrolled = playheadScrollRegistry.scrollAllToPlayhead();
    });
    expect(scrolled).toBe(true);
    expect(useDawStore.getState().transcriptFollowPlayhead).toBe(true);
    expect([...new Set(scrolling.calls)]).toEqual([600]);
  });

  it("keeps the words being read when the reader stops following the playhead", () => {
    seedScript({
      utterances: longTranscript(),
      playheadSec: 600.2,
      transcriptFollowPlayhead: true,
    });
    render(<ScriptHost />);
    expect(hasWord("a300")).toBe(true);
    act(() => useDawStore.getState().setTranscriptFollowPlayhead(false));
    expect(hasWord("a300")).toBe(true);
    expect(hasWord("a0")).toBe(false);
  });

  it("widens when a caret lands near the window's edge", () => {
    render(<ScriptHost />);
    expect(hasWord(`a${WINDOW_MARGIN + 20}`)).toBe(false);
    const last = (WINDOW_MARGIN + 1) * 2 - 1;
    act(() => lastProps.current?.onCaret?.(last, "key"));
    expect(hasWord(`a${WINDOW_MARGIN + 20}`)).toBe(true);
  });

  it("widens when a selection ends near the window's edge", () => {
    render(<ScriptHost />);
    const last = (WINDOW_MARGIN + 1) * 2 - 1;
    act(() =>
      lastProps.current?.onSelect?.({
        kind: "words",
        anchor: last - 1,
        head: last,
      }),
    );
    expect(hasWord(`a${WINDOW_MARGIN + 20}`)).toBe(true);
  });

  it("widens when the reader scrolls near the end of the body", () => {
    render(<ScriptHost />);
    const body = document.querySelector(".sys-script-body") as HTMLElement;
    Object.defineProperty(body, "scrollHeight", {
      value: 5000,
      configurable: true,
    });
    Object.defineProperty(body, "clientHeight", {
      value: 600,
      configurable: true,
    });
    body.scrollTop = 4300;
    fireEvent.scroll(body);
    expect(hasWord(`a${WINDOW_MARGIN + 20}`)).toBe(true);
  });

  it("puts a far jump's window around the target and never draws more than the cap", async () => {
    seedScript({ utterances: longTranscript(2000, [5, 1500]) });
    render(<ScriptHost />);
    const chip = screen.getByRole("button", { name: /unsure words, go to/ });
    await userEvent.click(chip);
    await userEvent.click(chip);
    expect(hasWord("a1500")).toBe(true);
    expect(hasWord("a0")).toBe(false);
    expect(drawnTurns()).toBeLessThanOrEqual(WINDOW_LIMIT);
    expect(drawnTurns()).toBeLessThanOrEqual(2 * WINDOW_MARGIN + 1);
  });

  it("drops the far end as the reader scrolls on, so the window stays capped", () => {
    seedScript({ utterances: longTranscript(2000) });
    render(<ScriptHost />);
    for (let n = 0; n < 12; n++) scrollBody(49500);
    expect(drawnTurns()).toBeLessThanOrEqual(WINDOW_LIMIT);
    expect(hasWord("a0")).toBe(false);
    expect(hasWord(`a${WINDOW_MARGIN * 12}`)).toBe(true);
  });

  it("drops the bottom when the reader scrolls back up", () => {
    seedScript({
      utterances: longTranscript(2000),
      playheadSec: 1200.2,
      transcriptFollowPlayhead: true,
    });
    render(<ScriptHost />);
    for (let n = 0; n < 2; n++) scrollBody(0);
    expect(drawnTurns()).toBeLessThanOrEqual(WINDOW_LIMIT);
    expect(hasWord("a600")).toBe(true);
    expect(hasWord(`a${600 + WINDOW_MARGIN}`)).toBe(false);
    expect(hasWord(`a${600 - WINDOW_MARGIN * 2}`)).toBe(true);
  });

  it("keeps the turn the reader is on where it was when turns are added above", () => {
    seedScript({
      utterances: longTranscript(2000),
      playheadSec: 1200.2,
      transcriptFollowPlayhead: true,
    });
    render(<ScriptHost />);
    // Each turn is 100px tall, laid out by its place among the drawn turns.
    const spy = vi
      .spyOn(HTMLElement.prototype, "getBoundingClientRect")
      .mockImplementation(function (this: HTMLElement) {
        const body = document.querySelector(".sys-script-body") as HTMLElement;
        if (this === body) return new DOMRect(0, 0, 400, 600);
        const turns = [...document.querySelectorAll(".sys-script-turn")];
        const at = turns.indexOf(this);
        return new DOMRect(0, at * 100 - body.scrollTop, 400, 100);
      });
    try {
      const before = [...document.querySelectorAll(".sys-script-turn")];
      const body = scrollBody(300);
      const after = [...document.querySelectorAll(".sys-script-turn")];
      const added = after.length - before.length;
      expect(added).toBeGreaterThan(0);
      // The turn that was third from the top is still at the same place.
      expect(body.scrollTop).toBe(300 + added * 100);
    } finally {
      spy.mockRestore();
    }
  });

  it("does not repeat an old scroll once a later widening happens", async () => {
    seedScript({ utterances: longTranscript(TURNS, [0, 350]) });
    render(<ScriptHost />);
    scrolling.miss = true;
    const chip = screen.getByRole("button", { name: /unsure words, go to/ });
    // Turn 0 is drawn already, so the miss changes nothing and must not wait for a later change.
    await userEvent.click(chip);
    const calls = scrolling.calls.length;
    scrolling.miss = false;
    scrollBody(49500);
    expect(scrolling.calls.length).toBe(calls);
  });

  async function jumpToLastUnsure() {
    const view = render(<ScriptHost />);
    const chip = screen.getByRole("button", { name: /unsure words, go to/ });
    await userEvent.click(chip);
    await userEvent.click(chip);
    expect(hasWord("a350")).toBe(true);
    expect(drawnTurns()).toBeGreaterThan(1);
    return view;
  }

  it("draws a window around the start when the transcript is replaced by a shorter one", async () => {
    const view = await jumpToLastUnsure();
    act(() => {
      seedScript({ utterances: longTranscript(200, []) });
    });
    view.rerender(<ScriptHost />);
    expect(drawnTurns()).toBeGreaterThan(WINDOW_MARGIN);
    expect(hasWord("a0")).toBe(true);
  });

  it("keeps the reader's place when the transcript loses a turn at the end", async () => {
    seedScript({ utterances: longTranscript(TURNS, [TURNS - 5]) });
    const view = render(<ScriptHost />);
    await userEvent.click(
      screen.getByRole("button", { name: /unsure word, go to/ }),
    );
    expect(hasWord(`a${TURNS - 5}`)).toBe(true);
    act(() => {
      seedScript({ utterances: longTranscript(TURNS - 1, []) });
    });
    view.rerender(<ScriptHost />);
    expect(hasWord(`a${TURNS - 5}`)).toBe(true);
    expect(hasWord("a0")).toBe(false);
  });

  it("keeps a normal window when the transcript is replaced by one that ends just past the window's start", async () => {
    const view = await jumpToLastUnsure();
    act(() => {
      seedScript({ utterances: longTranscript(311, []) });
    });
    view.rerender(<ScriptHost />);
    expect(drawnTurns()).toBeGreaterThan(WINDOW_MARGIN);
    expect(hasWord("a310")).toBe(true);
  });

  it("shows the window around the start after the transcript shrinks below the reader's window and regrows", async () => {
    const view = await jumpToLastUnsure();
    act(() => {
      seedScript({ utterances: longTranscript(300, []) });
    });
    view.rerender(<ScriptHost />);
    act(() => {
      seedScript({ utterances: longTranscript(400, []) });
    });
    view.rerender(<ScriptHost />);
    expect(hasWord("a0")).toBe(true);
    expect(hasWord("a350")).toBe(false);
  });

  it("keeps the slid window the reader last saw when the transcript regrows", async () => {
    const view = await jumpToLastUnsure();
    act(() => {
      seedScript({ utterances: longTranscript(360, []) });
    });
    view.rerender(<ScriptHost />);
    act(() => {
      seedScript({ utterances: longTranscript(400, []) });
    });
    view.rerender(<ScriptHost />);
    expect(hasWord("a359")).toBe(true);
    expect(hasWord("a279")).toBe(true);
    expect(hasWord("a390")).toBe(false);
  });

  it("draws a window around the start when the transcript shrinks to a short one and regrows", async () => {
    const view = await jumpToLastUnsure();
    act(() => {
      seedScript({ utterances: longTranscript(100, []) });
    });
    view.rerender(<ScriptHost />);
    act(() => {
      seedScript({ utterances: longTranscript(400, []) });
    });
    view.rerender(<ScriptHost />);
    expect(hasWord("a0")).toBe(true);
    expect(hasWord("a350")).toBe(false);
  });

  async function jumpWithinCap() {
    seedScript({ utterances: longTranscript(TURNS, [5, 100]) });
    const view = render(<ScriptHost />);
    const chip = screen.getByRole("button", { name: /unsure words, go to/ });
    await userEvent.click(chip);
    await userEvent.click(chip);
    expect(hasWord("a100")).toBe(true);
    return view;
  }

  it("draws a window around the start when the transcript shrinks to exactly the cap and regrows", async () => {
    const view = await jumpWithinCap();
    act(() => {
      seedScript({ utterances: longTranscript(WINDOW_LIMIT, []) });
    });
    view.rerender(<ScriptHost />);
    act(() => {
      seedScript({ utterances: longTranscript(TURNS, []) });
    });
    view.rerender(<ScriptHost />);
    expect(hasWord("a0")).toBe(true);
    expect(hasWord("a100")).toBe(false);
  });

  it("keeps the reader's window when the transcript shrinks to one turn over the cap and regrows", async () => {
    const view = await jumpWithinCap();
    act(() => {
      seedScript({ utterances: longTranscript(WINDOW_LIMIT + 1, []) });
    });
    view.rerender(<ScriptHost />);
    act(() => {
      seedScript({ utterances: longTranscript(TURNS, []) });
    });
    view.rerender(<ScriptHost />);
    expect(hasWord("a100")).toBe(true);
    expect(hasWord("a0")).toBe(false);
  });

  it("keeps the reader's window when the transcript is replaced by one that still covers it", async () => {
    const view = await jumpToLastUnsure();
    act(() => {
      seedScript({ utterances: longTranscript(400, []) });
    });
    view.rerender(<ScriptHost />);
    expect(hasWord("a350")).toBe(true);
  });

  it("binds the body's scroll again when the pane turns from loading to ready", () => {
    setTranscriptLoading(true);
    render(<ScriptHost />);
    act(() => setTranscriptLoading(false));
    expect(hasWord(`a${WINDOW_MARGIN + 20}`)).toBe(false);
    scrollBody(49500);
    expect(hasWord(`a${WINDOW_MARGIN + 20}`)).toBe(true);
  });

  it("keeps the body's scroll bound through a StrictMode remount", () => {
    render(
      <StrictMode>
        <ScriptHost />
      </StrictMode>,
    );
    expect(hasWord(`a${WINDOW_MARGIN + 20}`)).toBe(false);
    scrollBody(49500);
    expect(hasWord(`a${WINDOW_MARGIN + 20}`)).toBe(true);
  });

  it("leaves the window alone for a word the pane cannot draw when its turn is already drawn", async () => {
    render(<ScriptHost />);
    scrolling.miss = true;
    const chip = screen.getByRole("button", { name: /unsure words, go to/ });
    // Turn 5 is drawn, but the pane says no (a cut word, say): widening cannot help.
    await userEvent.click(chip);
    expect(scrolling.calls.length).toBeGreaterThan(0);
    expect(hasWord(`a${WINDOW_MARGIN + 5}`)).toBe(false);
  });

  it("shows everything of a short transcript", () => {
    seedScript();
    render(<ScriptHost />);
    expect(has("Hello")).toBe(true);
  });
});
