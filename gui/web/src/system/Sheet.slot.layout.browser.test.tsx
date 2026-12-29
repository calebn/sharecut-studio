import { useState } from "react";
import { createRoot, type Root } from "react-dom/client";
import { afterEach, describe, expect, it } from "vitest";
import { page } from "vitest/browser";
import type { DrawerDetent } from "../ui/BottomSheet";
import { Button } from "../ui/Button";
import { Sheet } from "./Sheet";

/**
 * #4660 in a real layout: the host Room's Comments sheet in the slot a phone
 * leaves it. The slots are the ones the Record room measures (e2e
 * record-end-room.spec.ts), laid out with the room's own custom properties:
 * `--room-sheet-top` (or `--frame-header-end` below the 4 rem floor) for the
 * slot's top, `--room-sheet-bottom` for the dock's top.
 */

let root: Root | undefined;
let container: HTMLElement | undefined;

afterEach(() => {
  root?.unmount();
  container?.remove();
  root = undefined;
  container = undefined;
  const html = document.documentElement;
  html.style.fontSize = "";
  for (const name of [
    "--room-sheet-top",
    "--room-sheet-bottom",
    "--frame-header-end",
    "--keyboard-inset",
  ]) {
    html.style.removeProperty(name);
  }
  html.removeAttribute("data-shell");
  html.removeAttribute("data-room-sheet");
  html.removeAttribute("data-keyboard");
});

const frame = () => new Promise((resolve) => requestAnimationFrame(resolve));
const rect = (el: Element | null) => {
  const r = el?.getBoundingClientRect();
  return { top: r?.top ?? Number.NaN, bottom: r?.bottom ?? Number.NaN };
};

type Slot = {
  width: number;
  height: number;
  percent: number;
  /** Published `--room-sheet-top`; absent below the 4 rem floor, where the usual slot stands. */
  top?: number;
  /** `--frame-header-end`, the usual slot's top. */
  headerEnd?: number;
  /** The slot's foot, as px above the viewport's bottom. */
  bottom: number;
};

function setSlot(slot: Slot) {
  const html = document.documentElement;
  html.style.fontSize = `${slot.percent}%`;
  if (slot.top === undefined) html.style.removeProperty("--room-sheet-top");
  else html.style.setProperty("--room-sheet-top", `${slot.top}px`);
  html.style.setProperty("--frame-header-end", `${slot.headerEnd ?? 44}px`);
  html.style.setProperty("--room-sheet-bottom", `${slot.bottom}px`);
}

async function openSheet(
  slot: Slot,
  detent: DrawerDetent = "half",
  pinned = false,
) {
  await page.viewport(slot.width, slot.height);
  const html = document.documentElement;
  html.setAttribute("data-shell", "phone");
  html.setAttribute("data-room-sheet", "bottom");
  setSlot(slot);
  container = document.createElement("div");
  document.body.appendChild(container);
  root = createRoot(container);
  function Host() {
    const [current, setCurrent] = useState<DrawerDetent>(detent);
    return (
      <Sheet
        form="bottom"
        title="Comments and takes"
        open
        panelClassName={
          pinned
            ? "sys-room-docked sys-room-comments bottom-sheet--panel-scroll"
            : "sys-room-docked sys-room-comments"
        }
        onClose={() => {}}
        detent={current}
        onDetentChange={setCurrent}
      >
        <div className={pinned ? "modifier-inspector" : undefined}>
          {pinned ? (
            <label>
              Comment
              <input type="text" data-testid="field" />
            </label>
          ) : null}
          {Array.from({ length: 12 }, (_, i) => (
            // biome-ignore lint/suspicious/noArrayIndexKey: a fixed list of identical rows
            <p key={i}>Comment {i}</p>
          ))}
        </div>
      </Sheet>
    );
  }
  root.render(<Host />);
  await document.fonts.ready;
  await frame();
  await frame();
}

const panel = () =>
  document.querySelector(".bottom-sheet.sys-room-comments") as HTMLElement;
const slotRoot = () => panel().parentElement as HTMLElement;
const controls = () =>
  panel().querySelectorAll(
    ".bottom-sheet-resize-action, .bottom-sheet-detent, .bottom-sheet-grabber",
  );
