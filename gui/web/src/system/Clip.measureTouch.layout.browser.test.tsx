import { useState } from "react";
import { afterEach, expect, it, vi } from "vitest";
import { cdp, page } from "vitest/browser";
import { centreOf, realFinger } from "../test/cdpPointer";
import {
  mountInBrowser,
  must,
  twoFrames,
  unmountFromBrowser,
} from "../test/mountInBrowser";
import { Clip } from "./Clip";

const finger = realFinger(cdp);

afterEach(unmountFromBrowser);

const onDragStart = vi.fn();

/** Two butted bars in a lane that scrolls sideways, as the overlay row does. */
function Lane() {
  const [picked, setPicked] = useState("b");
  return (
    <div className="lane" style={{ inlineSize: 360, overflowX: "auto" }}>
      <div style={{ position: "relative", inlineSize: 900, blockSize: 44 }}>
        {(["a", "b"] as const).map((id, at) => (
          <div
            key={id}
            style={{ position: "absolute", insetBlock: 0, left: at * 160 }}
          >
            <Clip
              id={id}
              name={`Still: ${id}`}
              colorIndex={3}
              start={at * 4}
              duration={4}
              pxPerSecond={40}
              room={{ before: 1, after: 1 }}
              slim
              selected={picked === id}
              onSelect={setPicked}
              onDragStart={onDragStart}
              onDrag={() => {}}
              onDragEnd={() => {}}
            />
          </div>
        ))}
      </div>
    </div>
  );
}

async function show() {
  onDragStart.mockClear();
  await page.viewport(390, 844);
  const host = await mountInBrowser(<Lane />, "margin:var(--space-4);");
  expect(matchMedia("(pointer: coarse)").matches).toBe(true);
  return host;
}

const clip = (id: string) => must(document, `[data-clip-id="${id}"]`);

it("keeps a selected bar's 44 px trim zones inside it, and a tap beside it picks the neighbour", async () => {
  await show();
  const box = clip("b").getBoundingClientRect();
  const zones = [...clip("b").querySelectorAll(".sys-clip-handle")].map(
    (handle) => handle.getBoundingClientRect(),
  );
  expect(zones.map((zone) => zone.width)).toEqual([44, 44]);
  for (const zone of zones) {
    expect(zone.left).toBeGreaterThanOrEqual(box.left);
    expect(zone.right).toBeLessThanOrEqual(box.right);
  }
  const downs: (string | null)[] = [];
  const log = (event: Event) =>
    downs.push(
      (event.target as Element)
        .closest("[data-handle]")
        ?.getAttribute("data-handle") ?? null,
    );
  document.addEventListener("pointerdown", log, true);
  await finger.tap({ x: box.right - 40, y: box.y + box.height - 4 });
  document.removeEventListener("pointerdown", log, true);
  expect(downs).toEqual(["trim-out"]);

  await finger.tap({ x: box.left - 15, y: box.y + box.height / 2 });
  await expect.poll(() => clip("a").hasAttribute("data-selected")).toBe(true);
});

it("pans the lane on a swipe over an unselected bar, and moves only the selected one", async () => {
  const host = await show();
  const scroller = must(host, ".lane");
  const moving = centreOf(clip("b"));
  await finger.down(moving);
  await finger.drag(moving, { x: moving.x - 80, y: moving.y });
  await finger.up();
  await twoFrames();
  expect(onDragStart.mock.calls.map(([id, grip]) => [id, grip])).toEqual([
    ["b", "move"],
  ]);
  expect(scroller.scrollLeft).toBe(0);

  onDragStart.mockClear();
  const still = centreOf(clip("a"));
  await finger.down(still);
  await finger.drag(still, { x: still.x - 60, y: still.y });
  await finger.up();
  await expect.poll(() => scroller.scrollLeft).toBeGreaterThan(20);
  expect(onDragStart).not.toHaveBeenCalled();
});
