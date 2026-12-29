import { createRoot, type Root } from "react-dom/client";
import { afterEach, expect, it } from "vitest";
import { cdp, page } from "vitest/browser";
import "../../styles/daw.css";
import { CreateMenu } from "./CreateMenu";
import { createMenuRows } from "./createMenuRows";

let host: HTMLElement | undefined;
let root: Root | undefined;

afterEach(async () => {
  root?.unmount();
  host?.remove();
  root = undefined;
  host = undefined;
  await cdp().send("Emulation.setEmulatedMedia", { features: [] });
});

async function mount() {
  await page.viewport(800, 600);
  host = document.body.appendChild(document.createElement("div"));
  host.style.cssText = "position:relative;inline-size:600px;block-size:400px;";
  root = createRoot(host);
  root.render(
    <CreateMenu
      rows={createMenuRows({
        lane: true,
        envelopeShown: true,
        clipboardHasAudio: false,
      })}
      time="12:04.3"
      track="Maya"
      anchor={{ x: 300, y: 300 }}
      bounds={{ left: 0, top: 0, right: 600, bottom: 400 }}
      mark={{ top: 216, bottom: 296 }}
      onPick={() => {}}
      onClose={() => {}}
    />,
  );
  await expect.element(page.getByRole("menu")).toBeVisible();
  await document.fonts.ready;
}

it("keeps the icon-to-label gap in a row with a shortcut hint, as in one without", async () => {
  await mount();
  const gaps = [...document.querySelectorAll('[role="menuitem"]')].map(
    (row) => {
      const icon = row.querySelector("svg");
      const label = row.querySelector(".ui-menu-item-label");
      const text = [...(label ?? row).childNodes].find(
        (node) => node.nodeType === Node.TEXT_NODE && node.textContent?.trim(),
      );
      if (!icon || !text) throw new Error("Row has no icon or label text");
      const range = document.createRange();
      range.selectNodeContents(text);
      return {
        hinted: label !== null,
        gap:
          range.getBoundingClientRect().left -
          icon.getBoundingClientRect().right,
      };
    },
  );
  const plain = gaps.find((row) => !row.hinted);
  if (!plain) throw new Error("No row without a hint");
  expect(gaps.some((row) => row.hinted)).toBe(true);
  for (const row of gaps) {
    expect(row.gap).toBeGreaterThanOrEqual(8);
    expect(Math.abs(row.gap - plain.gap)).toBeLessThanOrEqual(1);
  }
});

it("draws its time mark in the system highlight colour under forced colors", async () => {
  await cdp().send("Emulation.setEmulatedMedia", {
    features: [{ name: "forced-colors", value: "active" }],
  });
  await mount();
  const probe = document.body.appendChild(document.createElement("div"));
  probe.style.forcedColorAdjust = "none";
  probe.style.backgroundColor = "Highlight";
  const highlight = getComputedStyle(probe).backgroundColor;
  probe.remove();
  for (const part of ["line", "circle"]) {
    const mark = document.querySelector(`.edit-create-mark ${part}`);
    if (!mark) throw new Error(`No mark ${part}`);
    expect(getComputedStyle(mark).stroke, part).toBe(highlight);
  }
  const menu = document.querySelector(".edit-create-menu");
  if (!menu) throw new Error("No menu");
  const style = getComputedStyle(menu);
  expect(style.borderTopColor).not.toBe(style.backgroundColor);
});
