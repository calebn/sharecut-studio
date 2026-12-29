import { render, screen } from "@testing-library/react";
import { describe, expect, it, vi } from "vitest";
import { expectTip } from "../test/expectTip";
import type { ScriptPaneProps } from "./ScriptPane";
import { ScriptPane } from "./ScriptPane";
import {
  CUT,
  MUTED,
  patchWords,
  SCRIPT_TURNS,
  spanPatch,
  suggestedMark,
} from "./scriptFixtures";

// A word renders once per call of wordLabel, so the calls count word renders.
const labelled = vi.hoisted(() => ({ calls: [] as string[] }));
vi.mock("./scriptPieces", async (importOriginal) => {
  const actual = await importOriginal<typeof import("./scriptPieces")>();
  return {
    ...actual,
    wordLabel: (...args: Parameters<typeof actual.wordLabel>) => {
      labelled.calls.push(args[0].text);
      return actual.wordLabel(...args);
    },
  };
});

const TURNS = patchWords(SCRIPT_TURNS, {
  ...spanPatch(46, 48, { mark: CUT }),
  ...spanPatch(31, 32, { mark: suggestedMark("s1") }),
});

// New function identities on every render, as an inline host would pass them.
const props = (over: Partial<ScriptPaneProps> = {}): ScriptPaneProps => ({
  turns: TURNS,
  onCaret: () => {},
  onSelect: () => {},
  onSeek: () => {},
  onSeamSelect: () => {},
  onSuggestionSelect: () => {},
  ...over,
});

describe("ScriptPane refreshing", () => {
  it("marks the Script busy without an announcement, and clears it", () => {
    const { container, rerender } = render(
      <ScriptPane {...props({ busy: true })} />,
    );
    const section = container.querySelector(".sys-script");
    expect(section).toHaveAttribute("aria-busy", "true");
    expect(container.querySelector("[aria-live]:not(:empty)")).toBeNull();
    rerender(<ScriptPane {...props({ busy: false })} />);
    expect(container.querySelector(".sys-script")).toBe(section);
    expect(section).not.toHaveAttribute("aria-busy");
  });

  it("draws a settling line as bars and a hidden note, with no word to reach", () => {
    const settling = {
      id: "settling",
      speakerId: "x",
      speaker: { name: "Sam", colorIndex: 2 },
      time: "1:00",
      words: [],
      settling: [5, 3],
    };
    const { container } = render(
      <ScriptPane {...props({ turns: [settling, ...TURNS] })} />,
    );
    const turn = container.querySelector(
      '[data-turn-id="settling"]',
    ) as HTMLElement;
    const bars = turn.querySelectorAll(".sys-script-settling-bar");
    expect(
      [...bars].map((bar) =>
        (bar as HTMLElement).style.getPropertyValue("--sys-settling-chars"),
      ),
    ).toEqual(["5", "3"]);
    expect(bars[0]?.parentElement).toHaveAttribute("aria-hidden", "true");
    expect(turn.textContent).toContain("Updating this line");
    expect(turn.querySelector("[data-stop]")).toBeNull();
  });

  it("keeps a turn's word nodes when an earlier turn is removed and its words are renumbered", () => {
    const turn = (id: string, firstIndex: number, texts: string[]) => ({
      id,
      speakerId: "a",
      speaker: { name: "Ann", colorIndex: 0 },
      time: "0:00",
      words: texts.map((text, at) => ({
        index: firstIndex + at,
        key: `${id}:${at}`,
        text,
      })),
    });
    const { rerender } = render(
      <ScriptPane
        {...props({
          turns: [
            turn("a", 0, ["one", "two"]),
            turn("b", 2, ["three", "four"]),
          ],
        })}
      />,
    );
    const three = document.querySelector('[data-word-key="b:0"]');
    rerender(
      <ScriptPane {...props({ turns: [turn("b", 0, ["three", "four"])] })} />,
    );
    expect(document.querySelector('[data-word-key="b:0"]')).toBe(three);
  });
});

