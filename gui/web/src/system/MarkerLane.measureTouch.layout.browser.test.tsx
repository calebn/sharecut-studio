import { afterEach, expect, it, vi } from "vitest";
import {
  hitAt,
  mount,
  rect,
  swipe,
  tap,
  unmount,
} from "../test/timelineBrowser";
import { ALL_KINDS } from "./laneFixtures";
import { MarkerLane, type MarkerLaneProps } from "./MarkerLane";

afterEach(unmount);

async function render(props: Partial<MarkerLaneProps> = {}) {
  await mount(
    <MarkerLane
      markers={ALL_KINDS}
      authoritativeMarkers={ALL_KINDS}
      start={0}
      pxPerSecond={6}
      width={360}
      duration={3130}
      onSelect={() => {}}
      onDragStart={() => true}
      onDrag={() => {}}
      onDragEnd={() => {}}
      {...props}
    />,
    360,
  );
}

const button = (name: string) =>
  [...document.querySelectorAll("button")].find((el) =>
    el.getAttribute("aria-label")?.startsWith(name),
  )!;

const ownerAt = (x: number) => {
  const lane = rect(".sys-markers");
  const el = hitAt(x, lane.top + lane.height / 2);
  return (
    el?.closest("[data-edge]")?.getAttribute("data-edge") ??
    el?.closest("button")?.getAttribute("aria-label")?.split(",")[0] ??
    null
  );
};

it("gives every marker on a phone lane its own unbroken touch area", async () => {
  await render({ touch: true });
  const lane = rect(".sys-markers");
  const runs: string[] = [];
  for (let x = lane.left + 1; x < lane.right; x += 1) {
    const owner = ownerAt(x);
    if (owner && runs.at(-1) !== owner) runs.push(owner);
  }
  expect(runs).toEqual([
    "Chapter Cold open",
    "Comment by Maya",
    "Comment by Anneke",
    "Chapter Interview",
    "Clip idea Best joke",
    "Clip idea Tight intro",
  ]);
});

it("keeps a selected bracket's touch edges inside it, with the middle left to move it", async () => {
  // No `touch` prop: the coarse pointer does it.
  await render({ selected: ["sc-joke"] });
  const joke = button("Clip idea Best joke").getBoundingClientRect();
  const edges = [
    ...document.querySelectorAll(".sys-marker[data-selected] .sys-marker-edge"),
  ].map((el) => el.getBoundingClientRect());
  expect(edges).toHaveLength(2);
  for (const edge of edges) {
    expect(edge.width).toBeCloseTo(joke.width * 0.34, 0);
    expect(edge.left).toBeGreaterThanOrEqual(joke.left - 1);
    expect(edge.right).toBeLessThanOrEqual(joke.right + 1);
  }
  expect(ownerAt(joke.left + 6)).toBe("start");
  expect(ownerAt(joke.right - 6)).toBe("end");
  expect(ownerAt(joke.left + joke.width / 2)).toBe("Clip idea Best joke");
});

it("moves only a selected marker under one finger, and a tap selects", async () => {
  const onSelect = vi.fn();
  const onDrag = vi.fn();
  await render({ selected: ["sc-joke"], onSelect, onDrag });
  const intro = button("Clip idea Tight intro");
  const joke = button("Clip idea Best joke");
  expect(getComputedStyle(intro).touchAction).toBe("auto");
  expect(getComputedStyle(joke).touchAction).toBe("none");
  const centre = (el: Element) => {
    const box = el.getBoundingClientRect();
    return { x: box.left + box.width / 2, y: box.top + box.height / 2 };
  };
  await swipe(centre(intro), 30);
  expect(onDrag).not.toHaveBeenCalled();
  await tap(centre(intro));
  await expect.poll(() => onSelect.mock.calls.at(-1)?.[0]).toBe("sc-intro");
  await swipe(centre(joke), -72);
  await expect.poll(() => onDrag.mock.calls.at(-1)?.[0]).toBe("sc-joke");
});
