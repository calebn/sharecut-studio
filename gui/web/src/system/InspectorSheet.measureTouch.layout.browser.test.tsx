import type { ComponentProps } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import "../styles/daw.css";
import { InspectorSheet } from "./InspectorSheet";
import { DemoDock } from "./inspectorSheetFixtures";
import { CLIP_SECTIONS } from "./inspectorSheetSections";

let host: HTMLElement | undefined;
let root: Root | undefined;

afterEach(() => {
  root?.unmount();
  host?.remove();
  root = undefined;
  host = undefined;
});

async function mount(props: ComponentProps<typeof InspectorSheet>) {
  await page.viewport(360, 740);
  expect(matchMedia("(pointer: coarse)").matches).toBe(true);
  document.body.style.margin = "0";
  host = document.body.appendChild(document.createElement("div"));
  host.style.cssText = "position:relative;inline-size:360px;block-size:700px;";
  root = createRoot(host);
  root.render(<InspectorSheet {...props} />);
  await expect.element(page.getByRole("dialog")).toBeVisible();
  await document.fonts.ready;
}

/** The element is at least 44 px each way and owns its centre and the points 21 px off it. */
function expectTouchTarget(el: HTMLElement) {
  const r = el.getBoundingClientRect();
  expect(r.width).toBeGreaterThanOrEqual(44);
  expect(r.height).toBeGreaterThanOrEqual(44);
  const x = r.left + r.width / 2;
  const y = r.top + r.height / 2;
  for (const [dx, dy] of [
    [0, 0],
    [-21, 0],
    [21, 0],
    [0, -21],
    [0, 21],
  ] as const) {
    expect(
      el.contains(document.elementFromPoint(x + dx, y + dy)),
      `${el.getAttribute("aria-label") ?? el.textContent} at ${dx},${dy}`,
    ).toBe(true);
  }
}

const button = (name: string) => {
  const el = page
    .getByRole("button", { name, exact: true })
    .element() as HTMLElement;
  return el;
};

it("gives the card's section headings and Close 44 px targets", async () => {
  await mount({
    form: "card",
    icon: "sliders-horizontal",
    name: "Maya",
    sections: CLIP_SECTIONS,
    anchor: { x: 100, y: 72, width: 160, height: 40 },
    bounds: { width: 360, height: 700 },
    onClose: () => {},
  });
  expectTouchTarget(button("Timing"));
  expectTouchTarget(button("Close"));
});

it("gives the phone dock's grip a 44 px target above the sheet that does not scroll and leaves the dock hittable", async () => {
  await mount({
    form: "phone",
    icon: "sliders-horizontal",
    name: "Maya",
    sections: CLIP_SECTIONS,
    dock: <DemoDock />,
    detent: "dock",
    onDetentChange: () => {},
    onDismiss: () => {},
    onClose: () => {},
  });
  const grip = page.getByRole("slider", { name: "Sheet height" }).element();
  expectTouchTarget(grip as HTMLElement);
  expect(getComputedStyle(grip).touchAction).toBe("none");
  const sheet = page.getByRole("dialog").element().getBoundingClientRect();
  expect(grip.getBoundingClientRect().top).toBeLessThan(sheet.top);
  expectTouchTarget(button("Hear"));
});