describe("ScriptPane renders", () => {
  it("draws every word of 54 once on mount", () => {
    labelled.calls = [];
    render(<ScriptPane {...props()} />);
    expect(labelled.calls).toHaveLength(49);
  });

  it("re-renders only the old and the new playing word on a playhead tick", () => {
    const { rerender } = render(<ScriptPane {...props({ playing: 3 })} />);
    labelled.calls = [];
    rerender(<ScriptPane {...props({ playing: 4 })} />);
    expect(labelled.calls).toEqual(["the", "show."]);
    labelled.calls = [];
    rerender(<ScriptPane {...props({ playing: 22 })} />);
    expect(labelled.calls).toEqual(["show.", "having"]);
    labelled.calls = [];
    rerender(<ScriptPane {...props({ playing: [22, 52] })} />);
    expect(labelled.calls).toEqual(["buy"]);
  });

  it("re-renders only the words whose selection changed", () => {
    const { rerender } = render(
      <ScriptPane
        {...props({ selection: { kind: "words", anchor: 12, head: 13 } })}
      />,
    );
    labelled.calls = [];
    rerender(
      <ScriptPane
        {...props({ selection: { kind: "words", anchor: 12, head: 14 } })}
      />,
    );
    expect(labelled.calls).toEqual(["can"]);
  });

  it("leaves the words alone when the host passes new handlers and the same data", () => {
    const { rerender } = render(<ScriptPane {...props({ playing: 3 })} />);
    labelled.calls = [];
    rerender(<ScriptPane {...props({ playing: 3 })} />);
    expect(labelled.calls).toEqual([]);
  });
});

describe("ScriptPane hallucination marker", () => {
  const TIP = "Possible transcription with no matching speech";
  const flagged = patchWords(SCRIPT_TURNS, { 26: { hallucination: true } });

  it("marks a flagged word with the attribute, the title and the aria note", () => {
    const { container } = render(<ScriptPane {...props({ turns: flagged })} />);
    const marked = container.querySelectorAll("[data-hallucination]");
    expect(marked).toHaveLength(1);
    const word = marked[0] as HTMLElement;
    expectTip(word, TIP);
    expect(word).toHaveAttribute(
      "aria-label",
      `${word.textContent} (possible transcription with no matching speech)`,
    );
    expect(word).not.toHaveAttribute("data-unsure");
    expect(container.querySelectorAll("[data-tip]")).toHaveLength(1);
  });

  it("leaves the unsure count alone when a word is only flagged", () => {
    const unsureOnly = patchWords(SCRIPT_TURNS, {
      10: { lowConfidence: true },
    });
    const both = patchWords(unsureOnly, { 26: { hallucination: true } });
    const label = (turns: ScriptPaneProps["turns"]) => {
      const { container, unmount } = render(
        <ScriptPane {...props({ turns, onNextUnsure: () => {} })} />,
      );
      const tool = container.querySelector(".sys-script-unsure");
      const text = tool?.getAttribute("aria-label") ?? null;
      const shown = tool?.textContent ?? null;
      unmount();
      return { text, shown };
    };
    const base = label(unsureOnly);
    expect(base.text).toBe("1 unsure word, go to the next");
    expect(label(both)).toEqual(base);
    expect(label(flagged)).toEqual({ text: null, shown: null });
  });

  it("keeps the mark on a flagged word that is also selected", () => {
    const { container } = render(
      <ScriptPane
        {...props({
          turns: flagged,
          selection: { kind: "words", anchor: 26, head: 26 },
        })}
      />,
    );
    const word = container.querySelector("[data-hallucination]") as HTMLElement;
    expect(word).toHaveAttribute("data-selected");
    expectTip(word, TIP);
  });

  it("names both notes when a word is also unsure", () => {
    const { container } = render(
      <ScriptPane
        {...props({
          turns: patchWords(SCRIPT_TURNS, {
            26: { hallucination: true, lowConfidence: true },
          }),
        })}
      />,
    );
    const word = container.querySelector("[data-hallucination]") as HTMLElement;
    expect(word).toHaveAttribute("data-unsure");
    expect(word).toHaveAttribute(
      "aria-label",
      `${word.textContent} (unsure, possible transcription with no matching speech)`,
    );
  });
});

