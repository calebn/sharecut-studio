import { act, cleanup, render } from "@testing-library/react";
import { createElement, createRef, useState } from "react";
import { afterEach, beforeEach, expect, it, onTestFinished, vi } from "vitest";
import { SplitPopover } from "../system/SplitPopover";
import { partial, rule } from "../test/cssRules";
import { bubble, hoverOver, pointAway, withTooltips } from "../test/tooltip";
import { closeTip, installTooltips } from "./tooltip";
import { HOVER_MS } from "./tooltipMachine";

beforeEach(() => {
  vi.useFakeTimers();
});
withTooltips();
afterEach(() => {
  vi.useRealTimers();
  document.body.replaceChildren();
});

const wait = (ms: number) => vi.advanceTimersByTimeAsync(ms);

function button(attrs: Record<string, string>): HTMLButtonElement {
  const element = document.createElement("button");
  element.type = "button";
  for (const [name, value] of Object.entries(attrs))
    element.setAttribute(name, value);
  document.body.append(element);
  return element;
}

const press = (target: Element, pointerType = "mouse") =>
  target.dispatchEvent(
    new PointerEvent("pointerdown", { bubbles: true, pointerType }),
  );
const key = (target: Element, name: string) => {
  const event = new KeyboardEvent("keydown", {
    key: name,
    bubbles: true,
    cancelable: true,
  });
  target.dispatchEvent(event);
  return event;
};

it("shows a hovered control's tip after the delay, hidden from assistive tech", async () => {
  const seam = button({ "data-tip": "Cut at 0:12", "data-tip-detail": "2 s" });
  hoverOver(seam);
  await wait(HOVER_MS - 1);
  expect(bubble()).toBeNull();
  await wait(1);
  expect(bubble()).toHaveAttribute("aria-hidden", "true");
  expect([...bubble()!.children].map((line) => line.textContent)).toEqual([
    "Cut at 0:12",
    "2 s",
  ]);
  expect(seam.getAttributeNames()).toEqual([
    "type",
    "data-tip",
    "data-tip-detail",
  ]);
});

it("opens nothing for a touch, a held button, or a title", async () => {
  hoverOver(button({ "data-tip": "a" }), "touch");
  button({ "data-tip": "b" }).dispatchEvent(
    new PointerEvent("pointermove", {
      bubbles: true,
      pointerType: "mouse",
      buttons: 1,
      clientX: 900,
    }),
  );
  hoverOver(button({ title: "c" }));
  await wait(HOVER_MS * 2);
  expect(bubble()).toBeNull();
});

it("arms nothing for a move that does not change place", async () => {
  const target = button({ "data-tip": "a" });
  const at = { bubbles: true, pointerType: "mouse", clientX: 40, clientY: 40 };
  document.body.dispatchEvent(new PointerEvent("pointermove", at));
  target.dispatchEvent(new PointerEvent("pointermove", at));
  await wait(HOVER_MS);
  expect(bubble()).toBeNull();
});

it("closes when the pointer leaves the page", async () => {
  const target = button({ "data-tip": "a" });
  hoverOver(target);
  await wait(HOVER_MS);
  target.dispatchEvent(
    new PointerEvent("pointerout", { bubbles: true, pointerType: "mouse" }),
  );
  expect(bubble()).toBeNull();
});

it("closes a hover tip whose control moved out from under the pointer", async () => {
  const target = button({ "data-tip": "a" });
  const other = button({});
  hoverOver(target);
  await wait(HOVER_MS);
  const hit = vi.spyOn(document, "elementFromPoint").mockReturnValue(other);
  onTestFinished(() => hit.mockRestore());
  await wait(32);
  expect(bubble()).toBeNull();
});

it("shows the focused control's tip at once, hidden from assistive tech", () => {
  button({ "data-tip": "Undo Cut (Ctrl+Z)" }).focus();
  expect(bubble()).toHaveTextContent("Undo Cut (Ctrl+Z)");
  expect(bubble()).toHaveAttribute("aria-hidden", "true");
});

