import { afterEach, expect, it, vi } from "vitest";
import {
  hitAt,
  mount,
  rect,
  swipe,
  tap,
  unmount,
} from "../test/timelineBrowser";
import { Ruler } from "./Ruler";

afterEach(unmount);

async function render() {
  const onSeek = vi.fn();
  const onScrubStart = vi.fn();
  const onDrag = vi.fn();
  await mount(
    <>
      <Ruler
        start={600}
        pxPerSecond={24}
        width={360}
        duration={3130}
        playhead={607.5}
        selection={{ start: 605, end: 610 }}
        onSeek={onSeek}
        onScrubStart={onScrubStart}
        onSelectionDrag={onDrag}
      />
      <div data-testid="below" style={{ blockSize: 72 }} />
    </>,
    360,
  );
  return { onSeek, onScrubStart, onDrag };
}

it("gives each selection knob 44 px on the ruler and none of the row below", async () => {
  await render();
  const ruler = rect(".sys-ruler");
  for (const edge of ["start", "end"]) {
    const handle = rect(`.sys-ruler-handle[data-edge=${edge}]`);
    expect(handle.width).toBe(44);
    expect(handle.top).toBe(ruler.top);
    expect(handle.bottom).toBe(ruler.bottom);
    const below = hitAt(handle.left + 22, ruler.bottom + 1);
    expect(below?.closest(".sys-ruler-handle")).toBeNull();
  }
});

it("leaves a swipe on the body to the browser and seeks on a tap", async () => {
  const { onSeek, onScrubStart } = await render();
  const bar = rect(".sys-ruler-body");
  const y = bar.top + bar.height / 2;
  await swipe({ x: bar.left + 40, y }, 150);
  expect(onSeek).not.toHaveBeenCalled();
  expect(onScrubStart).not.toHaveBeenCalled();
  await tap({ x: bar.left + 300, y });
  await expect.poll(() => onSeek.mock.calls.length).toBe(1);
  expect(onSeek.mock.calls[0]![0]).toBeCloseTo(600 + 300 / 24, 0);
});

it("resizes the selection when a finger drags a knob", async () => {
  const { onDrag } = await render();
  const end = rect(".sys-ruler-handle[data-edge=end]");
  await swipe({ x: end.left + 22, y: end.top + 12 }, 48);
  await expect.poll(() => onDrag.mock.calls.length).toBeGreaterThan(0);
  const [edge, drag] = onDrag.mock.calls.at(-1)!;
  expect(edge).toBe("end");
  expect(drag.seconds).toBeGreaterThan(611);
});
