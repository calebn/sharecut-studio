import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useContext, useLayoutEffect, useRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../.storybook/preview";
import { expectNoA11yViolations } from "../test/a11y";
import { barScene, EDIT_SELECTIONS, itemsOf } from "../test/actionBarFixtures";
import { cssRules } from "../test/cssRules";
import { expectTip } from "../test/expectTip";
import { systemCss } from "../test/systemCss";
import { UNAVAILABLE_REASON } from "../utils/disabledReason";
import { ActionBar, SelectionCount } from "./ActionBar";
import * as stories from "./ActionBar.stories";
import { type BarItem, drawnButtons, foldDock } from "./actionBarSlots";
import { ScopeChip } from "./ScopeChip";
import { SelectionObject } from "./SelectionObject";
import { SplitRunContext } from "./splitRun";

const ids = (items: readonly { id: string }[]) => items.map((item) => item.id);

describe("foldDock", () => {
  const words = itemsOf([
    "hear",
    "keep",
    "comment",
    "fixText",
    "record",
    "more",
    "inspect",
  ]);
  const rows = itemsOf(["mute", "moveToSpeaker", "copy"]);

  it("gives the primary the fifth slot and moves Record to the head of More", () => {
    const folded = foldDock(words, rows, 1);
    expect(ids(folded.items)).toEqual(["hear", "keep", "comment", "fixText"]);
    expect(ids(folded.more)).toEqual([
      "record",
      "mute",
      "moveToSpeaker",
      "copy",
    ]);
  });

  it("keeps five verbs when there is no primary", () => {
    const folded = foldDock(words, rows, 0);
    expect(ids(folded.items)).toEqual([
      "hear",
      "keep",
      "comment",
      "fixText",
      "record",
    ]);
    expect(ids(folded.more)).toEqual(["mute", "moveToSpeaker", "copy"]);
  });

  it("folds in bar order, not by a priority list", () => {
    const folded = foldDock(
      itemsOf([
        "hear",
        "keep",
        "split",
        "comment",
        "fixText",
        "record",
        "export",
        "remove",
      ]),
      [],
      1,
    );
    expect(ids(folded.items)).toEqual(["hear", "keep", "split", "comment"]);
    expect(ids(folded.more)).toEqual(["fixText", "record", "export", "remove"]);
  });

  it("counts A/B as one slot", () => {
    const folded = foldDock(
      itemsOf([
        "hearBefore",
        "hearAfter",
        "keep",
        "comment",
        "fixText",
        "remove",
        "more",
      ]),
      itemsOf(["adjustBounds"]),
      1,
    );
    expect(ids(folded.items)).toEqual([
      "hearBefore",
      "hearAfter",
      "keep",
      "comment",
      "fixText",
    ]);
    expect(ids(folded.more)).toEqual(["remove", "adjustBounds"]);
  });
});

describe("drawnButtons", () => {
  it("counts the two buttons of a Hear before and after pair, More and not the grip", () => {
    const items = itemsOf(["inspect", "hearBefore", "hearAfter", "keep"]);
    expect(drawnButtons(items, false)).toBe(3);
    expect(drawnButtons(items, true)).toBe(4);
  });
});

describe("foldDock reserving end slots", () => {
  const verbs = itemsOf([
    "hear",
    "keep",
    "split",
    "comment",
    "fixText",
    "record",
    "more",
  ]);

  it("counts a primary and an end control as two slots", () => {
    const folded = foldDock(verbs, [], 2);
    expect(ids(folded.items)).toEqual(["hear", "keep", "split"]);
    expect(ids(folded.more)).toEqual(["comment", "fixText", "record"]);
  });

  it("counts an end control alone as one slot", () => {
    const folded = foldDock(verbs, [], 1);
    expect(ids(folded.items)).toEqual(["hear", "keep", "split", "comment"]);
  });
});

describe("ActionBar dock with a wide leading chip and an end control", () => {
  it("gives the chip a slot too, so the verbs and the end control fit", () => {
    render(
      <ActionBar
        placement={{ form: "dock" }}
        items={itemsOf(["hear", "split", "comment", "record"])}
        primary={{ id: "cut" }}
        trailing={<button type="button">Clear selection</button>}
        leadingSlots={1}
        onVerb={vi.fn()}
      />,
    );
    const bar = screen.getByRole("toolbar", { name: "Actions" });
    expect(
      within(bar)
        .getAllByRole("button")
        .map((b) => b.textContent),
    ).toEqual(["Hear", "Split", "More", "Cut", "Clear selection"]);
  });
});

describe("foldDock with a measured capacity", () => {
  const edit = itemsOf(["hearBefore", "hearAfter", "keep", "comment", "more"]);
  const word = itemsOf(["hear", "split", "comment", "fixText"]);

  it("counts an A/B pair as two buttons and More as one", () => {
    const folded = foldDock(edit, [], 1, 3);
    expect(ids(folded.items)).toEqual(["hearBefore", "hearAfter"]);
    expect(ids(folded.more)).toEqual(["keep", "comment"]);
  });

  it("keeps Keep when four buttons fit, and folds only Comment", () => {
    const folded = foldDock(edit, itemsOf(["copy"]), 1, 4);
    expect(ids(folded.items)).toEqual(["hearBefore", "hearAfter", "keep"]);
    expect(ids(folded.more)).toEqual(["comment", "copy"]);
  });

  it("counts More for a plain more list even when nothing folds", () => {
    const folded = foldDock(
      itemsOf(["hear", "split"]),
      itemsOf(["copy"]),
      1,
      2,
    );
    expect(ids(folded.items)).toEqual(["hear"]);
    expect(ids(folded.more)).toEqual(["split", "copy"]);
  });

  it("folds only Fix text when a word's four verbs and More fit in four", () => {
    const folded = foldDock(word, itemsOf(["copy"]), 1, 4);
    expect(ids(folded.items)).toEqual(["hear", "split", "comment"]);
    expect(ids(folded.more)).toEqual(["fixText", "copy"]);
  });

  it("folds nothing when the verbs and More fit", () => {
    const folded = foldDock(word, [], 1, 5);
    expect(ids(folded.items)).toEqual(["hear", "split", "comment", "fixText"]);
    expect(folded.more).toEqual([]);
  });

  it("never splits an A/B pair", () => {
    const folded = foldDock(edit, [], 1, 2);
    expect(ids(folded.items)).toEqual([]);
    expect(ids(folded.more)).toEqual([
      "hearBefore",
      "hearAfter",
      "keep",
      "comment",
    ]);
  });
});

describe("ActionBar dock with a leading chip and no end control", () => {
  it("reserves the chip's slot, so one fewer verb is drawn", () => {
    render(
      <ActionBar
        placement={{ form: "dock" }}
        items={itemsOf(["hear", "split", "comment", "fixText"])}
        primary={{ id: "cut" }}
        leading={<span>chip</span>}
        leadingSlots={1}
        onVerb={vi.fn()}
      />,
    );
    const bar = screen.getByRole("toolbar", { name: "Actions" });
    expect(
      within(bar)
        .getAllByRole("button")
        .map((b) => b.textContent),
    ).toEqual(["Hear", "Split", "Comment", "More", "Cut"]);
  });
});

