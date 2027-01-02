import { afterEach, describe, expect, it } from "vitest";
import { userEvent } from "vitest/browser";
import "../styles/daw.css";

const GATES: [name: string, wrapper: string, className: string][] = [
  ["control", "", "ui-control"],
  ["primary control", "", "ui-control primary"],
  ["icon button", "", "sys-icon-btn"],
  ["link side icon", "sys-link-side", "sys-icon-btn"],
  ["record button", "", "sys-record-btn"],
  ["dock button", "sys-dock", "sys-dock-btn"],
  ["listen comment", "sys-listen-dock", "sys-listen-dock-comment"],
  ["actions dock", "sys-actions sys-actions--dock", "sys-actions-dock-btn"],
  ["advanced switch", "", "sys-adv-switch"],
  ["advanced reset", "", "sys-adv-reset"],
  ["advanced select", "", "sys-adv-select"],
];

afterEach(() => {
  document.body.replaceChildren();
  document.documentElement.removeAttribute("data-theme");
});

function rgb(color: string): number[] {
  const context = document.createElement("canvas").getContext("2d");
  if (!context) throw new Error("no canvas");
  context.fillStyle = color;
  context.fillRect(0, 0, 1, 1);
  return [...context.getImageData(0, 0, 1, 1).data];
}

function luminance(channels: number[]): number {
  const linear = (c: number) => {
    const s = c / 255;
    return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4;
  };
  const [r = 0, g = 0, b = 0] = channels;
  return 0.2126 * linear(r) + 0.7152 * linear(g) + 0.0722 * linear(b);
}

function ringContrast(element: HTMLElement, surface: string): number {
  let alpha = 1;
  for (let node: Element | null = element; node; node = node.parentElement) {
    alpha *= Number(getComputedStyle(node).opacity);
  }
  const under = rgb(surface);
  const ring = rgb(getComputedStyle(element).outlineColor).map(
    (c, i) => c * alpha + (under[i] ?? 0) * (1 - alpha),
  );
  const a = luminance(ring);
  const b = luminance(under);
  return (Math.max(a, b) + 0.05) / (Math.min(a, b) + 0.05);
}

describe.each(["light", "dark"])("a focused gate, %s theme", (theme) => {
  it.each(GATES)("%s keeps a 3:1 ring and stays dim", async (...gate) => {
    const [, wrapper, className] = gate;
    document.documentElement.dataset.theme = theme;
    const host = document.body.appendChild(document.createElement("div"));
    host.className = wrapper;
    host.style.background = "var(--color-bg-surface)";
    const control = host.appendChild(document.createElement("button"));
    control.className = className;
    control.setAttribute("aria-disabled", "true");
    control.textContent = "Label";
    const dimAtRest = Number(getComputedStyle(control).opacity);
    expect(dimAtRest).toBeLessThan(1);

    await userEvent.tab();
    expect(control.matches(":focus-visible")).toBe(true);
    expect(getComputedStyle(control).outlineStyle).toBe("solid");
    await expect
      .poll(() => ringContrast(control, getComputedStyle(host).backgroundColor))
      .toBeGreaterThanOrEqual(3);
    const ink = getComputedStyle(control).getPropertyValue(
      "-webkit-text-fill-color",
    );
    expect(ink).not.toBe(getComputedStyle(control).color);
  });
});

describe("a focused control that is not gated", () => {
  it.each(["ui-control", "ui-control primary", "sys-icon-btn"])(
    "%s shows a ring outside its edge on keyboard focus",
    async (className) => {
      const control = document.body.appendChild(
        document.createElement("button"),
      );
      control.className = className;
      control.textContent = "Label";
      await userEvent.tab();
      expect(control.matches(":focus-visible")).toBe(true);
      const style = getComputedStyle(control);
      expect(style.outlineStyle).toBe("solid");
      expect(Number.parseFloat(style.outlineWidth)).toBeGreaterThanOrEqual(2);
      expect(Number.parseFloat(style.outlineOffset)).toBeGreaterThanOrEqual(0);
    },
  );
});

// A checked track is the accent colour, so a ring drawn on or inside it can't be seen.
describe.each(["light", "dark"])("a checked switch, %s theme", (theme) => {
  it.each(["command-palette-body", "bottom-sheet"])(
    "rings outside its track in the %s",
    async (wrapper) => {
      document.documentElement.dataset.theme = theme;
      const host = document.body.appendChild(document.createElement("div"));
      host.className = wrapper;
      const control = host.appendChild(document.createElement("input"));
      control.type = "checkbox";
      control.checked = true;
      control.className = "sys-adv-switch";
      await userEvent.tab();
      expect(control.matches(":focus-visible")).toBe(true);
      const style = getComputedStyle(control);
      expect(style.outlineStyle).toBe("solid");
      expect(Number.parseFloat(style.outlineOffset)).toBeGreaterThanOrEqual(0);
      expect(style.boxShadow).toBe("none");
    },
  );
});
