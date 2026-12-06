import { createRoot } from "react-dom/client";
import { expect, it, vi } from "vitest";
import { page, userEvent } from "vitest/browser";
import { RoomView } from "./RoomView";

const TITLE = "Aligned dialogue and the very long road ahead of the microphone";
const HOST = "AlexandriaMaximilianaDeLaVega";

it.each([
  [320, 568],
  [360, 640],
])(
  "keeps the full waiting status and ordinary controls readable at %s×%s with 200% text",
  async (width, height) => {
    await page.viewport(width, height);
    const oldZoom = document.documentElement.style.fontSize;
    const container = document.createElement("div");
    container.style.cssText = `inline-size:${width}px;block-size:${height}px;`;
    document.body.appendChild(container);
    const root = createRoot(container);
    const devices = vi.fn();
    const leave = vi.fn();
    document.documentElement.style.fontSize = "200%";
    try {
      root.render(
        <RoomView
          title={TITLE}
          seat="guest"
          phase={{ kind: "waiting", host: HOST }}
          viewerWidth="phone"
          people={[
            {
              role: "host",
              person: { name: HOST, colorIndex: 1 },
              presence: "live",
              connection: "good",
            },
            {
              role: "guest",
              person: { name: "Ava", colorIndex: 0 },
              you: true,
              presence: "live",
              connection: "good",
            },
          ]}
          lookingIn={0}
          notes={[]}
          selfName="Ava"
          onSendNote={() => {}}
          onSelfPress={devices}
          onLeave={leave}
          onMute={() => {}}
          onComment={() => {}}
          page
        />,
      );
      await document.fonts.load('400 32px "IBM Plex Sans"', HOST);
      await document.fonts.load('600 32px "IBM Plex Sans"', TITLE);
      await document.fonts.ready;
      const status = page.getByText(`Waiting for ${HOST} to start`, {
        exact: true,
      });
      await expect.element(status).toBeVisible();
      await expect
        .element(page.getByRole("heading", { level: 1, name: TITLE }))
        .toBeVisible();
      const text = status.element();
      const pill = text.closest(".sys-pill");
      const header = text.closest("header");
      const room = header?.parentElement;
      const glyph = pill?.querySelector(".sys-glyph");
      const firstTile = room?.querySelector(".sys-room-tile");
      if (!pill || !header || !room || !glyph || !firstTile) {
        throw new Error("The room header, status, or first tile is missing");
      }
      const labelBox = text.getBoundingClientRect();
      const pillBox = pill.getBoundingClientRect();
      const glyphBox = glyph.getBoundingClientRect();
      const headerBox = header.getBoundingClientRect();
      const titleBox = page
        .getByRole("heading", { level: 1, name: TITLE })
        .element()
        .getBoundingClientRect();
      const range = document.createRange();
      range.selectNodeContents(text);
      const textRects = Array.from(range.getClientRects());
      expect(text.scrollWidth - text.clientWidth).toBeLessThanOrEqual(1);
      expect(text.scrollHeight - text.clientHeight).toBeLessThanOrEqual(1);
      expect(new Set(textRects.map((rect) => rect.top)).size).toBeGreaterThan(
        1,
      );
      for (const rect of textRects) {
        expect(rect.left).toBeGreaterThanOrEqual(
          Math.max(labelBox.left, glyphBox.right, headerBox.left) - 1,
        );
        expect(rect.right).toBeLessThanOrEqual(
          Math.min(labelBox.right, pillBox.right, headerBox.right) + 1,
        );
        expect(rect.top).toBeGreaterThanOrEqual(
          Math.max(labelBox.top, pillBox.top) - 1,
        );
        expect(rect.bottom).toBeLessThanOrEqual(
          Math.min(labelBox.bottom, pillBox.bottom) + 1,
        );
      }
      expect(pillBox.top).toBeGreaterThanOrEqual(titleBox.bottom - 1);
      expect(titleBox.bottom).toBeLessThanOrEqual(headerBox.bottom);
      expect(headerBox.bottom).toBeLessThanOrEqual(height);
      expect(room.scrollWidth - room.clientWidth).toBeLessThanOrEqual(1);
      expect(firstTile.getBoundingClientRect().top).toBeGreaterThanOrEqual(
        headerBox.bottom - 1,
      );
      await userEvent.click(page.getByRole("button", { name: "Devices" }));
      expect(devices).toHaveBeenCalledOnce();
      await userEvent.click(page.getByRole("button", { name: "Leave room" }));
      expect(leave).toHaveBeenCalledOnce();
    } finally {
      root.unmount();
      container.remove();
      document.documentElement.style.fontSize = oldZoom;
    }
  },
);