describe("ActionBar dock measuring its start slot", () => {
  const CHIP = 50;
  const CHAR = 6;
  let savedRange: PropertyDescriptor | undefined;
  let slotWidth = 0;
  let overflow: (() => number) | undefined;

  const PROPS = ["clientWidth", "scrollWidth", "offsetWidth"] as const;
  const saved = new Map<string, PropertyDescriptor | undefined>();
  const stub = (
    name: (typeof PROPS)[number],
    read: (el: HTMLElement) => number,
  ) => {
    Object.defineProperty(HTMLElement.prototype, name, {
      configurable: true,
      get(this: HTMLElement) {
        return read(this);
      },
    });
  };
  const onStart = (el: HTMLElement) =>
    el.classList.contains("sys-dock-slot--start");

  beforeEach(() => {
    slotWidth = 0;
    overflow = undefined;
    for (const name of PROPS)
      saved.set(
        name,
        Object.getOwnPropertyDescriptor(HTMLElement.prototype, name),
      );
    stub("clientWidth", (el) => (onStart(el) ? slotWidth : 0));
    stub("scrollWidth", (el) =>
      onStart(el) ? (overflow ? overflow() : slotWidth) : 0,
    );
    stub("offsetWidth", (el) =>
      el.classList.contains("sys-scope") ? CHIP : 0,
    );
    savedRange = Object.getOwnPropertyDescriptor(
      Range.prototype,
      "getBoundingClientRect",
    );
    Object.defineProperty(Range.prototype, "getBoundingClientRect", {
      configurable: true,
      value(this: Range) {
        return { width: this.toString().length * CHAR } as DOMRect;
      },
    });
  });

  afterEach(() => {
    if (savedRange)
      Object.defineProperty(
        Range.prototype,
        "getBoundingClientRect",
        savedRange,
      );
    for (const name of PROPS) {
      const original = saved.get(name);
      if (original)
        Object.defineProperty(HTMLElement.prototype, name, original);
      else
        delete (HTMLElement.prototype as unknown as Record<string, unknown>)[
          name
        ];
    }
  });

  const names = () =>
    within(screen.getByRole("toolbar", { name: "Actions" }))
      .getAllByRole("button")
      .map((b) => b.textContent);

  function edit() {
    render(
      <ActionBar
        placement={{ form: "dock" }}
        items={itemsOf(["hearBefore", "hearAfter", "keep", "comment"])}
        more={itemsOf(["copy"])}
        primary={{ id: "cut" }}
        trailing={<button type="button">Clear selection</button>}
        trailingSlots={1}
        onVerb={vi.fn()}
      />,
    );
  }

  function clip(name: string) {
    return (
      <ActionBar
        placement={{ form: "dock" }}
        items={itemsOf(["hear", "split", "comment", "cut"])}
        more={itemsOf(["copy"])}
        leading={<SelectionObject icon="text-cursor-input" name={name} />}
        onVerb={vi.fn()}
      />
    );
  }

  function pending() {
    return (
      <ActionBar
        placement={{ form: "dock" }}
        items={itemsOf(["hearBefore", "hearAfter", "keep", "comment"])}
        more={itemsOf(["copy"])}
        primary={{ id: "cut" }}
        leading={<SelectionObject icon="text-cursor-input" name="Suggestion" />}
        trailing={<button type="button">Clear selection</button>}
        trailingSlots={1}
        onVerb={vi.fn()}
      />
    );
  }

  it.each([
    [true, ["Hear", "Split", "Comment", "Cut", "More"]],
    [false, ["More"]],
  ])("with wrap %s keeps the dock verbs in a 60 px slot", (wrap, expected) => {
    slotWidth = 60;
    overflow = () => 460;
    render(
      <ActionBar
        placement={{ form: "dock", wrap }}
        items={itemsOf(["hear", "split", "comment", "cut"])}
        more={itemsOf(["copy"])}
        leading={<SelectionObject icon="text-cursor-input" name="reference" />}
        onVerb={vi.fn()}
      />,
    );
    expect(names()).toEqual(expected);
  });

  it("keeps the name of a clip in a 266 px slot with three verbs and More", () => {
    slotWidth = 266;
    render(clip("reference"));
    expect(names()).toEqual(["Hear", "Split", "Comment", "More"]);
    expect(screen.getByText("reference").parentElement).not.toHaveClass(
      "sys-actions-object--hidden",
    );
  });

  it("keeps A, B, Keep and More for a pending edit in a 218 px slot and hides its name", () => {
    slotWidth = 218;
    render(pending());
    expect(names()).toEqual([
      "A",
      "B",
      "Keep",
      "More",
      "Cut",
      "Clear selection",
    ]);
    expect(screen.getByText("Suggestion").parentElement).toHaveClass(
      "sys-actions-object--hidden",
    );
  });

  it("folds again when the name changes and the verbs stay", () => {
    slotWidth = 266;
    const { rerender } = render(clip("Jo"));
    expect(names()).toEqual(["Hear", "Split", "Comment", "Cut", "More"]);
    rerender(clip("reference"));
    expect(names()).toEqual(["Hear", "Split", "Comment", "More"]);
  });

  function word() {
    render(
      <ActionBar
        placement={{ form: "dock" }}
        items={itemsOf(["hear", "split", "comment", "fixText"])}
        more={itemsOf(["copy"])}
        primary={{ id: "cut" }}
        leading={<ScopeChip tracks={[]} all ripple />}
        leadingSlots={1}
        onVerb={vi.fn()}
      />,
    );
  }

  it("folds Keep and Comment for a pending edit in a 164 px slot", () => {
    slotWidth = 164;
    edit();
    expect(names()).toEqual(["A", "B", "More", "Cut", "Clear selection"]);
  });

  it("keeps Keep for a pending edit in a 218 px slot", () => {
    slotWidth = 218;
    edit();
    expect(names()).toEqual([
      "A",
      "B",
      "Keep",
      "More",
      "Cut",
      "Clear selection",
    ]);
  });

  it("folds only Fix text for a word in a 260 px slot with its chip", () => {
    slotWidth = 260;
    word();
    expect(names()).toEqual(["Hear", "Split", "Comment", "More", "Cut"]);
  });

  it("leaves 2 px of slack, so a slot that is 1 px short of four buttons holds three", () => {
    slotWidth = 243;
    word();
    expect(names()).toEqual(["Hear", "Split", "More", "Cut"]);
  });

  it("folds nothing for a word in a 314 px slot", () => {
    slotWidth = 314;
    word();
    expect(names()).toEqual([
      "Hear",
      "Split",
      "Comment",
      "Fix text",
      "More",
      "Cut",
    ]);
  });

  it("hides a word's name so that every verb stays in a 314 px slot", () => {
    slotWidth = 314;
    render(
      <ActionBar
        placement={{ form: "dock" }}
        items={itemsOf(["hear", "split", "comment", "fixText"])}
        more={itemsOf(["copy"])}
        primary={{ id: "cut" }}
        leading={
          <>
            <SelectionObject icon="text-cursor-input" name="Word" />
            <ScopeChip tracks={[]} all ripple />
          </>
        }
        leadingSlots={1}
        onVerb={vi.fn()}
      />,
    );
    expect(names()).toEqual([
      "Hear",
      "Split",
      "Comment",
      "Fix text",
      "More",
      "Cut",
    ]);
    expect(screen.getByText("Word").parentElement).toHaveClass(
      "sys-actions-object--hidden",
    );
  });

  function range(labels: Record<string, string> = {}) {
    return (
      <ActionBar
        placement={{ form: "dock" }}
        items={itemsOf(["hear", "split", "comment", "fixText"]).map((item) => ({
          ...item,
          label: labels[item.id] ?? item.label,
        }))}
        primary={{ id: "cut" }}
        leading={
          <>
            <SelectionObject icon="text-cursor-input" name="Range" />
            <ScopeChip tracks={[]} all ripple />
          </>
        }
        leadingSlots={1}
        onVerb={vi.fn()}
      />
    );
  }

  it("subtracts the scope chip but not the shrinkable object on a range dock", () => {
    slotWidth = 260;
    render(range());
    expect(names()).toEqual(["Hear", "Split", "Comment", "Fix text", "Cut"]);
  });

  it("settles on the real [object, chip] shape when the slot overflows", () => {
    slotWidth = 260;
    const reads = vi.fn();
    overflow = () => {
      reads();
      return slotWidth + (reads.mock.calls.length <= 2 ? 5 : 0);
    };
    render(range());
    expect(names()).toEqual(["Hear", "More", "Cut"]);
    expect(reads.mock.calls.length).toBeLessThan(20);
  });

  it("lets a fold go when the verbs' labels change", () => {
    slotWidth = 260;
    const reads = vi.fn();
    overflow = () => {
      reads();
      return slotWidth + (reads.mock.calls.length === 1 ? 5 : 0);
    };
    const { rerender } = render(range());
    expect(names()).toEqual(["Hear", "Split", "More", "Cut"]);
    rerender(range({ hear: "Listen" }));
    expect(names()).toEqual(["Listen", "Split", "Comment", "Fix text", "Cut"]);
  });

  it("folds one more verb when the slot still overflows, then settles", () => {
    slotWidth = 260;
    const reads = vi.fn();
    overflow = () => {
      reads();
      return reads.mock.calls.length === 1 ? slotWidth + 5 : slotWidth;
    };
    word();
    expect(names()).toEqual(["Hear", "Split", "More", "Cut"]);
    expect(reads.mock.calls.length).toBeLessThan(10);
  });

  describe("with an Inspect cue and real button widths", () => {
    const REAL: Record<string, number> = {
      Hear: 48,
      Split: 48,
      Comment: 53,
      "Fix text": 50,
      More: 48,
    };
    const realWidth = (start: HTMLElement) => {
      let total = 0;
      for (const button of Array.from(
        start.querySelectorAll<HTMLElement>(".sys-actions-dock-btn"),
      ))
        total += REAL[button.textContent ?? ""] ?? 48;
      for (const child of Array.from(start.children)) {
        if (child.classList.contains("sys-scope")) total += CHIP;
        if (!child.classList.contains("sys-actions-object")) continue;
        const text =
          (child.querySelector(".sys-actions-object-name")?.textContent
            ?.length ?? 0) * CHAR;
        if (child.classList.contains("sys-actions-object--hidden")) total += 1;
        else if (child.classList.contains("sys-actions-object--inspect"))
          total += text + 12;
        else total += text + 8;
      }
      return total;
    };

    const view = (inspect: boolean, name = "reference") => (
      <ActionBar
        placement={{ form: "dock" }}
        items={itemsOf(["hear", "split", "comment", "fixText"])}
        more={itemsOf(["copy"])}
        primary={{ id: "cut" }}
        leading={
          <SelectionObject
            icon="text-cursor-input"
            name={name}
            onInspect={inspect ? vi.fn() : undefined}
          />
        }
        onVerb={vi.fn()}
      />
    );
    const object = () =>
      document.querySelector(".sys-actions-object") as HTMLElement;
    const cueShown = () =>
      object().classList.contains("sys-actions-object--inspect") &&
      !object().classList.contains("sys-actions-object--hidden");

    beforeEach(() => {
      overflow = () =>
        realWidth(document.querySelector(".sys-dock-slot--start") as never);
    });

    it("keeps the cue where the slot holds it with every verb", () => {
      slotWidth = 380;
      render(view(true));
      expect(cueShown()).toBe(true);
      expect(names()).toEqual([
        "Hear",
        "Split",
        "Comment",
        "Fix text",
        "More",
        "Cut",
      ]);
    });

    it.each(["reference", "guest", "Mira", "Ed"])(
      "never shows the cue for %s where it would cost a verb, at any slot width",
      (name) => {
        let seen = 0;
        for (let width = 200; width <= 420; width += 6) {
          slotWidth = width;
          const withCue = render(view(true, name));
          const verbs = names();
          const shown = cueShown();
          withCue.unmount();
          const plain = render(view(false, name));
          const expected = names();
          plain.unmount();
          if (shown) {
            seen += 1;
            expect(verbs, `slot ${width}`).toEqual(expected);
          }
        }
        expect(seen).toBeGreaterThan(0);
      },
    );

    it("gives a short name its cue in a slot that has the room", () => {
      slotWidth = 390;
      render(view(true, "guest"));
      expect(cueShown()).toBe(true);
      expect(object().getBoundingClientRect).toBeDefined();
    });

    it("gives the same answer however the slot got to a width", () => {
      const at = (width: number) => {
        slotWidth = width;
        const { unmount } = render(view(true));
        const answer = [cueShown(), ...names()];
        unmount();
        return answer;
      };
      for (let width = 200; width <= 420; width += 7) {
        const fresh = at(width);
        at(width + 40);
        expect(at(width), `slot ${width}`).toEqual(fresh);
      }
    });
  });
});