describe("ScriptPane locked marker", () => {
  const LOCK_TIP =
    "Suppression locked: set directly, not by a heuristic pass. Reconcile and auto-suppress leave it alone.";
  const HALLUCINATION_TIP = "Possible transcription with no matching speech";
  const locked = patchWords(SCRIPT_TURNS, { 37: { locked: true } });

  it("marks a locked word with the attribute, the title, the aria note and one glyph", () => {
    const { container } = render(<ScriptPane {...props({ turns: locked })} />);
    const marked = container.querySelectorAll("[data-locked]");
    expect(marked).toHaveLength(1);
    const word = marked[0] as HTMLElement;
    expectTip(word, LOCK_TIP);
    expect(word).toHaveAttribute(
      "aria-label",
      `${word.textContent} (suppression locked)`,
    );
    expect(
      word.querySelectorAll('svg.sys-script-lock[aria-hidden="true"]'),
    ).toHaveLength(1);
    expect(word.textContent).toBe("found");
    expect(container.querySelectorAll("[data-tip]")).toHaveLength(1);
  });

  it("keeps a muted run one run when one of its words is locked", () => {
    const { container } = render(
      <ScriptPane
        {...props({
          turns: patchWords(SCRIPT_TURNS, {
            ...spanPatch(12, 14, { mark: MUTED }),
            13: { mark: MUTED, locked: true },
          }),
        })}
      />,
    );
    expect(container.querySelectorAll(".sys-script-muted")).toHaveLength(1);
    expect(container.querySelectorAll("[data-locked]")).toHaveLength(1);
    expect(container.querySelectorAll(".sys-script-muted > svg")).toHaveLength(
      1,
    );
    expect(
      container.querySelector("[data-locked]")?.getAttribute("aria-label"),
    ).toMatch(/\(muted, suppression locked\)$/);
  });

  it("gives both tips and both notes to a locked word that is also flagged", () => {
    const { container } = render(
      <ScriptPane
        {...props({
          turns: patchWords(SCRIPT_TURNS, {
            26: { locked: true, hallucination: true },
          }),
        })}
      />,
    );
    const word = container.querySelector("[data-locked]") as HTMLElement;
    expect(word).toHaveAttribute("data-hallucination");
    expectTip(word, `${LOCK_TIP}\n${HALLUCINATION_TIP}`);
    expect(word).toHaveAttribute(
      "aria-label",
      `${word.textContent} (suppression locked, possible transcription with no matching speech)`,
    );
  });

  it("gives an unlocked word no attribute and no glyph", () => {
    const { container } = render(<ScriptPane {...props()} />);
    expect(container.querySelector("[data-locked]")).toBeNull();
    expect(container.querySelector(".sys-script-lock")).toBeNull();
  });
});

describe("ScriptPane muted track", () => {
  const muted = SCRIPT_TURNS.map((turn) =>
    turn.speakerId === "anneke" ? { ...turn, trackMuted: true as const } : turn,
  );

  it("marks the muted turns, names them and notes one per drawn margin", () => {
    const { container } = render(
      <ScriptPane {...props({ turns: muted, onSpeaker: () => {} })} />,
    );
    const turns = container.querySelectorAll("[data-track-muted]");
    expect(turns).toHaveLength(2);
    expect(
      screen.getByRole("group", { name: "Anneke (muted), 12:19" }),
    ).toBeInTheDocument();
    const notes = container.querySelectorAll(".sys-script-track-muted");
    expect(notes).toHaveLength(1);
    expect(notes[0]).toHaveAttribute("aria-hidden", "true");
    expect(
      screen.getByRole("button", {
        name: "Anneke de Vries (muted), change speaker",
      }),
    ).toBeInTheDocument();
    expect(
      screen.getAllByRole("button", { name: "Maya Okafor, change speaker" })
        .length,
    ).toBeGreaterThan(0);
  });

  it("keeps a muted word drawn inside a muted turn", () => {
    const turns = patchWords(muted, spanPatch(22, 23, { mark: MUTED }));
    const { container } = render(<ScriptPane {...props({ turns })} />);
    expect(
      container.querySelector(
        "[data-track-muted] .sys-script-word[data-state='muted']",
      ),
    ).not.toBeNull();
  });

  it("draws one note beside a read-only speaker", () => {
    const { container } = render(<ScriptPane {...props({ turns: muted })} />);
    expect(
      container.querySelectorAll("button.sys-script-speaker"),
    ).toHaveLength(0);
    const notes = container.querySelectorAll(".sys-script-track-muted");
    expect(notes).toHaveLength(1);
    expect(notes[0]).toHaveAttribute("aria-hidden", "true");
    expect(notes[0]?.textContent).toBe("(muted)");
  });
});

describe("ScriptPane spaces between words", () => {
  const drawn = (texts: string[], over: Partial<ScriptPaneProps> = {}) => {
    const { container } = render(
      <ScriptPane
        {...props({
          turns: [
            {
              id: "t",
              speakerId: "x",
              speaker: { name: "Sam", colorIndex: 2 },
              time: "1:00",
              words: texts.map((text, index) => ({ index, text })),
            },
          ],
          ...over,
        })}
      />,
    );
    return container.querySelector(".sys-script-text") as HTMLElement;
  };

  it("draws Chinese without spaces, with a place to wrap between two words", () => {
    const text = drawn(["我", "们", "用", "iPhone", "拍"], {
      selection: { kind: "words", anchor: 0, head: 4 },
    });
    expect(text.textContent).toBe("我们用 iPhone 拍");
    expect(text.querySelectorAll("wbr")).toHaveLength(2);
    expect(
      text.querySelectorAll(".sys-script-gap[data-selected]"),
    ).toHaveLength(2);
  });

  it("draws English as it was, a gap with a space between two words", () => {
    const text = drawn(["So,", "you", "know"]);
    expect(text.querySelector("wbr")).toBeNull();
    expect(
      [...text.querySelectorAll(".sys-script-gap")].map((el) => el.outerHTML),
    ).toEqual(Array(2).fill('<span class="sys-script-gap"> </span>'));
  });
});