const closeButton = () =>
  panel().querySelector('button[aria-label="Close"]') as HTMLElement;

/** What the sheet measures in its slot: the panel's and the header's edges against the slot's foot. */
function edges() {
  const chrome = panel().querySelector(".bottom-sheet-chrome") as HTMLElement;
  return {
    slot: rect(slotRoot()),
    panel: rect(panel()),
    chrome: rect(chrome),
    close: rect(closeButton()),
    fits: chrome.scrollHeight <= chrome.clientHeight + 1,
  };
}

describe("the host Room's Comments sheet in a one-strip slot (#4660)", () => {
  for (const slot of [
    { width: 360, height: 480, percent: 100, top: 235, bottom: 157 },
    { width: 320, height: 568, percent: 100, top: 235, bottom: 233 },
  ] as const) {
    for (const detent of ["peek", "half", "full"] as const) {
      it(`${slot.width}x${slot.height} at ${slot.percent}% text, ${detent}: one height, no controls, header and Close in the slot`, async () => {
        await openSheet(slot, detent);
        const e = edges();
        expect(
          e.slot.bottom - e.slot.top,
          "the slot is the strip the room leaves",
        ).toBeLessThan(110);
        expect(
          Math.abs(e.panel.bottom - e.panel.top - (e.slot.bottom - e.slot.top)),
          "the panel fills the slot at every detent",
        ).toBeLessThanOrEqual(1);
        expect(
          controls().length,
          "no Expand, Collapse, slider or grabber",
        ).toBe(0);
        expect(panel().querySelector("input[type=range]")).toBeNull();
        expect(e.chrome.bottom).toBeLessThanOrEqual(e.slot.bottom + 1);
        expect(e.close.bottom).toBeLessThanOrEqual(e.slot.bottom + 1);
        expect(e.close.top).toBeGreaterThanOrEqual(e.slot.top - 1);
      });
    }
  }

  it("keeps the controls in a slot with room to resize, and drops and restores them as the slot changes size, moving focus to Close", async () => {
    await openSheet({
      width: 360,
      height: 480,
      percent: 100,
      top: 235,
      bottom: 157,
    });
    expect(controls().length).toBe(0);
    // The dock gets shorter: the slot grows to three real heights.
    document.documentElement.style.setProperty("--room-sheet-bottom", "0px");
    await frame();
    await frame();
    expect(panel().querySelectorAll(".bottom-sheet-resize-action").length).toBe(
      2,
    );
    expect(panel().querySelector("input[type=range]")).not.toBeNull();
    const expand = panel().querySelector(
      '[aria-label="Expand to full height"]',
    ) as HTMLElement;
    expand.focus();
    expect(document.activeElement).toBe(expand);
    // And back: the control that had focus is gone, so Close takes it.
    document.documentElement.style.setProperty("--room-sheet-bottom", "157px");
    await frame();
    await frame();
    expect(controls().length).toBe(0);
    expect(document.activeElement).toBe(closeButton());
  });
});

