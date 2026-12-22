import { afterEach, beforeEach, expect, it } from "vitest";
import {
  FOCUS_TOOLTIP_CLASS,
  installFocusTooltips,
  placeTip,
} from "./focusTooltip";

let stop: () => void;
beforeEach(() => {
  stop = installFocusTooltips(document);
});
afterEach(() => {
  stop();
  document.body.replaceChildren();
});

const bubble = () =>
  document.querySelector<HTMLElement>(`.${FOCUS_TOOLTIP_CLASS}`);

function button(title: string, label = "Undo"): HTMLButtonElement {
  const element = document.createElement("button");
  element.type = "button";
  element.setAttribute("aria-label", label);
  element.title = title;
  document.body.append(element);
  return element;
}

it("shows the focused control's title, hidden from assistive tech", () => {
  button("Undo Cut (Ctrl+Z)").focus();
  expect(bubble()).toHaveTextContent("Undo Cut (Ctrl+Z)");
  expect(bubble()).toHaveAttribute("aria-hidden", "true");
});

it("hides on blur and when focus moves to a control with no title", () => {
  const undo = button("Undo Cut (Ctrl+Z)");
  const plain = document.createElement("button");
  document.body.append(plain);
  undo.focus();
  plain.focus();
  expect(bubble()).toBeNull();
  undo.focus();
  undo.blur();
  expect(bubble()).toBeNull();
});

it("Escape hides the tooltip and keeps focus where it was", () => {
  const undo = button("Undo Cut (Ctrl+Z)");
  undo.focus();
  undo.dispatchEvent(
    new KeyboardEvent("keydown", { key: "Escape", bubbles: true }),
  );
  expect(bubble()).toBeNull();
  expect(undo).toHaveFocus();
});

it("follows a title that changes while focused", async () => {
  const undo = button("Undo Cut (Ctrl+Z)");
  undo.focus();
  undo.title = "Undo Fade (Ctrl+Z)";
  await Promise.resolve();
  expect(bubble()).toHaveTextContent("Undo Fade (Ctrl+Z)");
  undo.removeAttribute("title");
  await Promise.resolve();
  expect(bubble()).toBeNull();
});

it("leaves text fields alone", () => {
  const field = document.createElement("input");
  field.title = "Episode name";
  document.body.append(field);
  field.focus();
  expect(bubble()).toBeNull();
});

it("hides when the page is pressed", () => {
  button("Play (Space)").focus();
  document.body.dispatchEvent(new Event("pointerdown", { bubbles: true }));
  expect(bubble()).toBeNull();
});

it("hides when its focused control leaves the page", async () => {
  const remove = button("Delete take");
  remove.focus();
  remove.remove();
  await Promise.resolve();
  expect(bubble()).toBeNull();
});

it("stays up and follows its control when the page scrolls", async () => {
  button("Pause (Space)").focus();
  window.dispatchEvent(new Event("scroll"));
  await new Promise((resolve) => requestAnimationFrame(resolve));
  expect(bubble()).toHaveTextContent("Pause (Space)");
});

it("installs once per document", () => {
  expect(installFocusTooltips(document)).toBe(stop);
  button("Play (Space)").focus();
  expect(document.querySelectorAll(`.${FOCUS_TOOLTIP_CLASS}`)).toHaveLength(1);
});

it("stops listening once stopped", () => {
  stop();
  button("Play (Space)").focus();
  expect(bubble()).toBeNull();
});

it("sits below the control, above it near the bottom, and inside the viewport", () => {
  const viewport = { width: 400, height: 300 };
  const size = { width: 100, height: 20 };
  expect(
    placeTip({ left: 150, right: 250, top: 10, bottom: 40 }, size, viewport),
  ).toEqual({
    left: 150,
    top: 46,
  });
  expect(
    placeTip({ left: 150, right: 250, top: 270, bottom: 290 }, size, viewport),
  ).toEqual({
    left: 150,
    top: 244,
  });
  expect(
    placeTip({ left: 0, right: 20, top: 10, bottom: 40 }, size, viewport).left,
  ).toBe(8);
  expect(
    placeTip({ left: 380, right: 400, top: 10, bottom: 40 }, size, viewport)
      .left,
  ).toBe(292);
});
