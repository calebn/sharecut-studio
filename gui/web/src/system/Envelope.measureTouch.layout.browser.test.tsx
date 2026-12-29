import { afterEach, expect, it, vi } from "vitest";
import {
  frame,
  hitAt,
  mount,
  one,
  rect,
  swipe,
  tap,
  unmount,
} from "../test/timelineBrowser";
import { Envelope } from "./Envelope";
import { dbToGain, dbToY, gainToDb } from "./envelopeMath";
import { Lane } from "./Lane";
import { ENVELOPE_POINTS } from "./laneFixtures";

afterEach(unmount);

/** A lane in a scroller wider than the phone, as the timeline pans. */
async function render(onAdd = vi.fn()) {
  await mount(
    <div data-testid="scroller" style={{ overflowX: "auto" }}>
      <Lane
        name="Maya"
        colorIndex={0}
        height={104}
        start={0}
        pxPerSecond={24}
        width={800}
      >
        <Envelope
          points={ENVELOPE_POINTS}
          trackName="Maya"
          colorIndex={0}
          height={104}
          start={0}
          pxPerSecond={24}
          width={800}
          duration={3130}
          onSelect={() => {}}
          onAdd={onAdd}
          onMove={() => {}}
        />
      </Lane>
    </div>,
    360,
  );
  return onAdd;
}

/** Halfway in time between two points: the line is there at the mean gain. */
const onLine = (seconds: number, from: number, to: number) => {
  const lane = rect(".sys-lane");
  const db = gainToDb((dbToGain(from) + dbToGain(to)) / 2);
  return { x: lane.left + seconds * 24, y: lane.top + dbToY(db, 104) };
};

it("hits a point over 44 px with a 24 px add strip, adds on a tap, and pans from a swipe on the line and not on a point", async () => {
  const onAdd = await render();
  const dot = one('.sys-env-point[data-id="env-4"]');
  const box = dot.getBoundingClientRect();
  expect([box.width, box.height]).toEqual([44, 44]);
  const x = box.left + 22;
  const y = box.top + 22;
  for (const [dx, dy] of [
    [-21, 0],
    [21, 0],
    [0, -21],
    [0, 21],
  ]) {
    expect(hitAt(x + dx!, y + dy!)?.closest(".sys-env-point")).toBe(dot);
  }
  const lane = rect(".sys-lane");
  const after = { x: lane.left + 13 * 24 + 20, y: lane.top + dbToY(0, 104) };
  expect(hitAt(after.x, after.y + 11)?.classList).toContain("sys-env-band");
  expect(hitAt(after.x, after.y + 14)?.classList.contains("sys-env-band")).toBe(
    false,
  );

  // Tap before any swipe: Chromium can take a tap after a fling as its stop.
  await tap(onLine(11.5, -12, 0));
  await expect.poll(() => onAdd.mock.calls.length).toBe(1);
  const scroller = one('[data-testid="scroller"]');
  const point = rect('.sys-env-point[data-id="env-4"]');
  await swipe({ x: point.left + 22, y: point.top + 22 }, -150);
  for (let i = 0; i < 12; i++) await frame();
  expect(scroller.scrollLeft).toBe(0);
  expect(onAdd).toHaveBeenCalledOnce();
  await swipe(onLine(2.5, 0, -6), -150);
  await expect.poll(() => scroller.scrollLeft).toBeGreaterThan(50);
});