describe("the host Room's Comments sheet header at large text (#4660)", () => {
  it("restores Half when the slot grows and hands focus to Close when the heights merge", async () => {
    const largeSlot = {
      width: 360,
      height: 640,
      percent: 200,
      headerEnd: 143,
      bottom: 106,
    };
    const smallSlot = { ...largeSlot, headerEnd: 281 };
    const expand = page.getByRole("button", { name: "Expand to full height" });
    const collapse = page.getByRole("button", { name: "Collapse to strip" });
    const slider = page.getByLabelText("Sheet height");

    await openSheet(largeSlot);
    await expect.element(expand).toBeVisible();
    await expect
      .element(slider)
      .toHaveAttribute("aria-valuetext", "Half height");
    (expand.element() as HTMLElement).focus();

    setSlot(smallSlot);
    await expect.element(expand).not.toBeInTheDocument();
    await expect
      .element(slider)
      .toHaveAttribute("aria-valuetext", "Full height");
    await expect.element(collapse).toBeVisible();
    await expect
      .element(page.getByRole("button", { name: "Close" }))
      .toHaveFocus();

    setSlot(largeSlot);
    await expect.element(expand).toBeVisible();
    await expect
      .element(slider)
      .toHaveAttribute("aria-valuetext", "Half height");
  });

  // The usual slot (top unpublished: under the 4 rem floor), as measured in the Record room.
  for (const slot of [
    { width: 375, height: 667, percent: 150, headerEnd: 139, bottom: 179 },
    { width: 375, height: 667, percent: 200, headerEnd: 281, bottom: 120 },
    { width: 320, height: 568, percent: 150, headerEnd: 139, bottom: 35 },
    { width: 320, height: 568, percent: 200, headerEnd: 281, bottom: 70 },
    { width: 360, height: 480, percent: 150, headerEnd: 139, bottom: 0 },
    { width: 360, height: 480, percent: 200, headerEnd: 281, bottom: 26 },
  ] as const) {
    it(`${slot.width}x${slot.height} at ${slot.percent}% text, half: the whole header and Close are inside the panel and above the dock`, async () => {
      await openSheet(slot, "half");
      const e = edges();
      expect(
        e.panel.bottom - e.panel.top,
        "the panel is as tall as its header",
      ).toBeGreaterThanOrEqual(e.chrome.bottom - e.chrome.top - 1);
      expect(e.chrome.bottom, "header inside the panel").toBeLessThanOrEqual(
        e.panel.bottom + 1,
      );
      expect(e.chrome.bottom, "header above the dock").toBeLessThanOrEqual(
        e.slot.bottom + 1,
      );
      expect(e.close.bottom, "Close above the dock").toBeLessThanOrEqual(
        e.slot.bottom + 1,
      );
      expect(e.fits, "the header's content fits its box").toBe(true);
    });
  }

  it("scrolls a focused field clear of the pinned header while the controls are gone", async () => {
    await openSheet(
      { width: 360, height: 480, percent: 100, top: 235, bottom: 157 },
      "half",
      true,
    );
    expect(controls().length).toBe(0);
    document.documentElement.setAttribute("data-keyboard", "open");
    document.documentElement.style.setProperty("--keyboard-inset", "392px");
    await frame();
    await frame();
    expect(controls().length, "still one strip with the keyboard up").toBe(0);
    const scroller = panel();
    const chrome = scroller.querySelector(
      ".bottom-sheet-chrome",
    ) as HTMLElement;
    expect(getComputedStyle(chrome).position).toBe("sticky");
    expect(scroller.scrollHeight).toBeGreaterThan(scroller.clientHeight);
    const field = scroller.querySelector(
      '[data-testid="field"]',
    ) as HTMLInputElement;
    scroller.scrollTop =
      field.getBoundingClientRect().top - rect(scroller).top - 8;
    await frame();
    expect(field.getBoundingClientRect().top).toBeLessThan(
      chrome.getBoundingClientRect().bottom,
    );
    field.focus({ preventScroll: true });
    await frame();
    expect(field.getBoundingClientRect().top).toBeGreaterThanOrEqual(
      chrome.getBoundingClientRect().bottom - 1,
    );
  });
});

describe("a phone Sheet's footer on a fine pointer", () => {
  it("is a full-width primary at least 48 px tall, at the foot", async () => {
    await page.viewport(360, 800);
    document.documentElement.setAttribute("data-shell", "phone");
    container = document.body.appendChild(document.createElement("div"));
    root = createRoot(container);
    root.render(
      <Sheet
        form="bottom"
        title="Mix"
        open
        onClose={() => {}}
        footer={<Button variant="primary">Done</Button>}
      >
        <p>Rows</p>
      </Sheet>,
    );
    await expect
      .poll(() => document.querySelector(".sys-sheet-footer button"))
      .not.toBeNull();
    await document.fonts.ready;
    await frame();
    const sheet = document
      .querySelector('[role="dialog"]')!
      .getBoundingClientRect();
    const done = document
      .querySelector(".sys-sheet-footer button")!
      .getBoundingClientRect();
    expect(done.height).toBeGreaterThanOrEqual(47.5);
    expect(done.width).toBeGreaterThan(sheet.width - 48);
    expect(done.top).toBeGreaterThan(sheet.top + sheet.height / 2);
  });
});