it("hides on blur and when focus moves to a control with no tip", () => {
  const undo = button({ "data-tip": "Undo" });
  const plain = button({});
  undo.focus();
  plain.focus();
  expect(bubble()).toBeNull();
  undo.focus();
  undo.blur();
  expect(bubble()).toBeNull();
});

it("Escape hides the tip without consuming the key or moving focus", () => {
  const undo = button({ "data-tip": "Undo" });
  undo.focus();
  expect(key(undo, "Escape").defaultPrevented).toBe(false);
  expect(bubble()).toBeNull();
  expect(undo).toHaveFocus();
});

it("follows text that changes and closes when it goes", async () => {
  const undo = button({ "data-tip": "Undo Cut" });
  undo.focus();
  undo.setAttribute("data-tip", "Undo Fade");
  await wait(0);
  expect(bubble()).toHaveTextContent("Undo Fade");
  undo.removeAttribute("data-tip");
  await wait(0);
  expect(bubble()).toBeNull();
});

it("shows a tip that arrives on a focused control, until it blurs", async () => {
  const track = button({});
  track.focus();
  track.setAttribute("data-tip", "Offline");
  await wait(0);
  expect(bubble()).toHaveTextContent("Offline");
  track.removeAttribute("data-tip");
  await wait(0);
  expect(bubble()).toBeNull();
  track.setAttribute("data-tip", "Reconnecting");
  await wait(0);
  expect(bubble()).toHaveTextContent("Reconnecting");
  track.blur();
  track.removeAttribute("data-tip");
  await wait(0);
  track.setAttribute("data-tip", "Offline");
  await wait(0);
  expect(bubble()).toBeNull();
});

it("leaves focused text fields alone, shows them on hover and closes on typing", async () => {
  const field = document.createElement("input");
  field.setAttribute("data-tip", "Episode name");
  document.body.append(field);
  field.focus();
  expect(bubble()).toBeNull();
  hoverOver(field);
  await wait(HOVER_MS);
  expect(bubble()).toHaveTextContent("Episode name");
  key(field, "a");
  expect(bubble()).toBeNull();
});

it("a press closes it, and focus handed back waits for Tab", async () => {
  const play = button({ "data-tip": "Play (Space)" });
  play.focus();
  press(play);
  expect(bubble()).toBeNull();
  play.blur();
  play.focus();
  expect(bubble()).toBeNull();
  play.blur();
  key(document.body, "Tab");
  play.focus();
  expect(bubble()).toHaveTextContent("Play");
});

it("closeTip closes a control's tip until the pointer leaves it", async () => {
  const marker = button({ "data-tip": "Intro" });
  hoverOver(marker);
  await wait(HOVER_MS);
  closeTip(marker);
  expect(bubble()).toBeNull();
  hoverOver(marker);
  await wait(HOVER_MS);
  expect(bubble()).toBeNull();
  pointAway();
  hoverOver(marker);
  await wait(HOVER_MS);
  expect(bubble()).not.toBeNull();
});

it("hides when its focused control leaves the page", async () => {
  const remove = button({ "data-tip": "Delete take" });
  remove.focus();
  remove.remove();
  await wait(0);
  expect(bubble()).toBeNull();
});

it("places beside the control's tip box, level with the control", () => {
  const box = document.createElement("div");
  box.setAttribute("data-tip-box", "");
  document.body.append(box);
  const name = button({ "data-tip": "Maya", "data-tip-side": "beside" });
  box.append(name);
  const rect = (x: number, y: number, width: number, height: number) =>
    DOMRect.fromRect({ x, y, width, height });
  vi.spyOn(box, "getBoundingClientRect").mockReturnValue(rect(0, 10, 168, 72));
  const own = vi
    .spyOn(name, "getBoundingClientRect")
    .mockReturnValue(rect(4, 20, 100, 30));
  name.focus();
  expect(bubble()).toHaveAttribute("data-side", "inline-end");
  expect(bubble()!.style.left).toBe("176px");
  expect(bubble()!.style.top).toBe("20px");
  own.mockReturnValue(rect(4, 250, 100, 30));
  vi.advanceTimersByTime(32);
  expect(bubble()!.style.top).toBe("250px");
});

