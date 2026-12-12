import { renderHook } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import type { BarItem } from "./actionBarSlots";
import { useFloatingFold } from "./useFloatingFold";

const item = (id: BarItem["id"]): BarItem => ({ id });
const ITEMS = [
  item("hear"),
  item("split"),
  item("comment"),
  item("more"),
  item("inspect"),
];
const MORE = [item("mute")];
const BUTTON = 100;

function bar(width: number) {
  let drawn = 0;
  const row = {
    current: {
      get scrollWidth() {
        return drawn * BUTTON;
      },
      clientWidth: width,
      contains: () => false,
      querySelector: () => null,
      parentElement: { offsetWidth: width, dataset: {} },
    } as unknown as HTMLElement,
  };
  return {
    row,
    draw: (count: number) => {
      drawn = count;
    },
  };
}

function fold(
  width: number,
  avail: number | null,
  list: readonly BarItem[] = ITEMS,
) {
  const { row, draw } = bar(width);
  return renderHook(
    (limit: number | null) => {
      const out = useFloatingFold({
        row,
        items: list,
        more: MORE,
        avail: limit,
        shape: "",
      });
      draw(out.items.length);
      return out;
    },
    { initialProps: avail },
  );
}

const ids = (list: readonly BarItem[]) => list.map((entry) => entry.id);

describe("useFloatingFold", () => {
  it("leaves the bar whole while the row fits", () => {
    expect(fold(500, 500).result.current.items).toEqual(ITEMS);
  });

  it("folds trailing verbs into More until the row fits, keeping Inspect where it fits", () => {
    const out = fold(300, 300).result.current;
    expect(out.items.length * BUTTON).toBeLessThanOrEqual(300);
    expect(ids(out.items)).toContain("more");
    expect(ids(out.items)).toContain("inspect");
    expect(ids(out.more)).toContain("comment");
    expect(ids(out.more)).toContain("mute");
  });

  it("keeps Split on the bar and folds Hear first", () => {
    const out = fold(300, 300).result.current;
    expect(ids(out.items)).toContain("split");
    expect(ids(out.more)).toContain("hear");
  });

  it("moves Inspect into More only when nothing else is left to fold", () => {
    const out = fold(100, 100).result.current;
    expect(ids(out.items)).toEqual(["more"]);
    expect(ids(out.more)).toContain("inspect");
  });

  it("unfolds when the room comes back", () => {
    const view = fold(300, 300);
    expect(view.result.current.items.length).toBeLessThan(ITEMS.length);
    view.rerender(null);
    expect(view.result.current.items).toEqual(ITEMS);
  });

  it("keeps a disabled verb's reason linked: on the verb, or on More once it folds", () => {
    const gated: BarItem = { id: "comment", disabledReason: "Needs a word" };
    const list = [item("hear"), item("split"), gated, item("more")];
    const whole = fold(500, 500, list).result.current;
    expect(
      whole.items.find((entry) => entry.id === "comment")?.describedBy,
    ).toBeTruthy();
    const folded = fold(200, 200, list).result.current;
    expect(ids(folded.items)).not.toContain("comment");
    expect(
      folded.items.find((entry) => entry.id === "more")?.describedBy,
    ).toBeTruthy();
  });
});