describe("ActionBar dock", () => {
  function dock(onVerb = vi.fn()) {
    const scene = barScene(EDIT_SELECTIONS.cutWords);
    render(
      <ActionBar
        placement={{ form: "dock" }}
        items={scene.items}
        more={scene.more}
        primary={scene.primary}
        onVerb={onVerb}
      />,
    );
    return { onVerb, bar: screen.getByRole("toolbar", { name: "Actions" }) };
  }

  it("draws the grip, the verbs, More and the primary last, none disabled", () => {
    const { bar } = dock();
    const buttons = within(bar).getAllByRole("button");
    expect(buttons.map((button) => button.textContent || "Inspect")).toEqual([
      "Inspect",
      "Hear",
      "Keep",
      "Split",
      "Comment",
      "More",
      "Cut",
    ]);
    expect(buttons.some((button) => button.hasAttribute("disabled"))).toBe(
      false,
    );
    expect(bar.querySelectorAll(".primary")).toHaveLength(1);
    expect(buttons.at(-1)).toHaveClass("primary");
  });

  it("calls onVerb with the literal id of the button pressed", async () => {
    const { onVerb } = dock();
    await userEvent.click(screen.getByRole("button", { name: "Hear" }));
    await userEvent.click(screen.getByRole("button", { name: "Cut" }));
    await userEvent.click(screen.getByRole("button", { name: "Inspect" }));
    expect(onVerb.mock.calls).toEqual([["hear"], ["cut"], ["inspect"]]);
  });

  it("lists the folded verbs ahead of the More commands", async () => {
    const { onVerb } = dock();
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    const menu = screen.getByRole("menu", { name: "More actions" });
    expect(
      within(menu)
        .getAllByRole("menuitem")
        .map((item) => item.textContent),
    ).toEqual([
      "Fix text",
      "Record",
      "Mute",
      "Move to speaker",
      "Copy",
      "Save as segment",
    ]);
    await userEvent.click(
      within(menu).getByRole("menuitem", { name: "Record" }),
    );
    expect(onVerb).toHaveBeenLastCalledWith("record", undefined);
  });

  it("draws the playhead verbs with no grip and no More", () => {
    const scene = barScene(EDIT_SELECTIONS.playhead);
    render(
      <ActionBar
        placement={{ form: "dock" }}
        items={scene.items}
        onVerb={vi.fn()}
      />,
    );
    expect(
      screen.getAllByRole("button").map((button) => button.textContent),
    ).toEqual(["Split", "Add chapter", "Record", "Export", "Insert segment"]);
  });

  it("folds Insert segment into More at the playhead when Paste takes a slot", () => {
    const scene = barScene(EDIT_SELECTIONS.playhead, {
      clipboardHasAudio: true,
    });
    const folded = foldDock(scene.items, scene.more, 0);
    render(
      <ActionBar
        placement={{ form: "dock" }}
        items={folded.items}
        more={folded.more}
        onVerb={vi.fn()}
      />,
    );
    expect(
      screen.getAllByRole("button").map((button) => button.textContent),
    ).toEqual(["Split", "Add chapter", "Record", "Paste", "Export", "More"]);
    expect(ids(folded.more)).toEqual(["insertSegment"]);
  });

  it("pairs A/B in one slot", () => {
    const scene = barScene(EDIT_SELECTIONS.suggestion);
    render(
      <ActionBar
        placement={{ form: "dock" }}
        items={scene.items}
        more={scene.more}
        primary={scene.primary}
        onVerb={vi.fn()}
      />,
    );
    const pair = screen.getByRole("group", { name: "Hear before and after" });
    expect(
      within(pair)
        .getAllByRole("button")
        .map((button) => button.getAttribute("aria-label")),
    ).toEqual(["Hear before", "Hear after"]);
  });

  it("shows a gated verb's reason as visible text its button is described by", () => {
    render(
      <ActionBar
        placement={{ form: "dock" }}
        items={[
          { id: "hear" },
          { id: "keep", disabledReason: "Restore the later cut first." },
        ]}
        onVerb={vi.fn()}
      />,
    );
    const keep = screen.getByRole("button", { name: /Keep/ });
    expect(keep).toBeGated();
    expect(keep).toHaveAccessibleDescription("Restore the later cut first.");
    expect(screen.getByText("Restore the later cut first.")).toBeVisible();
    expect(
      screen.getByRole("button", { name: /Hear/ }),
    ).not.toHaveAccessibleDescription(/Restore/);
  });

  it("shows only Hear and Comment to a read-only guest", () => {
    const scene = barScene(EDIT_SELECTIONS.cutWords, { role: "readOnly" });
    render(
      <ActionBar
        placement={{ form: "dock" }}
        items={scene.items}
        onVerb={vi.fn()}
      />,
    );
    expect(
      screen.getAllByRole("button").map((button) => button.textContent),
    ).toEqual(["Hear", "Comment"]);
  });
});