it("keeps a box's hover tip while the pointer crosses a tipped control in it", async () => {
  const box = document.createElement("div");
  box.setAttribute("data-tip-box", "");
  document.body.append(box);
  const name = button({ "data-tip": "Maya", "data-tip-side": "beside" });
  const mute = button({ "data-tip": "Mute" });
  box.append(name, mute);
  vi.spyOn(box, "getBoundingClientRect").mockReturnValue(
    DOMRect.fromRect({ x: 0, y: 0, width: 5000, height: 72 }),
  );
  const outside = button({ "data-tip": "Zoom out" });
  hoverOver(name);
  await wait(HOVER_MS);
  hoverOver(mute);
  await wait(HOVER_MS - 1);
  expect(bubble()).toHaveTextContent("Maya");
  hoverOver(box);
  await wait(HOVER_MS);
  expect(bubble()).toHaveTextContent("Maya");
  hoverOver(mute);
  await wait(HOVER_MS);
  expect(bubble()).toHaveTextContent("Mute");
  hoverOver(name);
  await wait(HOVER_MS);
  hoverOver(mute);
  hoverOver(outside);
  expect(bubble()).toHaveTextContent("Zoom out");
});

it("closes a plain tip over blank space in its tip box", async () => {
  const box = document.createElement("div");
  box.setAttribute("data-tip-box", "");
  document.body.append(box);
  const mute = button({ "data-tip": "Mute" });
  box.append(mute);
  vi.spyOn(box, "getBoundingClientRect").mockReturnValue(
    DOMRect.fromRect({ x: 0, y: 0, width: 5000, height: 72 }),
  );
  hoverOver(mute);
  await wait(HOVER_MS);
  hoverOver(box);
  expect(bubble()).toBeNull();
});

async function restOnWide() {
  const wide = button({ "data-tip": "Select clip" });
  vi.spyOn(wide, "getBoundingClientRect").mockReturnValue(
    DOMRect.fromRect({ x: 0, y: 80, width: 900, height: 40 }),
  );
  const moveTo = (clientX: number, clientY: number) =>
    wide.dispatchEvent(
      new PointerEvent("pointermove", {
        bubbles: true,
        pointerType: "mouse",
        clientX,
        clientY,
      }),
    );
  moveTo(100, 100);
  await wait(HOVER_MS);
  vi.spyOn(bubble()!, "getBoundingClientRect").mockReturnValue(
    DOMRect.fromRect({ x: -60, y: 124, width: 320, height: 36 }),
  );
  return moveTo;
}

it("closes a wide control's tip once the pointer leaves its spot, until it rests again", async () => {
  const moveTo = await restOnWide();
  moveTo(400, 100);
  expect(bubble()).toBeNull();
  await wait(HOVER_MS - 1);
  expect(bubble()).toBeNull();
  await wait(1);
  expect(bubble()).not.toBeNull();
});

it.each([
  ["within 1 rem of its spot", [[110, 100]]],
  [
    "on a slanted way onto the bubble",
    [
      [125, 112],
      [150, 123],
      [170, 140],
    ],
  ],
])("keeps a wide control's tip for a pointer %s", async (_, path) => {
  const moveTo = await restOnWide();
  for (const [x, y] of path) {
    moveTo(x!, y!);
    expect(bubble()).not.toBeNull();
  }
});

