import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";
import { page } from "vitest/browser";
import "../../styles/daw.css";
import { type ChooserTarget, TargetChooser } from "./TargetChooser";

let host: HTMLElement | undefined;
let root: Root | undefined;

afterEach(() => {
  root?.unmount();
  host?.remove();
  root = undefined;
  host = undefined;
  document.documentElement.style.fontSize = "";
});

const target = (
  id: string,
  kind: ChooserTarget["kind"],
  label: string,
  tag?: string,
): ChooserTarget => ({ id, kind, trackColorIndex: 0, label, tag });

const FIVE = [
  target("clip-1", "clip", "Maya take 2"),
  target("seam-1", "seam", "Cut at 12:04.3"),
  target(
    "word-1",
    "word",
    "“welcome to the show, and thank you for joining us on this long and winding episode”",
  ),
  target("point-1", "envelope-point", "-3.0 dB at 12:04.3"),
  target("comment-1", "comment", "Check the level here"),
];
const TAGGED = [
  target("a", "envelope-point", "1.00× at 00:09.800", "1.00×"),
  target("b", "envelope-point", "0.80× at 00:10.000", "0.80×"),
  target("c", "comment", "Check the level here"),
];

/** A fan in a box as wide as the phone, pressed at `x`, `y`. */
async function mount(options: {
  width: number;
  rootPx: number;
  targets: ChooserTarget[];
  x?: number;
  y?: number;
  height?: number;
  over?: string;
  lifted?: boolean;
}) {
  const { width, height = 320, x = 160, y = 256 } = options;
  await page.viewport(width, 700);
  document.documentElement.style.fontSize = `${options.rootPx}px`;
  document.body.style.margin = "0";
  host = document.body.appendChild(document.createElement("div"));
  host.style.cssText = `position:relative;overflow:hidden;inline-size:${width}px;block-size:${height}px;`;
  root = createRoot(host);
  root.render(
    <TargetChooser
      targets={options.targets}
      anchor={{ x, y }}
      bounds={{ left: 0, top: 0, right: width, bottom: height }}
      over={options.over}
      lifted={options.lifted}
      onPick={() => {}}
      onCancel={() => {}}
    />,
  );
  await expect.element(page.getByRole("menu")).toBeVisible();
  await document.fonts.ready;
  return host.getBoundingClientRect();
}

const all = (selector: string) => [
  ...document.querySelectorAll<HTMLElement>(selector),
];
const rects = (selector: string) =>
  all(selector).map((el) => el.getBoundingClientRect());
const captionEl = () => {
  const el = document.querySelector<HTMLElement>(
    ".edit-target-chooser-caption",
  );
  if (!el) throw new Error("No caption");
  return el;
};
const apart = (a: DOMRect, b: DOMRect) =>
  a.right <= b.left ||
  b.right <= a.left ||
  a.bottom <= b.top ||
  b.bottom <= a.top;

describe("TargetChooser layout", () => {
  for (const cell of [
    { name: "360 px", width: 360, rootPx: 16 },
    { name: "320 px at 24 px text", width: 320, rootPx: 24 },
    { name: "393 px at 24 px text", width: 393, rootPx: 24 },
    { name: "a short box at 24 px text", width: 393, rootPx: 24, height: 260 },
  ]) {
    it(`keeps five chips apart, touchable and in the box, with the caption, in ${cell.name}`, async () => {
      const y = cell.height ? 180 : 256;
      const box = await mount({
        ...cell,
        y,
        targets: FIVE,
        over: "word-1",
      });
      const chips = all("[data-target-id]");
      expect(chips).toHaveLength(5);
      for (const [i, chip] of chips.entries()) {
        const r = chip.getBoundingClientRect();
        expect(chip.offsetWidth).toBeGreaterThanOrEqual(44);
        expect(chip.offsetHeight).toBeGreaterThanOrEqual(44);
        expect(r.left - box.left).toBeGreaterThanOrEqual(15.5);
        expect(box.right - r.right).toBeGreaterThanOrEqual(15.5);
        expect(r.top).toBeGreaterThanOrEqual(box.top + 15.5);
        const hit = document.elementFromPoint(
          r.left + r.width / 2,
          r.top + r.height / 2,
        );
        expect(chip.contains(hit), `${chip.dataset.targetId} hit`).toBe(true);
        for (const other of chips.slice(i + 1)) {
          expect(
            apart(r, other.getBoundingClientRect()),
            `${chip.dataset.targetId} and ${other.dataset.targetId}`,
          ).toBe(true);
        }
      }
      const caption = captionEl();
      const c = caption.getBoundingClientRect();
      expect(caption.scrollWidth).toBeGreaterThan(caption.clientWidth);
      expect(getComputedStyle(caption).textOverflow).toBe("ellipsis");
      expect(c.left - box.left).toBeGreaterThanOrEqual(15.5);
      expect(box.right - c.right).toBeGreaterThanOrEqual(15.5);
      expect(c.top).toBeGreaterThanOrEqual(box.top);
      expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(
        cell.width,
      );
    });
  }

  it("shows the whole lifted hint at large text, inside the gutters and clear of the chips", async () => {
    const box = await mount({
      width: 360,
      rootPx: 32,
      targets: FIVE,
      lifted: true,
    });
    const caption = captionEl();
    expect(caption).toHaveTextContent("Tap an item, or tap away");
    expect(caption.scrollWidth).toBeLessThanOrEqual(caption.clientWidth);
    const hint = caption.getBoundingClientRect();
    expect(hint.left - box.left).toBeGreaterThanOrEqual(16);
    expect(box.right - hint.right).toBeGreaterThanOrEqual(16);
    for (const chip of rects("[data-target-id]")) {
      expect(apart(hint, chip)).toBe(true);
    }
  });

  for (const cell of [
    { name: "above the point in 320 px", width: 320, rootPx: 16, y: 256 },
    { name: "below the point at 24 px text", width: 393, rootPx: 24, y: 40 },
  ]) {
    it(`keeps envelope-point tags in the gutters and clear of the caption, ${cell.name}`, async () => {
      const box = await mount({ ...cell, targets: TAGGED, over: "b" });
      const tags = rects(".edit-target-chooser-tag");
      expect(tags).toHaveLength(2);
      const caption = captionEl().getBoundingClientRect();
      for (const tag of tags) {
        expect(tag.left - box.left).toBeGreaterThanOrEqual(16);
        expect(box.right - tag.right).toBeGreaterThanOrEqual(16);
        expect(apart(tag, caption)).toBe(true);
      }
      // Chips overlap below the point at 200% text, and their tags with them.
      const [first, second] = tags;
      if (!first || !second) throw new Error("Missing tag");
      if (cell.rootPx === 16) expect(apart(first, second)).toBe(true);
    });
  }
});