describe("ActionBar dock reason note", () => {
  const REASON = "Wait for the current action to finish.";
  const bar = (gated: string | null) => {
    const items = itemsOf([
      "hear",
      "keep",
      "split",
      "comment",
      "fixText",
      "record",
    ]).map((item) =>
      item.id === gated ? { ...item, disabledReason: REASON } : item,
    );
    return render(
      <ActionBar
        placement={{ form: "dock" }}
        items={items}
        more={[]}
        primary={itemsOf(["cut"])[0]}
        onVerb={vi.fn()}
      />,
    );
  };

  it("still shows the reason when the gated verb is folded into More", () => {
    const { container } = bar("record");
    expect(
      screen.queryByRole("button", { name: "Record" }),
    ).not.toBeInTheDocument();
    expect(container.querySelector(".sys-actions-reason")).toHaveTextContent(
      REASON,
    );
  });

  it("shows no reason when no verb is gated", () => {
    const { container } = bar(null);
    expect(container.querySelector(".sys-actions-reason")).toBeNull();
  });
});

describe("ActionBar inline", () => {
  it("keeps the given order and ends with the primary", async () => {
    const onVerb = vi.fn();
    render(
      <ActionBar
        placement={{ form: "inline" }}
        items={[{ id: "comment", tone: "link" }, { id: "keep" }]}
        primary={{ id: "cut", label: "Cut it" }}
        onVerb={onVerb}
      />,
    );
    const names = screen
      .getAllByRole("button")
      .map((button) => button.textContent);
    expect(names).toEqual(["Comment", "Keep", "Cut it"]);
    await userEvent.click(screen.getByRole("button", { name: "Cut it" }));
    expect(onVerb).toHaveBeenCalledWith("cut");
  });

  it("titles a verb with its hint and keeps the label as the name", () => {
    render(
      <ActionBar
        placement={{ form: "inline" }}
        items={[
          {
            id: "record",
            label: "Record over",
            hint: "Opens Record to replace these words",
          },
        ]}
        onVerb={vi.fn()}
      />,
    );
    const button = screen.getByRole("button", { name: "Record over" });
    expectTip(button, "Opens Record to replace these words (R)");
  });

  it("disables the primary only for a real gate, with the reason", () => {
    render(
      <ActionBar
        placement={{ form: "inline" }}
        items={[]}
        primary={{ id: "cut", disabledReason: "Check the word first." }}
        onVerb={vi.fn()}
      />,
    );
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
    expectTip(
      screen.getByRole("button", { name: "Cut" }),
      "Check the word first.",
    );
  });
});

