import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { cdp, page } from "vitest/browser";
import { ProjectCardList } from "./ProjectCard";

afterEach(cleanup);

const noop = () => {};

it("reveals a 44 px Remove from list on a real left swipe of a phone row", async () => {
  await page.viewport(390, 844);
  render(
    <ProjectCardList
      variant="row"
      label="Recent episodes"
      projects={[
        {
          id: "rosa",
          name: "Rosa and Maya, week 42",
          meta: "52:10 · edited 2 h ago",
          stage: "edit",
          chip: { text: "Ready", state: "done" },
          peaks: [0.2, 0.8, 0.5],
        },
      ]}
      onOpen={noop}
      actions={{ onReveal: noop, onDuplicate: noop, onRemove: noop }}
    />,
  );
  await document.fonts.ready;
  const row = document.querySelector(".sys-project");
  if (!row) throw new Error("no row");
  const box = row.getBoundingClientRect();
  // CDP takes top-page coordinates; the test page is a (scaled) iframe.
  const frame = window.frameElement?.getBoundingClientRect();
  const scale = frame ? frame.width / window.innerWidth : 1;
  const touch = (type: "touchStart" | "touchMove" | "touchEnd", x: number) =>
    cdp().send("Input.dispatchTouchEvent", {
      type,
      touchPoints:
        type === "touchEnd"
          ? []
          : [
              {
                x: (frame?.x ?? 0) + x * scale,
                y: (frame?.y ?? 0) + (box.y + box.height / 2) * scale,
              },
            ],
    });
  const from = box.right - 40;
  await touch("touchStart", from);
  for (let step = 1; step <= 12; step++)
    await touch("touchMove", from - (100 * step) / 12);
  await touch("touchEnd", from - 100);

  await expect.poll(() => row.getAttribute("data-revealed")).toBe("true");
  const remove = row.querySelector(".sys-project-remove");
  if (!remove) throw new Error("no Remove");
  await expect
    .poll(() => {
      const { x, y, width, height } = remove.getBoundingClientRect();
      return remove.contains(
        document.elementFromPoint(x + width / 2, y + height / 2),
      );
    })
    .toBe(true);
  const target = remove.getBoundingClientRect();
  expect(target.height).toBeGreaterThanOrEqual(43.5);
  expect(target.width).toBeGreaterThanOrEqual(43.5);
});
