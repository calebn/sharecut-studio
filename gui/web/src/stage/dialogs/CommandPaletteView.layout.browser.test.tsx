import { createRoot, type Root } from "react-dom/client";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import "../../styles/daw.css";
import { CommandPaletteView } from "./CommandPaletteView";
import { PALETTE_GESTURES } from "./paletteSearch";

let host: HTMLElement | undefined;
let root: Root | undefined;

afterEach(() => {
  root?.unmount();
  host?.remove();
  root = undefined;
  host = undefined;
  document.documentElement.style.fontSize = "";
});

const apart = (a: DOMRect, b: DOMRect) =>
  a.right <= b.left + 0.5 ||
  b.right <= a.left + 0.5 ||
  a.bottom <= b.top + 0.5 ||
  b.bottom <= a.top + 0.5;

for (const [width, rootPx] of [
  [320, 24],
  [390, 16],
] as const) {
  it(`keeps each gesture row's parts apart and wraps only when needed at ${width} px, ${rootPx} px text`, async () => {
    await page.viewport(width, 844);
    document.documentElement.style.fontSize = `${rootPx}px`;
    host = document.body.appendChild(document.createElement("div"));
    root = createRoot(host);
    root.render(
      <CommandPaletteView
        open
        commands={[]}
        gestures={PALETTE_GESTURES}
        focusSearchOnOpen={false}
        onClose={() => {}}
        onRun={() => {}}
        onRemap={() => {}}
      />,
    );
    await expect
      .element(page.getByRole("group", { name: "Gestures" }))
      .toBeVisible();
    await document.fonts.ready;
    const rows = [
      ...document.querySelectorAll<HTMLElement>(
        ".command-palette-gesture-item",
      ),
    ];
    expect(rows).toHaveLength(PALETTE_GESTURES.length);
    for (const row of rows) {
      const where = row.textContent ?? "";
      const name = row.querySelector(".command-palette-gesture-name");
      const result = row.querySelector<HTMLElement>(
        ".command-palette-gesture-result",
      );
      if (!name || !result) throw new Error(`A part is missing: ${where}`);
      const box = row.getBoundingClientRect();
      const a = name.getBoundingClientRect();
      const b = result.getBoundingClientRect();
      expect(apart(a, b), where).toBe(true);
      for (const part of [a, b]) {
        expect(part.left, where).toBeGreaterThanOrEqual(box.left - 0.5);
        expect(part.right, where).toBeLessThanOrEqual(box.right + 0.5);
      }
      if (b.top >= a.bottom - 1) {
        const clone = result.cloneNode(true) as HTMLElement;
        clone.style.cssText =
          "position:absolute;visibility:hidden;white-space:nowrap;flex:none;inline-size:max-content";
        row.append(clone);
        const oneLine = clone.getBoundingClientRect().width;
        clone.remove();
        const style = getComputedStyle(row);
        const room =
          row.clientWidth -
          Number.parseFloat(style.paddingLeft) -
          Number.parseFloat(style.paddingRight);
        expect(
          a.width + (Number.parseFloat(style.columnGap) || 0) + oneLine,
          `${where}: wrapped though it fits one line`,
        ).toBeGreaterThan(room - 0.5);
      }
    }
    expect(document.documentElement.scrollWidth).toBeLessThanOrEqual(width);
  });
}
