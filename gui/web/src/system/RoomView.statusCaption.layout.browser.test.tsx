import { createRoot } from "react-dom/client";
import { expect, it } from "vitest";
import { page } from "vitest/browser";
import { RoomView } from "./RoomView";
import type { RoomPerson } from "./roomViewModel";

const RING_PX = 8;

const people: RoomPerson[] = [
  {
    role: "host",
    person: { name: "Maya", colorIndex: 1 },
    presence: "live",
    connection: "good",
  },
  {
    role: "guest",
    person: { name: "Bo", colorIndex: 2 },
    presence: "cantRecord",
  },
  {
    role: "guest",
    person: { name: "Ava", colorIndex: 0 },
    you: true,
    presence: "live",
    connection: "good",
    saving: "saving",
  },
];

function element(parent: Element, selector: string): HTMLElement {
  const node = parent.querySelector<HTMLElement>(selector);
  if (!node) throw new Error(`Missing ${selector}`);
  return node;
}

it.each([
  [320, 568],
  [390, 844],
])(
  "keeps a status caption and the Devices cue clear of the full ring at %s×%s",
  async (width, height) => {
    await page.viewport(width, height);
    const container = document.createElement("div");
    container.style.cssText = `inline-size:${width}px;block-size:${height}px;`;
    document.body.appendChild(container);
    const root = createRoot(container);
    try {
      root.render(
        <RoomView
          title="Aligned dialogue"
          seat="guest"
          phase={{ kind: "live", take: 1, clockSec: 60 }}
          viewerWidth="phone"
          people={people}
          notes={[]}
          selfName="Ava"
          onSelfPress={() => {}}
          onSendNote={() => {}}
          onLeave={() => {}}
          onMute={() => {}}
          onComment={() => {}}
          lookingIn={0}
        />,
      );
      await expect
        .element(page.getByRole("group", { name: /^Ava, you/ }))
        .toBeVisible();
      await document.fonts.ready;
      await new Promise((resolve) => requestAnimationFrame(resolve));
      const room = element(container, ".sys-room-view");
      const own = element(room, ".sys-room-tile:has(.sys-room-devices)");
      const blocked = Array.from(
        room.querySelectorAll<HTMLElement>(".sys-room-tile"),
      ).find((tile) =>
        tile.querySelector(".sys-room-status")?.textContent?.includes("record"),
      );
      expect(blocked, "the Can't record tile").toBeDefined();
      for (const tile of [own, blocked!]) {
        const face = element(tile, ".sys-room-face").getBoundingClientRect();
        const status = element(
          tile,
          ".sys-room-status",
        ).getBoundingClientRect();
        expect(
          status.top - face.bottom,
          "the caption clears the full ring",
        ).toBeGreaterThanOrEqual(RING_PX - 0.5);
      }
      const cue = element(own, ".sys-room-devices").getBoundingClientRect();
      const face = element(own, ".sys-room-face").getBoundingClientRect();
      expect(
        face.top - cue.bottom,
        "the Devices cue clears the full ring",
      ).toBeGreaterThanOrEqual(RING_PX);
    } finally {
      root.unmount();
      container.remove();
    }
  },
);
