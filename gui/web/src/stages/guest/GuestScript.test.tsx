import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import { WINDOW_LIMIT } from "../../stage/edit/script/useScriptWindow";
import { guestScriptOf } from "../../stage/hosts/guestScript";
import { SCRIPT_TURNS } from "../../system/scriptFixtures";
import { NEAREST, probeScript } from "../../system/scriptScrollProbe";
import { GuestScript, type GuestScriptProps } from "./GuestScript";
import { GUEST_SCRIPT, WORD_STARTS } from "./guestFixture";
import { type GuestReading, useGuestReading } from "./useGuestReading";

function setup(props: Partial<GuestScriptProps> = {}) {
  const onSeek = vi.fn();
  render(
    <GuestScript
      guest="suggester"
      layout="desktop"
      script={GUEST_SCRIPT}
      playing={2}
      onSeek={onSeek}
      {...props}
    />,
  );
  return { onSeek };
}

describe("GuestScript", () => {
  it("passes the guest label through to the pane", () => {
    const { unmount } = render(
      <GuestScript
        guest="viewer"
        layout="desktop"
        script={GUEST_SCRIPT}
        playing={undefined}
        onSeek={vi.fn()}
      />,
    );
    expect(screen.getByText("Read only")).toBeInTheDocument();
    unmount();
    setup();
    expect(
      screen.getByText("You can comment and suggest edits"),
    ).toBeInTheDocument();
  });

  it("labels a frozen Commenter's Script a published copy", () => {
    setup({ guest: "publishedCommenter" });
    expect(
      screen.getByText("Published copy · you can comment"),
    ).toBeInTheDocument();
  });

  it("draws no caption or header on a phone link that cannot select, where the Role chip says what it allows", () => {
    setup({ guest: "commenter", layout: "phone" });
    expect(screen.queryByText("Read only · you can comment")).toBeNull();
    expect(document.querySelector(".sys-script-header")).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Follow the playhead" }),
    ).toBeNull();
  });

  it("keeps the header on a phone link that may select, with the pin and Clear selection but without the label the Role chip already says", () => {
    setup({
      layout: "phone",
      selection: { kind: "words", anchor: 1, head: 2 },
      onSelect: vi.fn(),
      onClearSelection: vi.fn(),
    });
    expect(document.querySelector(".sys-script-header")).not.toBeNull();
    expect(
      screen.getByRole("button", { name: "Follow the playhead" }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Clear selection" }),
    ).toBeInTheDocument();
    expect(screen.queryByText("You can comment and suggest edits")).toBeNull();
  });

  it("keeps a Viewer's Read only label on a phone, which has no Role chip to say it", () => {
    setup({ guest: "viewer", layout: "phone" });
    expect(screen.getByText("Read only")).toBeInTheDocument();
  });

  it("reads only without selection props: no selected state", () => {
    setup({ selection: undefined });
    expect(document.querySelector("[aria-selected]")).toBeNull();
    expect(document.querySelector("[data-selected]")).toBeNull();
  });

  it("forwards selection, select and clear to the pane", async () => {
    const onSelect = vi.fn();
    const onClearSelection = vi.fn();
    setup({
      selection: { kind: "words", anchor: 1, head: 2 },
      onSelect,
      onClearSelection,
    });
    expect(
      document.querySelectorAll("[data-selected].sys-script-word"),
    ).toHaveLength(2);
    const third = document.querySelector('[data-stop="3"]') as HTMLElement;
    fireEvent.keyDown(third, { key: "Escape" });
    expect(onClearSelection).toHaveBeenCalledOnce();
    await userEvent.dblClick(third);
    expect(onSelect).toHaveBeenCalledExactlyOnceWith({
      kind: "words",
      anchor: 3,
      head: 3,
    });
  });

  it("Enter on a selected word seeks to the selection's start, and on another word seeks and selects it", () => {
    const onSelect = vi.fn();
    const { onSeek } = setup({
      selection: { kind: "words", anchor: 2, head: 3 },
      onSelect,
      onClearSelection: vi.fn(),
    });
    const stop = (n: number) =>
      document.querySelector(`[data-stop="${n}"]`) as HTMLElement;
    fireEvent.keyDown(stop(3), { key: "Enter" });
    expect(onSeek).toHaveBeenCalledExactlyOnceWith(WORD_STARTS[2]);
    onSeek.mockClear();
    fireEvent.keyDown(stop(5), { key: "Enter" });
    expect(onSeek).toHaveBeenCalledExactlyOnceWith(WORD_STARTS[5]);
    expect(onSelect).toHaveBeenCalledWith({
      kind: "words",
      anchor: 5,
      head: 5,
    });
  });

  it("marks the playing words", () => {
    setup({ playing: [1, 3] });
    expect(document.querySelectorAll("[data-playing]")).toHaveLength(2);
  });

  it("does nothing when a word with no known time is tapped", async () => {
    const { onSeek } = setup({
      script: {
        ...GUEST_SCRIPT,
        wordStarts: WORD_STARTS.map((start, index) =>
          index === 1 ? null : start,
        ),
      },
    });
    const held = SCRIPT_TURNS[0]?.words[1];
    await userEvent.click(
      screen.getByRole("button", { name: held?.text as string }),
    );
    expect(onSeek).not.toHaveBeenCalled();
    const live = SCRIPT_TURNS[0]?.words[2];
    await userEvent.click(
      screen.getByRole("button", { name: live?.text as string }),
    );
    expect(onSeek).toHaveBeenCalledExactlyOnceWith(WORD_STARTS[2]);
  });

  it("seeks to the start of the clicked word", async () => {
    const { onSeek } = setup();
    const first = SCRIPT_TURNS[0]?.words[1];
    await userEvent.click(
      screen.getByRole("button", { name: first?.text as string }),
    );
    expect(onSeek).toHaveBeenCalledExactlyOnceWith(WORD_STARTS[1]);
  });

  it("stops following on scroll, and Back to playhead scrolls to the word and follows again", async () => {
    const scroll = vi.fn();
    window.HTMLElement.prototype.scrollIntoView = scroll;
    setup();
    const body = document.querySelector(".sys-script-body") as HTMLElement;
    expect(
      screen.queryByRole("button", { name: /Back to playhead/ }),
    ).toBeNull();
    Object.defineProperty(body, "scrollHeight", {
      configurable: true,
      value: 10000,
    });
    body.scrollTop = 2000;
    fireEvent.wheel(body, { deltaY: 2000 });
    fireEvent.scroll(body);
    scroll.mockClear();
    await userEvent.click(
      screen.getByRole("button", { name: /Back to playhead/ }),
    );
    expect(scroll).not.toHaveBeenCalled();
    expect(
      screen.queryByRole("button", { name: /Back to playhead/ }),
    ).toBeNull();
  });

  it("follows by scrolling only the Script body, never an ancestor", () => {
    const scroll = vi.fn();
    const saved = Object.getOwnPropertyDescriptor(
      Element.prototype,
      "scrollIntoView",
    );
    Element.prototype.scrollIntoView = scroll;
    const html = window.HTMLElement.prototype as { scrollIntoView?: unknown };
    html.scrollIntoView = scroll;
    const rect = (top: number, height: number) =>
      ({ top, height, bottom: top + height }) as DOMRect;
    const rectSpy = vi
      .spyOn(Element.prototype, "getBoundingClientRect")
      .mockImplementation(function (this: Element) {
        if (this.classList.contains("sys-script-body")) return rect(100, 200);
        return this.getAttribute("data-playing") !== null
          ? rect(position, 20)
          : rect(0, 0);
      });
    let position = 400;
    try {
      const view = render(
        <GuestScript
          guest="suggester"
          layout="desktop"
          script={GUEST_SCRIPT}
          playing={1}
          onSeek={vi.fn()}
        />,
      );
      const body = document.querySelector(".sys-script-body") as HTMLElement;
      Object.defineProperty(body, "clientHeight", {
        configurable: true,
        value: 200,
      });
      body.scrollTop = 0;
      view.rerender(
        <GuestScript
          guest="suggester"
          layout="desktop"
          script={GUEST_SCRIPT}
          playing={2}
          onSeek={vi.fn()}
        />,
      );
      expect(body.scrollTop).toBe(120);
      position = 50;
      body.scrollTop = 500;
      view.rerender(
        <GuestScript
          guest="suggester"
          layout="desktop"
          script={GUEST_SCRIPT}
          playing={3}
          onSeek={vi.fn()}
        />,
      );
      expect(body.scrollTop).toBe(450);
      expect(scroll).not.toHaveBeenCalled();
    } finally {
      if (saved)
        Object.defineProperty(Element.prototype, "scrollIntoView", saved);
      else Reflect.deleteProperty(Element.prototype, "scrollIntoView");
      Reflect.deleteProperty(html, "scrollIntoView");
      rectSpy.mockRestore();
    }
  });

  it("tells a guest when every word is cut, and when there is no transcript", () => {
    const { unmount } = render(
      <GuestScript
        guest="viewer"
        layout="desktop"
        script={{ ...guestScriptOf([]), empty: "cut" }}
        playing={undefined}
        onSeek={vi.fn()}
      />,
    );
    expect(
      screen.getByText("Every word of this version has been cut or ignored."),
    ).toBeInTheDocument();
    unmount();
    setup({ script: guestScriptOf([]) });
    expect(
      screen.getByText("The host has not made a transcript of this version."),
    ).toBeInTheDocument();
  });
});

