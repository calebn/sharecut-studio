import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { RoomView } from "./RoomView";
import type { RoomPerson } from "./roomViewModel";

const me: RoomPerson = {
  role: "guest",
  person: { name: "Ava", colorIndex: 0 },
  you: true,
  presence: "live",
  connection: "good",
  level: 1,
  speaking: true,
};

const others: RoomPerson[] = [
  {
    role: "host",
    person: { name: "Maya", colorIndex: 1 },
    presence: "live",
    connection: "good",
    level: 1,
    speaking: true,
  },
  {
    role: "guest",
    person: { name: "Bo", colorIndex: 2 },
    presence: "live",
    connection: "good",
    level: 1,
    speaking: true,
  },
  {
    role: "guest",
    person: { name: "Cy", colorIndex: 3 },
    presence: "live",
    connection: "good",
    level: 1,
    speaking: true,
  },
];

function element(parent: Element, selector: string): HTMLElement {
  const node = parent.querySelector<HTMLElement>(selector);
  if (!node) throw new Error(`Missing ${selector}`);
  return node;
}

function textRects(node: HTMLElement) {
  const range = document.createRange();
  range.selectNodeContents(node);
  const rects = Array.from(range.getClientRects());
  expect(rects.length).toBeGreaterThan(0);
  return rects;
}

for (const count of [2, 4]) {
  for (const rootPX of [16, 32]) {
    for (const direction of ["ltr", "rtl"]) {
      for (const railOpen of [true, false]) {
        it(`clears the full desktop ring for ${count} people at ${rootPX}px ${direction} ${railOpen ? "with" : "without"} Comments`, async () => {
          await page.viewport(768, 720);
          const html = document.documentElement;
          const oldSize = html.style.fontSize;
          const oldDirection = html.dir;
          const container = document.createElement("div");
          container.style.cssText = "inline-size:768px;block-size:720px;";
          document.body.appendChild(container);
          const root = createRoot(container);
          const devices = vi.fn();
          const send = vi.fn();
          html.style.fontSize = `${rootPX}px`;
          html.dir = direction;
          try {
            root.render(
              <RoomView
                title="Aligned dialogue"
                seat="guest"
                phase={{ kind: "live", take: 1, clockSec: 60 }}
                viewerWidth="desktop"
                people={[...others.slice(0, count - 1), me]}
                notes={[]}
                selfName="Ava"
                defaultNotesOpen={railOpen}
                onSelfPress={devices}
                onSendNote={send}
                onLeave={() => {}}
                onMute={() => {}}
                onComment={() => {}}
                lookingIn={0}
              />,
            );
            const own = page.getByRole("group", { name: /^Ava, you/ });
            await expect.element(own).toBeVisible();
            await document.fonts.ready;
            const room = element(container, ".sys-room-view");
            const stage = element(room, ".sys-room-view-stage");
            const tile = element(room, ".sys-room-tile:has(.sys-room-devices)");
            tile.scrollIntoView({ block: "center", inline: "nearest" });
            await new Promise((resolve) => requestAnimationFrame(resolve));
            await new Promise((resolve) => requestAnimationFrame(resolve));
            const face = element(tile, ".sys-room-face");
            const name = element(tile, ".sys-room-name");
            const you = element(tile, ".sys-room-you");
            const cue = element(tile, ".sys-room-devices");
            const style = getComputedStyle(face);
            const spread = Number(
              style.boxShadow
                .match(/(-?[\d.]+)px/g)
                ?.at(-1)
                ?.replace("px", "") ?? "NaN",
            );
            expect(Number(style.getPropertyValue("--sys-room-level"))).toBe(1);
            expect(spread).toBeCloseTo(rootPX / 2);
            const fr = face.getBoundingClientRect();
            const tr = tile.getBoundingClientRect();
            const center = {
              x: (fr.left + fr.right) / 2,
              y: (fr.top + fr.bottom) / 2,
            };
            const clearance = (r: DOMRect) =>
              Math.hypot(
                Math.max(r.left - center.x, 0, center.x - r.right),
                Math.max(r.top - center.y, 0, center.y - r.bottom),
              ) -
              fr.width / 2 -
              spread;
            const gaps = {
              name: Math.min(...textRects(name).map(clearance)),
              you: Math.min(...textRects(you).map(clearance)),
              cue: clearance(cue.getBoundingClientRect()),
              cueText: Math.min(...textRects(cue).map(clearance)),
            };
            expect(gaps.name).toBeGreaterThanOrEqual(0);
            expect(gaps.you).toBeGreaterThanOrEqual(0);
            expect(gaps.cue).toBeGreaterThanOrEqual(0);
            expect(gaps.cueText).toBeGreaterThanOrEqual(0);
            expect(fr.left - spread).toBeGreaterThanOrEqual(tr.left - 1);
            expect(fr.right + spread).toBeLessThanOrEqual(tr.right + 1);
            expect(fr.top - spread).toBeGreaterThanOrEqual(tr.top - 1);
            expect(fr.bottom + spread).toBeLessThanOrEqual(tr.bottom + 1);
            expect(name.clientWidth).toBeGreaterThan(0);
            expect(name.scrollWidth - name.clientWidth).toBeLessThanOrEqual(1);
            expect(stage.scrollWidth - stage.clientWidth).toBeLessThanOrEqual(
              1,
            );
            expect(room.scrollWidth - room.clientWidth).toBeLessThanOrEqual(1);
            const insets = Array.from(room.querySelectorAll(".sys-room-tile"))
              .filter((other) => other !== tile)
              .map(
                (other) =>
                  element(other, ".sys-room-face").getBoundingClientRect().top -
                  other.getBoundingClientRect().top,
              );
            expect(
              Math.max(...insets) - Math.min(...insets),
            ).toBeLessThanOrEqual(1);
            await userEvent.click(
              page.getByRole("button", { name: "Devices", exact: true }),
            );
            expect(devices).toHaveBeenCalledOnce();
            if (!railOpen) {
              await userEvent.click(
                page.getByRole("button", { name: "Comments", exact: true }),
              );
            }
            const composer = page.getByRole("textbox", {
              name: "Add a comment",
            });
            await composer.fill("Layout note");
            await userEvent.tab();
            const post = page.getByRole("button", {
              name: "Post",
              exact: true,
            });
            await expect.element(post).toHaveFocus();
            await userEvent.keyboard("{Enter}");
            expect(send).toHaveBeenCalledWith(
              expect.objectContaining({ text: "Layout note" }),
            );
          } finally {
            root.unmount();
            container.remove();
            html.style.fontSize = oldSize;
            html.dir = oldDirection;
          }
        });
      }
    }
  }
}
