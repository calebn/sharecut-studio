import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";
import { page } from "vitest/browser";
import { BottomSheet } from "./BottomSheet";

let root: Root | undefined;
let shell: HTMLElement | undefined;
afterEach(() => {
  root?.unmount();
  shell?.remove();
  root = undefined;
  shell = undefined;
  document.documentElement.removeAttribute("data-shell");
});

const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));
type Content = "ordinary" | "modifier" | "range";
async function open(
  content: Content,
  width: number,
  height: number,
  column = false,
  numericRange = false,
) {
  await page.viewport(width, height);
  document.documentElement.dataset.shell =
    Math.min(width, height) < 600 ? "phone" : "tablet";
  shell = document.body.appendChild(document.createElement("div"));
  shell.className = "stage-frame";
  root = createRoot(shell.appendChild(document.createElement("main")));
  const label =
    content === "modifier"
      ? "inspector modifier-inspector"
      : content === "range"
        ? "range-actions--sheet"
        : undefined;
  root.render(
    <BottomSheet
      open
      backgroundPolicy="interactive"
      title="Inspector"
      size="half"
      placement={column ? "column" : "sheet"}
      className={
        content === "ordinary" ? undefined : "bottom-sheet--panel-scroll"
      }
      onClose={() => {}}
    >
      <div data-testid="rows">
        <div className={label}>
          {numericRange ? (
            <div className="range-numeric">In and Out</div>
          ) : null}
          {Array.from({ length: 25 }, (_, i) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: fixed fixture rows
            <p key={i}>Inspector field {i}</p>
          ))}
        </div>
        <label>
          Final field
          <input type="text" />
        </label>
      </div>
    </BottomSheet>,
  );
  await document.fonts.ready;
  await frame();
  await frame();
  const panel = document.querySelector<HTMLElement>(".bottom-sheet")!;
  const body = panel.querySelector<HTMLElement>(".bottom-sheet-body")!;
  const rows = body.querySelector<HTMLElement>('[data-testid="rows"]')!;
  return { panel, body, rows };
}

describe("explicit whole-panel scroll mode for modifier and range sheet content", () => {
  for (const content of ["modifier", "range"] as const) {
    for (const [width, height] of [
      [360, 780],
      [667, 360],
      [820, 1000],
    ] as const) {
      it(`${content} half sheet ${width}x${height} retains one scroll area and reachable fields`, async () => {
        const { panel, body, rows } = await open(content, width, height);
        expect(getComputedStyle(panel).overflowY).toBe("auto");
        expect(getComputedStyle(body).overflowY).toBe("visible");
        expect(getComputedStyle(rows).overflowY).toBe("visible");
        expect(getComputedStyle(rows).flex).toBe("0 0 auto");
        expect(getComputedStyle(rows).minHeight).toBe("auto");
        const bounds = panel.getBoundingClientRect();
        const slot = panel.parentElement!.getBoundingClientRect();
        const rem = Number.parseFloat(
          getComputedStyle(document.documentElement).fontSize,
        );
        const expected =
          height <= 40 * rem
            ? Math.min(0.7 * slot.height, 22 * rem)
            : Math.min(0.75 * slot.height, 32 * rem);
        expect(Math.abs(bounds.height - expected)).toBeLessThanOrEqual(1);
        expect(panel.scrollHeight).toBeGreaterThan(panel.clientHeight);
        await expect
          .poll(() => document.activeElement?.getAttribute("aria-label"))
          .toBe("Close");
        const input = rows.querySelector("input")!;
        input.focus();
        await frame();
        expect(document.activeElement).toBe(input);
        expect(input.getBoundingClientRect().bottom).toBeLessThanOrEqual(
          panel.getBoundingClientRect().bottom + 1,
        );
      });
    }
    it(`${content} column retains the body scroll area`, async () => {
      const { panel, body, rows } = await open(content, 820, 1000, true);
      expect(getComputedStyle(panel).overflowY).toBe("hidden");
      expect(getComputedStyle(body).overflowY).toBe("auto");
      expect(getComputedStyle(rows).overflowY).toBe("visible");
      expect(panel.querySelector('button[aria-label="Close"]')).not.toBeNull();
    });
  }
  it("leaves the tablet numeric range half sheet clamped to its short slot", async () => {
    const { panel, body } = await open("range", 820, 1000, false, true);
    const rem = Number.parseFloat(
      getComputedStyle(document.documentElement).fontSize,
    );
    expect(getComputedStyle(panel).maxBlockSize).toBe(
      `min(70%, ${22 * rem}px)`,
    );
    expect(panel.getBoundingClientRect().height).toBeLessThanOrEqual(
      22 * rem + 1,
    );
    expect(getComputedStyle(body).overflowY).toBe("visible");
  });
  it("leaves the ordinary sheet's body and child scrolling unchanged", async () => {
    const { panel, body, rows } = await open("ordinary", 360, 780);
    expect(getComputedStyle(panel).overflowY).toBe("visible");
    expect(getComputedStyle(body).overflowY).toBe("hidden");
    expect(getComputedStyle(rows).overflowY).toBe("auto");
    expect(getComputedStyle(rows).minHeight).toBe("0px");
  });
});
