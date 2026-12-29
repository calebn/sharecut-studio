import { cleanup, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { cdp, page } from "vitest/browser";
import { MARKER_ROW_HEIGHT } from "../utils/layout";
import { Presence, type PresencePerson } from "./Presence";
import { coveredTicks, presenceFlags, presenceHitPx } from "./presenceMath";
import { Ruler } from "./Ruler";
import { rulerStep, rulerTicks } from "./rulerMath";

const WIDTH = 360;
const PX_PER_SECOND = 24;
const HIT = presenceHitPx("coarse");
const noop = () => {};

const two: readonly PresencePerson[] = [
  { id: "maya", name: "Maya Okafor", colorIndex: 0, playhead: 5 },
  { id: "anneke", name: "Anneke de Vries", colorIndex: 1, playhead: 10.5 },
];

afterEach(cleanup);

async function show({
  jumpable = true,
  onGoTo = noop as (id: string) => void,
} = {}) {
  await page.viewport(390, 844);
  const flags = presenceFlags(two, {
    start: 0,
    pxPerSecond: PX_PER_SECOND,
    width: WIDTH,
    hit: HIT,
  });
  const covered = coveredTicks(
    rulerTicks(
      0,
      PX_PER_SECOND,
      WIDTH,
      rulerStep(PX_PER_SECOND, WIDTH / PX_PER_SECOND, 16),
      60,
      16,
    ),
    flags,
    16,
  );
  render(
    <div style={{ position: "relative", inlineSize: WIDTH }}>
      <Ruler
        start={0}
        pxPerSecond={PX_PER_SECOND}
        width={WIDTH}
        duration={60}
        playhead={1}
        covered={covered}
        onSeek={noop}
      />
      {/* The marker row, then lane 1 at 48 px. */}
      <div style={{ blockSize: MARKER_ROW_HEIGHT }} />
      <div data-testid="lane" style={{ blockSize: 72 }} />
      <Presence
        flags={flags}
        rows={[{ id: "lane", top: 48, height: 72 }]}
        start={0}
        pxPerSecond={PX_PER_SECOND}
        width={WIDTH}
        hit={HIT}
        jumpable={new Set(jumpable ? two.map((p) => p.id) : [])}
        onGoTo={onGoTo}
      />
    </div>,
  );
  await document.fonts.ready;
}

const all = (selector: string) => [
  ...document.querySelectorAll<HTMLElement>(selector),
];
const at = (x: number, y: number, selector: string) =>
  document.elementFromPoint(x, y)?.closest(selector) ?? null;

describe("Presence flags on the ruler", () => {
  it("fades the ruler label under a flag", async () => {
    await show();
    const label = (text: string) => {
      const found = all(".sys-ruler-tick-label").find(
        (el) => el.textContent === text,
      );
      if (!found) throw new Error(`no label ${text}`);
      return found;
    };
    await expect.poll(() => getComputedStyle(label("0:05")).opacity).toBe("0");
    expect(getComputedStyle(label("0:00")).opacity).toBe("1");
  });

  it("gives each flag a 44 px press area that takes the press from the ruler, and only there", async () => {
    await show();
    const [first, second] = all("button.sys-presence-hit").map((el) =>
      el.getBoundingClientRect(),
    );
    if (!first || !second) throw new Error("expected two flag buttons");
    for (const box of [first, second]) {
      expect(box.width).toBeGreaterThanOrEqual(43.5);
      expect(box.height).toBeGreaterThanOrEqual(43.5);
    }
    expect(first.right).toBeLessThanOrEqual(second.left);
    expect(at(first.x + 2, first.y + 12, "button.sys-presence-hit")).not.toBe(
      null,
    );
    expect(at(first.x - 4, first.y + 12, ".sys-ruler-body")).not.toBe(null);
    const line = all(".sys-presence-line")[0]?.getBoundingClientRect();
    if (!line) throw new Error("no line");
    const lane = document.querySelector("[data-testid=lane]");
    const laneBox = lane!.getBoundingClientRect();
    expect(first.bottom).toBeLessThanOrEqual(laneBox.top + 0.5);
    expect(
      at(line.x + line.width / 2, laneBox.y + 20, "[data-testid=lane]"),
    ).toBe(lane);
  });

  it("lets the pointer through a flag nobody can jump to", async () => {
    await show({ jumpable: false });
    const flag = all(".sys-presence-flag")[0]!.getBoundingClientRect();
    expect(at(flag.x + 8, flag.y + 8, ".sys-presence")).toBeNull();
  });

  it("jumps on a tap but not on a pan that starts on the flag", async () => {
    const onGoTo = vi.fn();
    await show({ onGoTo });
    const box = all("button.sys-presence-hit")[0]!.getBoundingClientRect();
    // CDP takes top-page coordinates; the test page is a (scaled) iframe.
    const frame = window.frameElement?.getBoundingClientRect();
    const scale = frame ? frame.width / window.innerWidth : 1;
    const point = (dx: number) => ({
      x: (frame?.x ?? 0) + (box.x + box.width / 2 + dx) * scale,
      y: (frame?.y ?? 0) + (box.y + box.height / 2) * scale,
    });
    const touch = (type: "touchStart" | "touchMove" | "touchEnd", dx: number) =>
      cdp().send("Input.dispatchTouchEvent", {
        type,
        touchPoints: type === "touchEnd" ? [] : [point(dx)],
      });
    await touch("touchStart", 0);
    for (let step = 1; step <= 8; step++)
      await touch("touchMove", -(90 * step) / 8);
    await touch("touchEnd", -90);
    await touch("touchStart", 0);
    await touch("touchEnd", 0);
    await expect.poll(() => onGoTo.mock.calls.length).toBeGreaterThan(0);
    expect(onGoTo.mock.calls).toEqual([["maya"]]);
  });

  it("keeps each flag outlined under forced colors", async () => {
    await show();
    await cdp().send("Emulation.setEmulatedMedia", {
      features: [{ name: "forced-colors", value: "active" }],
    });
    try {
      for (const flag of all(".sys-presence-flag")) {
        const style = getComputedStyle(flag);
        expect(style.borderTopStyle).toBe("solid");
        expect(Number.parseFloat(style.borderTopWidth)).toBeGreaterThan(0);
      }
    } finally {
      await cdp().send("Emulation.setEmulatedMedia", {
        features: [{ name: "forced-colors", value: "none" }],
      });
    }
  });
});
