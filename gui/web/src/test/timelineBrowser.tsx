/// <reference types="@vitest/browser-playwright" />
/** Mounting and real input for the timeline components' `*.layout.browser.test.tsx` files. */
import type { ReactNode } from "react";
import { flushSync } from "react-dom";
import { createRoot, type Root } from "react-dom/client";
import { cdp, page } from "vitest/browser";
import { type Point, toRunner } from "./cdpPointer";

let host: HTMLElement | undefined;
let root: Root | undefined;

export const frame = () =>
  new Promise((resolve) => requestAnimationFrame(resolve));

export async function mount(node: ReactNode, width: number, height = 640) {
  unmount();
  await page.viewport(width, height);
  host = document.createElement("div");
  host.style.cssText = `inline-size:${width}px;`;
  document.body.style.margin = "0";
  document.body.appendChild(host);
  root = createRoot(host);
  flushSync(() => root?.render(node));
  await document.fonts.ready;
  await frame();
  await frame();
  return host;
}

export function unmount() {
  root?.unmount();
  host?.remove();
  root = undefined;
  host = undefined;
  document.documentElement.style.fontSize = "";
}

export function one(selector: string): HTMLElement {
  const node = document.querySelector<HTMLElement>(selector);
  if (!node) throw new Error(`Missing ${selector}`);
  return node;
}

export const rect = (selector: string) => one(selector).getBoundingClientRect();

export const hitAt = (x: number, y: number) => document.elementFromPoint(x, y);

export async function forcedColors(value: "active" | "none") {
  await cdp().send("Emulation.setEmulatedMedia", {
    features: [{ name: "forced-colors", value }],
  });
}

export function systemColor(name: "Highlight" | "CanvasText") {
  const probe = document.createElement("div");
  probe.style.forcedColorAdjust = "none";
  probe.style.backgroundColor = name;
  document.body.append(probe);
  const color = getComputedStyle(probe).backgroundColor;
  probe.remove();
  return color;
}

const touch = (type: string, points: Point[]) =>
  cdp().send("Input.dispatchTouchEvent", {
    type: type as "touchStart",
    touchPoints: points.map(toRunner),
  });

/** One finger down, moved by (dx, dy) with a frame per step, then up. */
export async function swipe(from: Point, dx: number, dy = 0, steps = 8) {
  await touch("touchStart", [from]);
  for (let step = 1; step <= steps; step++) {
    await touch("touchMove", [
      { x: from.x + (dx * step) / steps, y: from.y + (dy * step) / steps },
    ]);
    await frame();
  }
  await touch("touchEnd", []);
  await frame();
  await frame();
}

export async function tap(at: Point) {
  await touch("touchStart", [at]);
  await touch("touchEnd", []);
  await frame();
  await frame();
}

export const mouse = (
  type: "mousePressed" | "mouseMoved" | "mouseReleased",
  at: Point,
) =>
  cdp().send("Input.dispatchMouseEvent", {
    type,
    ...toRunner(at),
    button: "left",
    buttons: type === "mouseReleased" ? 0 : 1,
    clickCount: 1,
  });