describe("GuestScript following", () => {
  let probe: ReturnType<typeof probeScript> | undefined;
  afterEach(() => probe?.restore());
  const textOf = (index: number) =>
    SCRIPT_TURNS.flatMap((turn) => turn.words).find((w) => w.index === index)
      ?.text;
  const view = (props: Partial<GuestScriptProps> = {}) => {
    const rendered = (extra: Partial<GuestScriptProps>) => (
      <GuestScript
        guest="suggester"
        layout="desktop"
        script={GUEST_SCRIPT}
        playing={1}
        onSeek={vi.fn()}
        {...props}
        {...extra}
      />
    );
    const { rerender } = render(rendered({}));
    const body = document.querySelector(".sys-script-body") as HTMLElement;
    probe = probeScript(body);
    return {
      body,
      rerender: (extra: Partial<GuestScriptProps>) => rerender(rendered(extra)),
    };
  };
  const scrollAway = (body: HTMLElement) => {
    Object.defineProperty(body, "scrollHeight", {
      configurable: true,
      value: 10000,
    });
    body.scrollTop = 2000;
    fireEvent.wheel(body, { deltaY: 2000 });
    fireEvent.scroll(body);
  };

  it("follows the lowest-indexed word when two overlapping words play", () => {
    expect(textOf(1)).not.toBe(textOf(3));
    const { rerender } = view({ playing: undefined });
    probe?.clear();
    rerender({ playing: [1, 3] });
    expect(probe?.calls).toEqual([[textOf(1), NEAREST]]);
  });

  it("follows a lone playing number the same way", () => {
    const { rerender } = view({ playing: undefined });
    probe?.clear();
    rerender({ playing: 3 });
    expect(probe?.calls).toEqual([[textOf(3), NEAREST]]);
  });

  it("follows the playhead word when nothing is playing", () => {
    const { rerender } = view({ playing: undefined });
    probe?.clear();
    rerender({ playing: undefined, playheadWord: 3 });
    expect(probe?.calls).toEqual([[textOf(3), NEAREST]]);
  });

  it("neither scrolls to word 0 nor offers Back to playhead before the first word", () => {
    const { rerender, body } = view();
    probe?.clear();
    rerender({ playing: undefined, playheadWord: undefined });
    expect(probe?.calls).toEqual([]);
    scrollAway(body);
    expect(
      screen.queryByRole("button", { name: /Back to playhead/ }),
    ).toBeNull();
  });

  it("scrolls to the playing word when Follow is switched back on, playhead unchanged", async () => {
    const { body } = view();
    scrollAway(body);
    const toggle = screen.getByRole("button", { name: "Follow the playhead" });
    expect(toggle).toHaveAttribute("aria-pressed", "false");
    probe?.clear();
    await userEvent.click(toggle);
    expect(toggle).toHaveAttribute("aria-pressed", "true");
    expect(probe?.calls).toEqual([[textOf(1), NEAREST]]);
  });

  it("does not scroll while lines are refreshing, and scrolls to the playing word when they land", () => {
    const { rerender } = view({ playing: undefined, refreshing: true });
    probe?.clear();
    rerender({ playing: 3, refreshing: true });
    expect(probe?.calls).toEqual([]);
    expect(
      document.querySelector(".sys-script[aria-busy='true']"),
    ).not.toBeNull();
    rerender({ playing: 3, refreshing: false });
    expect(probe?.calls).toEqual([[textOf(3), NEAREST]]);
    expect(document.querySelector(".sys-script[aria-busy]")).toBeNull();
  });

  it("tells its host when the guest scrolls the Script themselves", () => {
    const onUserScroll = vi.fn();
    const { body } = view({ onUserScroll });
    fireEvent.scroll(body);
    expect(onUserScroll).not.toHaveBeenCalled();
    scrollAway(body);
    expect(onUserScroll).toHaveBeenCalledOnce();
  });

  it.each([
    ["unplaced", "The words of this version are not on the timeline yet."],
    ["untimed", "The transcript of this version has no word timings yet."],
  ] as const)(
    "says the right thing for an empty %s transcript",
    (empty, text) => {
      render(
        <GuestScript
          guest="viewer"
          layout="desktop"
          script={{ ...guestScriptOf([]), empty }}
          playing={undefined}
          onSeek={vi.fn()}
        />,
      );
      expect(screen.getByText(text)).toBeInTheDocument();
    },
  );
});

