import { createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import { ScriptPane } from "./ScriptPane";
import { SCRIPT_TURNS } from "./scriptFixtures";

let host: HTMLElement | undefined;
let root: Root | undefined;

afterEach(() => {
  root?.unmount();
  host?.remove();
  root = undefined;
  host = undefined;
  document.documentElement.style.fontSize = "";
});

const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));

for (const width of [375, 615]) {
  it(`keeps the speaker and time buttons 44 px tall at ${width} px`, async () => {
    await page.viewport(1440, 900);
    expect(matchMedia("(pointer: coarse)").matches).toBe(true);
    host = document.createElement("div");
    host.style.cssText = `inline-size:${width}px;block-size:34rem;`;
    document.body.appendChild(host);
    root = createRoot(host);
    root.render(
      createElement(ScriptPane, {
        turns: SCRIPT_TURNS,
        layout: "desktop",
        onSelect: () => {},
        onSeekTurn: () => {},
        onSpeaker: () => {},
      }),
    );
    await document.fonts.ready;
    await frame();
    await frame();
    const time = host.querySelector<HTMLElement>("button.sys-script-time");
    const speaker = host.querySelector<HTMLElement>(
      "button.sys-script-speaker",
    );
    expect(time).not.toBeNull();
    expect(speaker).not.toBeNull();
    const t = time?.getBoundingClientRect();
    const s = speaker?.getBoundingClientRect();
    expect(t?.height).toBeGreaterThanOrEqual(44);
    if (width < 456) expect(t?.width).toBeGreaterThanOrEqual(80);
    expect(s?.height).toBeGreaterThanOrEqual(44);
  });
}

it("wraps muted margin controls inside a 360 px pane at 200% text on touch", async () => {
  await page.viewport(1440, 900);
  expect(matchMedia("(pointer: coarse)").matches).toBe(true);
  document.documentElement.style.fontSize = "32px";
  host = document.createElement("div");
  host.style.cssText = "inline-size:360px;block-size:34rem;";
  document.body.appendChild(host);
  root = createRoot(host);
  root.render(
    createElement(ScriptPane, {
      turns: SCRIPT_TURNS.map((turn) => ({
        ...turn,
        trackMuted: true as const,
      })),
      layout: "desktop",
      onSelect: () => {},
      onSeekTurn: () => {},
      onSpeaker: () => {},
    }),
  );
  await document.fonts.ready;
  await frame();
  await frame();
  const body = host.querySelector<HTMLElement>(".sys-script-body");
  const margin = host.querySelector<HTMLElement>(".sys-script-margin");
  const note = host.querySelector<HTMLElement>(".sys-script-track-muted");
  const time = host.querySelector<HTMLElement>("button.sys-script-time");
  expect(body).not.toBeNull();
  expect(margin).not.toBeNull();
  expect(note).not.toBeNull();
  expect(time).not.toBeNull();
  const m = margin!.getBoundingClientRect();
  const n = note!.getBoundingClientRect();
  const t = time!.getBoundingClientRect();
  expect(n.left).toBeGreaterThanOrEqual(m.left - 0.5);
  expect(n.right).toBeLessThanOrEqual(m.right + 0.5);
  expect(t.left).toBeGreaterThanOrEqual(m.left - 0.5);
  expect(t.right).toBeLessThanOrEqual(m.right + 0.5);
  expect(t.width).toBeGreaterThanOrEqual(88);
  expect(t.height).toBeGreaterThanOrEqual(88);
  expect(body!.scrollWidth).toBeLessThanOrEqual(body!.clientWidth);
});
