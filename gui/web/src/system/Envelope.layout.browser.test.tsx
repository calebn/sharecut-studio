import { afterEach, expect, it, vi } from "vitest";
import {
  forcedColors,
  hitAt,
  mount,
  mouse,
  one,
  rect,
  unmount,
} from "../test/timelineBrowser";
import { Envelope, type EnvelopeProps } from "./Envelope";
import { dbToY } from "./envelopeMath";
import { Lane } from "./Lane";
import { ENVELOPE_POINTS } from "./laneFixtures";

afterEach(unmount);

async function render(props: Partial<EnvelopeProps> = {}) {
  await mount(
    <Lane name="Maya" colorIndex={0} start={0} pxPerSecond={24} width={640}>
      <Envelope
        points={ENVELOPE_POINTS}
        trackName="Maya"
        colorIndex={0}
        start={0}
        pxPerSecond={24}
        width={640}
        duration={3130}
        onSelect={() => {}}
        {...props}
      />
    </Lane>,
    640,
  );
}

it("takes a pointer only along a 12 px strip at the line, and adds there", async () => {
  const onAdd = vi.fn();
  await render({ onAdd });
  const lane = rect(".sys-lane");
  // After the last point (13 s) the line runs flat at 0 dB.
  const x = lane.left + 13 * 24 + 40;
  const zero = lane.top + dbToY(0, 72);
  const onStrip = [-8, -5, 0, 5, 8].map((dy) =>
    Boolean(hitAt(x, zero + dy)?.classList.contains("sys-env-band")),
  );
  expect(onStrip).toEqual([false, true, true, true, false]);
  expect(hitAt(x, lane.top + 50)?.closest(".sys-env-band")).toBeNull();
  (hitAt(x, zero) as HTMLElement).dispatchEvent(
    new MouseEvent("click", { bubbles: true, clientX: x, clientY: zero }),
  );
  expect(onAdd).toHaveBeenCalledOnce();
});

it("keeps the line, the dots and the selected ring visible under forced colors", async () => {
  await forcedColors("active");
  try {
    await render({ selected: "env-3" });
    expect(getComputedStyle(one(".sys-env-line")).stroke).not.toBe("none");
    expect(getComputedStyle(one(".sys-env-dot")).backgroundColor).not.toBe(
      "rgba(0, 0, 0, 0)",
    );
    const ring = getComputedStyle(one("[data-selected] .sys-env-dot"));
    expect(ring.outlineStyle).toBe("solid");
    expect(ring.outlineColor).not.toBe(ring.backgroundColor);
  } finally {
    await forcedColors("none");
  }
});

it("draws the drag readout above the dragged point", async () => {
  await render({ onDragStart: () => true, onMove: () => {} });
  const dot = rect('.sys-env-point[data-id="env-4"]');
  const from = { x: dot.left + dot.width / 2, y: dot.top + dot.height / 2 };
  await mouse("mousePressed", from);
  await mouse("mouseMoved", { x: from.x + 24, y: from.y });
  await expect.poll(() => document.querySelector(".sys-readout")).toBeTruthy();
  expect(rect(".sys-readout").bottom).toBeLessThanOrEqual(dot.top);
  await mouse("mouseReleased", { x: from.x + 24, y: from.y });
});