describe("GuestScript windowing", () => {
  function longGuestScript(turnCount = 400) {
    return guestScriptOf(
      Array.from({ length: turnCount }, (_, n) => ({
        kind: "live" as const,
        utterance: {
          track_id: n % 2 === 0 ? "host" : "guest",
          source_id: null,
          speaker: n % 2 === 0 ? "Maya" : "Anneke",
          start: n * 2,
          end: n * 2 + 1.5,
          text: `a${n} b${n}`,
          timeline_start: n * 2,
          words: [
            {
              text: `a${n}`,
              start: n * 2,
              end: n * 2 + 0.5,
              timeline_start: n * 2,
              timeline_end: n * 2 + 0.5,
              mappable: true,
              word_index: n * 2,
            },
            {
              text: `b${n}`,
              start: n * 2 + 0.6,
              end: n * 2 + 1.2,
              timeline_start: n * 2 + 0.6,
              timeline_end: n * 2 + 1.2,
              mappable: true,
              word_index: n * 2 + 1,
            },
          ],
        },
      })),
    );
  }

  it("mounts only a bounded window for a 400-turn transcript while following and selecting cleanly", async () => {
    const longScript = longGuestScript(400);
    const onSelect = vi.fn();
    const { rerender } = render(
      <GuestScript
        guest="suggester"
        layout="desktop"
        script={longScript}
        playing={0}
        onSeek={vi.fn()}
        onSelect={onSelect}
        onClearSelection={vi.fn()}
      />,
    );
    const mountedInitial = document.querySelectorAll(".sys-script-turn").length;
    expect(mountedInitial).toBeLessThanOrEqual(WINDOW_LIMIT);
    expect(mountedInitial).toBeGreaterThan(0);
    expect(document.querySelector('[data-stop="700"]')).toBeNull();

    // Follow a word in turn 350 (word index 700): shifts the window and marks it playing.
    rerender(
      <GuestScript
        guest="suggester"
        layout="desktop"
        script={longScript}
        playing={700}
        onSeek={vi.fn()}
        onSelect={onSelect}
        onClearSelection={vi.fn()}
      />,
    );
    expect(
      document.querySelectorAll(".sys-script-turn").length,
    ).toBeLessThanOrEqual(WINDOW_LIMIT);
    const active = document.querySelector('[data-stop="700"]') as HTMLElement;
    expect(active).not.toBeNull();
    expect(active).toHaveAttribute("data-playing");

    await userEvent.dblClick(active);
    expect(onSelect).toHaveBeenCalledExactlyOnceWith({
      kind: "words",
      anchor: 700,
      head: 700,
    });
  });

  it("widens the window on unshifted keyboard caret navigation for a read-only viewer guest", () => {
    const longScript = longGuestScript(400);
    render(
      <GuestScript
        guest="viewer"
        layout="desktop"
        script={longScript}
        playing={0}
        onSeek={vi.fn()}
      />,
    );
    expect(document.querySelector('[data-stop="100"]')).toBeNull();
    const edgeWord = document.querySelector('[data-stop="74"]') as HTMLElement;
    expect(edgeWord).not.toBeNull();
    edgeWord.focus();
    fireEvent.keyDown(edgeWord, { key: "ArrowRight" });
    expect(document.querySelector('[data-stop="100"]')).not.toBeNull();
    expect(
      document.querySelectorAll(".sys-script-turn").length,
    ).toBeLessThanOrEqual(WINDOW_LIMIT);
  });

  it("preserves a paused guest bookmark beyond turn 40 across remount and transcript shrink", () => {
    const longScript = longGuestScript(400);
    let lifted: GuestReading | undefined;
    function Harness({
      mounted,
      script,
    }: {
      mounted: boolean;
      script: ReturnType<typeof longGuestScript>;
    }) {
      const reading = useGuestReading();
      lifted = reading;
      if (!mounted) return null;
      return (
        <GuestScript
          guest="viewer"
          layout="desktop"
          script={script}
          playing={0}
          onSeek={vi.fn()}
          reading={reading}
        />
      );
    }
    const { rerender } = render(<Harness mounted script={longScript} />);
    act(() => {
      lifted!.setFollowing(false);
      lifted!.capture(
        {
          kind: "word",
          index: 600,
          offset: 24,
          fallbackTop: 1200,
          turns: longScript.turns,
        },
        longScript,
      );
    });
    rerender(<Harness mounted={false} script={longScript} />);
    expect(document.querySelector(".sys-script-turn")).toBeNull();

    rerender(<Harness mounted script={longScript} />);
    expect(document.querySelector('[data-stop="600"]')).not.toBeNull();
    expect(
      document.querySelectorAll(".sys-script-turn").length,
    ).toBeLessThanOrEqual(WINDOW_LIMIT);

    // Shrink the transcript below the current window's start (turn 260) while paused:
    // rebuilds around the rebased bookmark instead of jumping back to turn 0.
    const shorterScript = longGuestScript(200);
    act(() => {
      lifted!.capture(
        {
          kind: "word",
          index: 350,
          offset: 16,
          fallbackTop: 700,
          turns: shorterScript.turns,
        },
        shorterScript,
      );
    });
    rerender(<Harness mounted script={shorterScript} />);
    expect(document.querySelector('[data-stop="350"]')).not.toBeNull();
  });
});