describe("ActionBar floating", () => {
  const sizes = vi.spyOn(HTMLElement.prototype, "offsetHeight", "get");
  const widths = vi.spyOn(HTMLElement.prototype, "offsetWidth", "get");
  afterEach(() => {
    sizes.mockReset();
    widths.mockReset();
  });

  function floatAt(top: number, bottom: number) {
    sizes.mockReturnValue(40);
    widths.mockReturnValue(200);
    const anchor = document.createElement("div");
    anchor.getBoundingClientRect = () =>
      ({ left: 100, right: 300, top, bottom }) as DOMRect;
    render(
      <ActionBar
        placement={{ form: "floating", anchorRef: { current: anchor } }}
        items={itemsOf(["hear", "comment"])}
        primary={{ id: "cut" }}
        onVerb={vi.fn()}
      />,
    );
    return screen.getByRole("toolbar", { name: "Actions" });
  }

  it("shows a gated verb's reason as visible text inside the bar its button is described by", () => {
    sizes.mockReturnValue(40);
    widths.mockReturnValue(200);
    const anchor = document.createElement("div");
    anchor.getBoundingClientRect = () =>
      ({ left: 100, right: 300, top: 300, bottom: 330 }) as DOMRect;
    render(
      <ActionBar
        placement={{ form: "floating", anchorRef: { current: anchor } }}
        items={[
          { id: "hear" },
          { id: "keep", disabledReason: "Restore the later cut first." },
        ]}
        onVerb={vi.fn()}
      />,
    );
    const bar = screen.getByRole("toolbar", { name: "Actions" });
    const reason = within(bar).getByText("Restore the later cut first.");
    expect(reason).toBeVisible();
    const keep = within(bar).getByRole("button", { name: "Keep" });
    expect(keep).toBeGated();
    expect(keep).toHaveAccessibleDescription("Restore the later cut first.");
    expect(
      within(bar).getByRole("button", { name: "Hear" }),
    ).not.toHaveAccessibleDescription(/Restore/);
  });

  it("draws a trailing control last in the row, after the primary", () => {
    sizes.mockReturnValue(40);
    widths.mockReturnValue(200);
    const anchor = document.createElement("div");
    anchor.getBoundingClientRect = () =>
      ({ left: 100, right: 300, top: 300, bottom: 330 }) as DOMRect;
    render(
      <ActionBar
        placement={{ form: "floating", anchorRef: { current: anchor } }}
        items={itemsOf(["hear", "comment"])}
        primary={{ id: "cut" }}
        trailing={<button type="button">Clear selection</button>}
        onVerb={vi.fn()}
      />,
    );
    const bar = screen.getByRole("toolbar", { name: "Actions" });
    const names = within(bar)
      .getAllByRole("button")
      .map((b) => b.textContent);
    expect(names.at(-1)).toBe("Clear selection");
    expect(names.indexOf("Cut")).toBeLessThan(names.length - 1);
    expect(
      within(bar).getByRole("button", { name: "Clear selection" })
        .parentElement,
    ).toHaveClass("sys-actions-trailing");
  });

  it("sits 8 px above the selection", () => {
    const bar = floatAt(300, 330);
    expect(bar.style.top).toBe("252px");
    expect(bar.style.left).toBe("100px");
  });

  it("flips below the selection when there is no room above", () => {
    expect(floatAt(2, 30).style.top).toBe("38px");
  });

  it("keeps the whole bar above a word while clearing its Script header", () => {
    sizes.mockReturnValue(40);
    widths.mockReturnValue(200);
    const anchor = document.createElement("div");
    anchor.getBoundingClientRect = () =>
      ({ left: 700, right: 740, top: 112, bottom: 136 }) as DOMRect;
    const header = document.createElement("div");
    header.getBoundingClientRect = () =>
      ({ left: 600, right: 1024, top: 48, bottom: 104 }) as DOMRect;
    const content = document.createElement("div");
    content.getBoundingClientRect = () =>
      ({ left: 0, right: 1024, top: 48, bottom: 700 }) as DOMRect;
    render(
      <ActionBar
        placement={{
          form: "floating",
          anchorRef: { current: anchor },
          exclusion: {
            elements: () => [header],
            withinRef: { current: content },
          },
        }}
        items={itemsOf(["hear", "comment"])}
        primary={{ id: "cut" }}
        onVerb={vi.fn()}
      />,
    );
    const bar = screen.getByRole("toolbar", { name: "Actions" });
    expect(bar.style.top).toBe("64px");
    expect(bar.style.left).toBe("392px");
  });

  it("is icon only and names each button", () => {
    const bar = floatAt(300, 330);
    expect(
      within(bar)
        .getAllByRole("button")
        .map((button) => [
          button.getAttribute("aria-label"),
          button.textContent,
        ]),
    ).toEqual([
      ["Hear", ""],
      ["Comment", ""],
      ["Cut", ""],
    ]);
  });
});

describe("SelectionCount", () => {
  it("says how many are selected", () => {
    render(<SelectionCount count={3} />);
    expect(screen.getByText("3 selected")).toBeInTheDocument();
  });
});

const exportSplit: BarItem = {
  id: "export",
  split: {
    label: "Export options",
    content: <button type="button">Also MP3</button>,
  },
};

describe("foldDock with a split item", () => {
  const key = (item: BarItem) =>
    item.arg ? `${item.id}:${item.arg}` : item.id;

  it("keeps a split verb in the dock and heads More with its options row", () => {
    const folded = foldDock(
      [{ id: "hear" }, exportSplit, { id: "more" }],
      itemsOf(["copy"]),
      0,
    );
    expect(folded.items.map(key)).toEqual(["hear", "export"]);
    expect(folded.more.map(key)).toEqual(["export:options", "copy"]);
    expect(folded.more[0]?.label).toBe("Export options");
  });

  it("gives More both rows when the fold took the split verb", () => {
    const folded = foldDock(
      [
        ...itemsOf(["hear", "keep", "split", "comment"]),
        exportSplit,
        { id: "remove" },
      ],
      [],
      1,
    );
    expect(folded.items.map(key)).toEqual(["hear", "keep", "split", "comment"]);
    expect(folded.more.map(key)).toEqual([
      "export",
      "export:options",
      "remove",
    ]);
  });
});

