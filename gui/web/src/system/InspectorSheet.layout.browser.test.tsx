import { createRoot, type Root } from "react-dom/client";
import { afterEach, expect, it } from "vitest";
import { cdp, page } from "vitest/browser";
import "../styles/daw.css";
import { InspectorSheet } from "./InspectorSheet";
import { LONG_SECTIONS } from "./inspectorSheetSections";

let host: HTMLElement | undefined;
let root: Root | undefined;

afterEach(async () => {
  root?.unmount();
  host?.remove();
  root = undefined;
  host = undefined;
  await cdp().send("Emulation.setEmulatedMedia", { features: [] });
});

async function mount(node: React.ReactNode) {
  await page.viewport(1280, 800);
  host = document.body.appendChild(document.createElement("div"));
  host.style.cssText = "position:relative;inline-size:1000px;block-size:700px;";
  root = createRoot(host);
  root.render(node);
  await expect.element(page.getByRole("dialog")).toBeVisible();
  await document.fonts.ready;
}

const one = (selector: string) => {
  const el = document.querySelector<HTMLElement>(selector);
  if (!el) throw new Error(`No ${selector}`);
  return el;
};

it("scrolls long content inside the card while the header stays put", async () => {
  await mount(
    <InspectorSheet
      form="card"
      icon="sliders-horizontal"
      name="Clip with every section"
      sections={LONG_SECTIONS}
      anchor={{ x: 400, y: 72, width: 160, height: 40 }}
      bounds={{ width: 1000, height: 700 }}
      onClose={() => {}}
    />,
  );
  const card = one('[role="dialog"]').getBoundingClientRect();
  expect(card.height).toBeLessThanOrEqual(700 * 0.6 + 0.5);
  const header = one(".sys-inspector-header");
  const before = header.getBoundingClientRect().top;
  const scroll = one(".sys-inspector-scroll");
  expect(scroll.scrollHeight).toBeGreaterThan(scroll.clientHeight);
  scroll.scrollTop = 200;
  expect(scroll.scrollTop).toBe(200);
  expect(header.getBoundingClientRect().top).toBe(before);
});

it("animates the phone sheet's height only when motion is allowed", async () => {
  const motion = (value: string) =>
    cdp().send("Emulation.setEmulatedMedia", {
      features: [{ name: "prefers-reduced-motion", value }],
    });
  await motion("reduce");
  await mount(
    <InspectorSheet
      form="phone"
      icon="sliders-horizontal"
      name="Maya"
      sections={LONG_SECTIONS}
      detent="dock"
      onDetentChange={() => {}}
      onDismiss={() => {}}
      onClose={() => {}}
    />,
  );
  const sheet = one(".sys-inspector--phone");
  expect(getComputedStyle(sheet).transitionDuration).toBe("0s");
  await motion("no-preference");
  expect(getComputedStyle(sheet).transitionDuration).not.toBe("0s");
});