it("keeps a hover tip that focus then lands on, until blur", async () => {
  const undo = button({ "data-tip": "Undo" });
  hoverOver(undo);
  await wait(HOVER_MS);
  key(document.body, "Tab");
  undo.focus();
  pointAway();
  expect(bubble()).toHaveTextContent("Undo");
  undo.blur();
  expect(bubble()).toBeNull();
});

it("moves a wide control's hover tip to the control when Tab takes it over", async () => {
  const wide = button({ "data-tip": "Waveform" });
  const rect = vi
    .spyOn(wide, "getBoundingClientRect")
    .mockReturnValue(
      DOMRect.fromRect({ x: 100, y: 40, width: 800, height: 20 }),
    );
  wide.focus();
  const onControl = bubble()!.style.cssText;
  wide.blur();
  hoverOver(wide);
  await wait(HOVER_MS);
  expect(bubble()!.style.cssText).not.toBe(onControl);
  key(document.body, "Tab");
  wide.focus();
  pointAway();
  expect(bubble()!.style.cssText).toBe(onControl);
  const before = bubble()!.style.left;
  rect.mockReturnValue(
    DOMRect.fromRect({ x: 0, y: 40, width: 800, height: 20 }),
  );
  await wait(32);
  expect(bubble()!.style.left).not.toBe(before);
});

const chevron = createRef<HTMLButtonElement>();

function Split() {
  const [open, setOpen] = useState(false);
  return createElement(
    "span",
    null,
    createElement(
      "button",
      {
        type: "button",
        ref: chevron,
        "data-tip": "Split options",
        onClick: () => setOpen(true),
      },
      "v",
    ),
    open
      ? createElement(SplitPopover, {
          anchorRef: chevron,
          label: "Split options",
          onClose: () => setOpen(false),
          children: createElement("button", { type: "button" }, "Last"),
        })
      : null,
  );
}

function openSplit() {
  render(createElement(Split));
  onTestFinished(cleanup);
  press(chevron.current!);
  act(() => chevron.current!.click());
  expect(document.activeElement).toHaveTextContent("Last");
}

it("shows the chevron's tip when Tab leaves its popover", () => {
  openSplit();
  act(() => {
    key(document.activeElement!, "Tab");
  });
  expect(chevron.current).toHaveFocus();
  expect(bubble()).toHaveTextContent("Split options");
});

it("shows nothing on the chevron when Escape closes its popover", () => {
  openSplit();
  act(() => {
    key(document.activeElement!, "Escape");
  });
  expect(chevron.current).toHaveFocus();
  expect(bubble()).toBeNull();
});

it("installs once per document and stops listening once stopped", () => {
  installTooltips(document);
  button({ "data-tip": "Play" }).focus();
  expect(document.querySelectorAll(".ui-tip")).toHaveLength(1);
  installTooltips(document)();
  expect(bubble()).toBeNull();
  button({ "data-tip": "Stop" }).focus();
  expect(bubble()).toBeNull();
});

function arrowThenEscape() {
  act(() => chevron.current!.click());
  act(() => {
    key(document.activeElement!, "ArrowDown");
    key(document.activeElement!, "Escape");
  });
  expect(chevron.current).toHaveFocus();
}

it.each(["mouse", "touch"])(
  "stays quiet on the trigger after a %s press opens its popover and Escape closes it",
  (pointerType) => {
    render(createElement(Split));
    onTestFinished(cleanup);
    press(chevron.current!, pointerType);
    arrowThenEscape();
    expect(bubble()).toBeNull();
  },
);

it("shows the trigger's tip again after Enter opens its popover and Escape closes it", () => {
  render(createElement(Split));
  onTestFinished(cleanup);
  key(chevron.current!, "Tab");
  act(() => chevron.current!.focus());
  key(chevron.current!, "Enter");
  arrowThenEscape();
  expect(bubble()).toHaveTextContent("Split options");
});

it("keeps the line breaks of a two-line tip", () => {
  expect(rule(partial("tooltip.css"), ".ui-tip-text")).toMatch(
    /white-space:\s*pre-line/,
  );
});