describe("ActionBar split item", () => {
  function inline(item: BarItem = exportSplit, onVerb = vi.fn()) {
    render(
      <div>
        <ActionBar
          placement={{ form: "inline" }}
          items={[{ id: "hear" }, item]}
          onVerb={onVerb}
        />
        <button type="button">Elsewhere</button>
      </div>,
    );
    return onVerb;
  }

  it("draws the verb and a chevron named by the split label", () => {
    inline();
    const chevron = screen.getByRole("button", { name: "Export options" });
    expect(chevron).toHaveAttribute("aria-haspopup", "dialog");
    expect(chevron).toHaveAttribute("aria-expanded", "false");
    expect(screen.getByRole("button", { name: /^Export$/ })).toBeVisible();
  });

  it("runs the verb without opening the popover", async () => {
    const onVerb = inline();
    await userEvent.click(screen.getByRole("button", { name: /^Export$/ }));
    expect(onVerb.mock.calls).toEqual([["export"]]);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("opens the content in a dialog beside the chevron and passes axe", async () => {
    const onVerb = inline();
    const chevron = screen.getByRole("button", { name: "Export options" });
    await userEvent.click(chevron);
    const dialog = screen.getByRole("dialog", { name: "Export options" });
    expect(chevron).toHaveAttribute("aria-expanded", "true");
    expect(
      within(dialog).getByRole("button", { name: "Also MP3" }),
    ).toHaveFocus();
    expect(onVerb).not.toHaveBeenCalled();
    await expectNoA11yViolations(dialog);
    await expectNoA11yViolations(
      screen.getByRole("group", { name: "Actions" }),
    );
  });

  it("closes on Escape and returns focus to the chevron", async () => {
    inline();
    const chevron = screen.getByRole("button", { name: "Export options" });
    await userEvent.click(chevron);
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(chevron).toHaveFocus();
    expect(chevron).toHaveAttribute("aria-expanded", "false");
  });

  it("closes on a press outside and leaves focus where the press put it", async () => {
    inline();
    await userEvent.click(
      screen.getByRole("button", { name: "Export options" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Elsewhere" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.getByRole("button", { name: "Elsewhere" })).toHaveFocus();
  });

  it("toggles closed when the chevron is pressed again", async () => {
    inline();
    const chevron = screen.getByRole("button", { name: "Export options" });
    await userEvent.click(chevron);
    await userEvent.click(chevron);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("gates the verb and its chevron with the same reason", () => {
    inline({ ...exportSplit, disabledReason: "Select a range first." });
    expect(screen.getByRole("button", { name: /^Export$/ })).toBeGated();
    const chevron = screen.getByRole("button", { name: "Export options" });
    expect(chevron).toBeGated();
    expectTip(chevron, "Select a range first.");
  });

  it("splits the floating icon verb the same way", async () => {
    const anchor = document.createElement("div");
    document.body.append(anchor);
    render(
      <ActionBar
        placement={{ form: "floating", anchorRef: { current: anchor } }}
        items={[exportSplit]}
        onVerb={vi.fn()}
      />,
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Export options" }),
    );
    expect(
      screen.getByRole("dialog", { name: "Export options" }),
    ).toBeVisible();
  });
});

describe("ActionBar dock with a split item", () => {
  it("draws the plain verb and lists the options in More", async () => {
    const onVerb = vi.fn();
    render(
      <ActionBar
        placement={{ form: "dock" }}
        items={[{ id: "hear" }, exportSplit, { id: "more" }]}
        more={itemsOf(["copy"])}
        onVerb={onVerb}
      />,
    );
    expect(screen.queryByRole("button", { name: "Export options" })).toBeNull();
    expect(
      screen.getAllByRole("button").map((button) => button.textContent),
    ).toEqual(["Hear", "Export", "More"]);
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    const menu = screen.getByRole("menu", { name: "More actions" });
    expect(
      within(menu)
        .getAllByRole("menuitem")
        .map((item) => item.textContent),
    ).toEqual(["Export options", "Copy"]);
    await userEvent.click(
      within(menu).getByRole("menuitem", { name: "Export options" }),
    );
    expect(onVerb.mock.calls).toEqual([["export", "options"]]);
    const sheet = await screen.findByRole("dialog", { name: "Export options" });
    expect(
      within(sheet).getByRole("button", { name: "Also MP3" }),
    ).toBeVisible();
    await userEvent.click(within(sheet).getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("lets the options sheet run its verb and close", async () => {
    const onVerb = vi.fn();
    function RunIt() {
      const run = useContext(SplitRunContext);
      return run ? (
        <button type="button" onClick={run}>
          Run it
        </button>
      ) : null;
    }
    render(
      <ActionBar
        placement={{ form: "dock" }}
        items={[
          { id: "hear" },
          {
            id: "export",
            split: { label: "Export options", content: <RunIt /> },
          },
          { id: "more" },
        ]}
        onVerb={onVerb}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    await userEvent.click(
      screen.getByRole("menuitem", { name: "Export options" }),
    );
    const sheet = await screen.findByRole("dialog", { name: "Export options" });
    await userEvent.click(
      within(sheet).getByRole("button", { name: "Run it" }),
    );
    expect(onVerb.mock.calls).toEqual([["export", "options"], ["export"]]);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("keeps the open options sheet in step with the bar", async () => {
    const splitWith = (label: string): BarItem => ({
      id: "export",
      split: {
        label: "Export options",
        content: <button type="button">{label}</button>,
      },
    });
    const bar = (label: string) => (
      <ActionBar
        placement={{ form: "dock" }}
        items={[{ id: "hear" }, splitWith(label), { id: "more" }]}
        more={itemsOf(["copy"])}
        onVerb={vi.fn()}
      />
    );
    const { rerender } = render(bar("Also MP3 off"));
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    await userEvent.click(
      screen.getByRole("menuitem", { name: "Export options" }),
    );
    const sheet = await screen.findByRole("dialog", { name: "Export options" });
    expect(
      within(sheet).getByRole("button", { name: "Also MP3 off" }),
    ).toBeVisible();
    rerender(bar("Also MP3 on"));
    expect(
      within(screen.getByRole("dialog", { name: "Export options" })).getByRole(
        "button",
        { name: "Also MP3 on" },
      ),
    ).toBeVisible();
  });

  it("lists both rows when the fold took the verb into More", async () => {
    render(
      <ActionBar
        placement={{ form: "dock" }}
        items={[
          ...itemsOf(["hear", "keep", "split", "comment"]),
          exportSplit,
          { id: "more" },
        ]}
        primary={{ id: "cut" }}
        onVerb={vi.fn()}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    const menu = screen.getByRole("menu", { name: "More actions" });
    expect(
      within(menu)
        .getAllByRole("menuitem")
        .map((item) => item.textContent),
    ).toEqual(["Export", "Export options"]);
  });

  it.each(["dock", "floating"] as const)(
    "disables and describes blank disabledReason with UNAVAILABLE_REASON in %s form",
    async (form) => {
      const onVerb = vi.fn();
      const anchor = document.createElement("div");
      document.body.append(anchor);
      for (const blank of ["", "   "]) {
        const view = render(
          <ActionBar
            placement={
              form === "dock"
                ? { form: "dock" }
                : { form: "floating", anchorRef: { current: anchor } }
            }
            items={[{ id: "keep", disabledReason: blank }]}
            onVerb={onVerb}
          />,
        );
        const keep = screen.getByRole("button", { name: "Keep" });
        expect(keep).toBeGated();
        expectTip(keep, UNAVAILABLE_REASON);
        expect(keep).toHaveAccessibleDescription(UNAVAILABLE_REASON);
        expect(screen.getByText(UNAVAILABLE_REASON)).toBeVisible();
        await userEvent.click(keep);
        expect(onVerb).not.toHaveBeenCalled();
        view.unmount();
      }
      anchor.remove();
    },
  );
});

describe("ActionBar item glyph", () => {
  const cancelling: BarItem = {
    ...exportSplit,
    label: "Cancel export",
    pressed: true,
    icon: "square",
  };

  it("draws the item's own glyph on the bar", () => {
    render(
      <ActionBar
        placement={{ form: "inline" }}
        items={[{ id: "hear" }, cancelling]}
        onVerb={vi.fn()}
      />,
    );
    const button = screen.getByRole("button", { name: "Cancel export" });
    expect(button.querySelector("svg.lucide-square")).not.toBeNull();
  });

  it("draws it in More and keeps the options glyph on the options row", async () => {
    render(
      <ActionBar
        placement={{ form: "dock" }}
        items={[
          ...itemsOf(["hear", "keep", "split", "comment"]),
          cancelling,
          { id: "more" },
        ]}
        primary={{ id: "cut" }}
        onVerb={vi.fn()}
      />,
    );
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    const menu = screen.getByRole("menu", { name: "More actions" });
    expect(
      within(menu)
        .getByRole("menuitem", { name: "Cancel export" })
        .querySelector("svg.lucide-square"),
    ).not.toBeNull();
    expect(
      within(menu)
        .getByRole("menuitem", { name: "Export options" })
        .querySelector("svg.lucide-sliders-horizontal"),
    ).not.toBeNull();
  });
});

const frame = () =>
  new Promise<void>((resolve) => requestAnimationFrame(() => resolve()));

describe("ActionBar focus when the focused verb goes away", () => {
  const form = {
    dock: { form: "dock" } as const,
    inline: { form: "inline" } as const,
  };

  it.each(Object.keys(form) as (keyof typeof form)[])(
    "keeps focus inside the %s bar when Keep unmounts under it",
    async (name) => {
      const bar = (verbs: Parameters<typeof itemsOf>[0]) => (
        <ActionBar
          placement={form[name]}
          items={itemsOf(verbs)}
          onVerb={vi.fn()}
        />
      );
      const { rerender } = render(bar(["hear", "keep", "comment"]));
      const keep = screen.getByRole("button", { name: "Keep" });
      keep.focus();
      expect(document.activeElement).toBe(keep);
      rerender(bar(["hear", "comment"]));
      await frame();
      const role = name === "dock" ? "toolbar" : "group";
      const group = screen.getByRole(role, { name: "Actions" });
      expect(group.contains(document.activeElement)).toBe(true);
      expect(document.activeElement).toBe(group);
    },
  );

  it("never hands focus to a verb that changes the project", async () => {
    const onVerb = vi.fn();
    const bar = (verbs: Parameters<typeof itemsOf>[0]) => (
      <ActionBar
        placement={{ form: "inline" }}
        items={itemsOf(verbs)}
        onVerb={onVerb}
      />
    );
    const { rerender } = render(bar(["keep", "split", "comment"]));
    screen.getByRole("button", { name: "Keep" }).focus();
    rerender(bar(["split", "comment"]));
    await frame();
    expect(document.activeElement).toBe(
      screen.getByRole("group", { name: "Actions" }),
    );
    fireEvent.keyDown(document.activeElement as Element, { key: "Enter" });
    expect(onVerb).not.toHaveBeenCalled();
  });

  it("keeps focus on the bar when the whole bar remounts after the verb is gone", async () => {
    const bar = (verbs: Parameters<typeof itemsOf>[0] | null) =>
      verbs ? (
        <ActionBar
          placement={{ form: "inline" }}
          items={itemsOf(verbs)}
          onVerb={vi.fn()}
        />
      ) : null;
    const { rerender } = render(bar(["keep", "split"]));
    screen.getByRole("button", { name: "Keep" }).focus();
    rerender(bar(["split"]));
    await frame();
    rerender(bar(null));
    expect(document.activeElement).toBe(document.body);
    rerender(bar(["keep", "split"]));
    await frame();
    expect(document.activeElement).toBe(
      screen.getByRole("group", { name: "Actions" }),
    );
  });

  it("leaves focus to a host that reclaims it in the same render", async () => {
    function Host({ verbs }: { verbs: Parameters<typeof itemsOf>[0] }) {
      const ref = useRef<HTMLDivElement>(null);
      useLayoutEffect(() => {
        const active = document.activeElement;
        if (!active || active === document.body) ref.current?.focus();
      });
      return (
        <div ref={ref} tabIndex={-1} data-testid="host">
          <ActionBar
            placement={{ form: "inline" }}
            items={itemsOf(verbs)}
            onVerb={vi.fn()}
          />
        </div>
      );
    }
    const { rerender } = render(<Host verbs={["keep", "split"]} />);
    screen.getByRole("button", { name: "Keep" }).focus();
    rerender(<Host verbs={["split"]} />);
    await frame();
    expect(document.activeElement).toBe(screen.getByTestId("host"));
  });

  it("does not carry focus to a later bar when something else took it as the bar went", async () => {
    const bar = (verbs: Parameters<typeof itemsOf>[0] | null) => (
      <>
        <button type="button">stage</button>
        {verbs ? (
          <ActionBar
            placement={{ form: "inline" }}
            items={itemsOf(verbs)}
            onVerb={vi.fn()}
          />
        ) : null}
      </>
    );
    const { rerender } = render(bar(["keep", "split"]));
    screen.getByRole("button", { name: "Keep" }).focus();
    rerender(bar(null));
    const stage = screen.getByRole("button", { name: "stage" });
    stage.focus();
    await frame();
    stage.blur();
    rerender(bar(["keep", "split"]));
    expect(document.activeElement).toBe(document.body);
  });

  it("does not take focus on a remount when focus moved elsewhere", () => {
    const bar = (verbs: Parameters<typeof itemsOf>[0] | null) => (
      <>
        <button type="button">elsewhere</button>
        {verbs ? (
          <ActionBar
            placement={{ form: "inline" }}
            items={itemsOf(verbs)}
            onVerb={vi.fn()}
          />
        ) : null}
      </>
    );
    const { rerender } = render(bar(["keep", "split"]));
    screen.getByRole("button", { name: "Keep" }).focus();
    rerender(bar(null));
    const other = screen.getByRole("button", { name: "elsewhere" });
    other.focus();
    rerender(bar(["keep", "split"]));
    expect(document.activeElement).toBe(other);
  });

  it("lands on the bar itself when the only verbs left are others", async () => {
    const bar = (verbs: Parameters<typeof itemsOf>[0]) => (
      <ActionBar
        placement={{ form: "inline" }}
        items={itemsOf(verbs)}
        onVerb={vi.fn()}
      />
    );
    const { rerender } = render(bar(["hear", "keep"]));
    screen.getByRole("button", { name: "Keep" }).focus();
    rerender(bar(["hear"]));
    await frame();
    expect(document.activeElement).toBe(
      screen.getByRole("group", { name: "Actions" }),
    );
  });
});

describe("ActionBar disabled reason text", () => {
  it("reads at the small text size, not the micro size, in the secondary colour", () => {
    const rule = cssRules(systemCss()).find((r) =>
      r.selectors.some((x) => x === ".sys-actions-reason"),
    );
    expect(rule?.body).toContain("font-size: var(--font-size-small)");
    expect(rule?.body).toContain("color: var(--color-text-secondary)");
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

const barStories = composeStories({
  ...stories,
  RangeSplit: { ...stories.RangeSplit, play: undefined },
  RangeSplitNarrow: { ...stories.RangeSplitNarrow, play: undefined },
  RangeWithGap: { ...stories.RangeWithGap, play: undefined },
});

describe("ActionBar over resolved selections", () => {
  const barNames = () =>
    within(screen.getByRole("toolbar", { name: "Actions" }))
      .getAllByRole("button")
      .filter((button) => !button.classList.contains("sys-scope"))
      .map((button) => button.getAttribute("aria-label") ?? button.textContent);
  const click = (name: string) =>
    userEvent.click(screen.getByRole("button", { name }));
  const primaries = (canvas: HTMLElement) =>
    canvas.querySelectorAll(".primary");
  const objectName = (canvas: HTMLElement) =>
    canvas.querySelector(".sys-actions-object")?.textContent;
  const menuLabels = (menu: HTMLElement) =>
    within(menu)
      .getAllByRole("menuitem")
      .map((item) => item.textContent);

  it.each([
    [
      "Words",
      [
        "Hear",
        "Split",
        "Comment",
        "Fix text",
        "Record",
        "More",
        "Inspect",
        "Cut",
      ],
    ],
    [
      "Range",
      [
        "Hear",
        "Split",
        "Comment",
        "Record",
        "Export",
        "More",
        "Inspect",
        "Cut",
      ],
    ],
    ["Clip", ["Hear", "Split", "Comment", "Cut", "More", "Inspect"]],
    ["Seam", ["Hear", "Join type", "Keep", "Comment", "Inspect"]],
    ["Comment", ["Comment", "Remove", "Inspect", "Resolve"]],
    ["Multi", ["Hear", "Split", "Comment", "Cut", "More", "Inspect"]],
    ["ReadOnly", ["Hear", "Comment", "More"]],
    [
      "PhoneDockPlayhead",
      ["Split", "Add chapter", "Record", "Paste", "Export", "More"],
    ],
    [
      "PhoneDockPlayhead390",
      ["Split", "Add chapter", "Record", "Paste", "Export", "More"],
    ],
  ] as const)("%s draws its verbs in order", async (name, names) => {
    await show(barStories[name]);
    expect(barNames()).toEqual(names);
  });

  it("sends the verb pressed from words", async () => {
    await show(barStories.Words);
    await click("Hear");
    expect(barStories.Words.args.onVerb).toHaveBeenLastCalledWith("hear");
    await click("Cut");
    expect(barStories.Words.args.onVerb).toHaveBeenLastCalledWith("cut");
  });

  it("names the scope of a range, the count of a multi, and no primary or scope where none applies", async () => {
    await show(barStories.Range);
    expect(screen.getByText("All")).toBeVisible();
    await show(barStories.Multi);
    expect(screen.getByText("3 selected")).toBeInTheDocument();
    expect(primaries(await show(barStories.Clip))).toHaveLength(0);
    const readOnly = await show(barStories.ReadOnly);
    expect(readOnly.querySelector(".sys-scope")).toBeNull();
  });

  it("offers the range verbs in More over a gap with ripple off", async () => {
    await show(barStories.RangeWithGap);
    expect(screen.getByRole("img", { name: "Leave gap" })).toBeVisible();
    await click("More");
    expect(
      menuLabels(await screen.findByRole("menu", { name: "More actions" })),
    ).toEqual([
      "Mute",
      "Fill room tone",
      "Move to speaker",
      "Copy",
      "Save as segment",
      "Insert segment",
    ]);
  });

  it("pairs Hear before and after on a suggestion with one primary", async () => {
    const canvas = await show(barStories.Suggestion);
    expect(
      screen.getByRole("group", { name: "Hear before and after" }),
    ).toBeVisible();
    await click("Hear after");
    expect(barStories.Suggestion.args.onVerb).toHaveBeenLastCalledWith(
      "hearAfter",
    );
    expect(primaries(canvas)).toHaveLength(1);
  });

  it.each(["PhoneDock", "PhoneDock390", "PhoneDockWords"] as const)(
    "%s draws the five-slot dock and opens Inspect",
    async (name) => {
      const canvas = await show(barStories[name]);
      expect(barNames()).toEqual([
        "Inspect",
        "Hear",
        "Keep",
        "Split",
        "Comment",
        "More",
        "Cut",
      ]);
      await click("Inspect");
      expect(barStories[name].args.onVerb).toHaveBeenLastCalledWith("inspect");
      if (name === "PhoneDockWords") expect(objectName(canvas)).toBe("Words");
    },
  );

  it("names a word with its sureness dot", async () => {
    const canvas = await show(barStories.PhoneDockWord);
    expect(objectName(canvas)).toBe("this");
    expect(canvas.querySelector(".sys-actions-object-dot")).not.toBeNull();
  });

  it("names a clip with its Inspect cue", async () => {
    const canvas = await show(barStories.PhoneDockClip);
    expect(objectName(canvas)).toBe("Mira");
    expect(canvas.querySelector(".sys-actions-object-cue")).not.toBeNull();
    expect(barNames()).toEqual([
      "Inspect",
      "Hear",
      "Split",
      "Comment",
      "Cut",
      "More",
    ]);
    await click("Hear");
    expect(barStories.PhoneDockClip.args.onVerb).toHaveBeenLastCalledWith(
      "hear",
    );
  });

  it("docks a suggestion with A/B, Keep and one primary", async () => {
    const canvas = await show(barStories.PhoneDockSuggestion);
    expect(objectName(canvas)).toBe("Suggestion");
    expect(
      screen.getByRole("group", { name: "Hear before and after" }),
    ).toBeVisible();
    expect(primaries(canvas)).toHaveLength(1);
    await click("Keep");
    expect(barStories.PhoneDockSuggestion.args.onVerb).toHaveBeenLastCalledWith(
      "keep",
    );
  });

  it.each([
    ["PhoneDockEnvelopePoint", "Mira point 2", ["Inspect", "Hear", "Remove"]],
    ["PhoneDockChapter", "Chapter", ["Inspect", "Hear", "Fix text", "Remove"]],
    [
      "PhoneDockSocial",
      "Social clip",
      ["Inspect", "Hear", "Comment", "Remove", "Approve"],
    ],
  ] as const)("%s docks its object and verbs", async (name, object, names) => {
    const canvas = await show(barStories[name]);
    expect(objectName(canvas)).toBe(object);
    expect(barNames()).toEqual(names);
  });

  it.each(["RangeSplit", "RangeSplitNarrow"] as const)(
    "%s opens Export options beside the verb, and from More on the dock",
    async (name) => {
      await show(barStories[name]);
      const chevron = screen.getByRole("button", { name: "Export options" });
      expect(chevron).toHaveAttribute("aria-haspopup", "dialog");
      await userEvent.click(chevron);
      const popover = await screen.findByRole("dialog", {
        name: "Export options",
      });
      expect(
        within(popover).getByRole("group", { name: "Source" }),
      ).toBeVisible();
      const soloed = within(popover).getByRole("button", { name: "Soloed" });
      await userEvent.click(soloed);
      expect(soloed).toHaveAttribute("aria-pressed", "true");
      await userEvent.keyboard("{Escape}");
      expect(screen.queryByRole("dialog")).toBeNull();
      expect(chevron).toHaveFocus();

      const dock = within(screen.getByTestId("phone-dock"));
      expect(dock.queryByRole("button", { name: "Export options" })).toBeNull();
      await userEvent.click(dock.getByRole("button", { name: "More" }));
      const menu = await screen.findByRole("menu", { name: "More actions" });
      const labels = menuLabels(menu);
      const exportAt = labels.indexOf("Export");
      expect(exportAt).toBeGreaterThanOrEqual(0);
      expect(labels.slice(exportAt, exportAt + 2)).toEqual([
        "Export",
        "Export options",
      ]);
      await userEvent.click(
        within(menu).getByRole("menuitem", { name: "Export options" }),
      );
      expect(barStories[name].args.onVerb).toHaveBeenLastCalledWith(
        "export",
        "options",
      );
    },
  );
});
