/** Drives the tooltip runtime in jsdom: install it, point at things, read the drawn bubble. */
import { act, fireEvent } from "@testing-library/react";
import { afterEach, beforeEach, vi } from "vitest";
import { installTooltips, TOOLTIP_CLASS } from "../ui/tooltip";
import { HOVER_MS } from "../ui/tooltipMachine";

let x = 0;

export function withTooltips() {
  let stop: () => void;
  beforeEach(() => {
    stop = installTooltips(document);
  });
  afterEach(() => stop());
}

/** A real move onto `target`: the runtime arms nothing for a pointer that did not change place. */
export function hoverOver(target: Element, pointerType = "mouse") {
  x += 1;
  act(() => {
    fireEvent.pointerMove(target, { pointerType, clientX: x, clientY: 0 });
  });
}

/** Hovers `target` for the full delay, on a fake clock of its own. */
export function restOn(target: Element) {
  vi.useFakeTimers();
  hoverOver(target);
  act(() => {
    vi.advanceTimersByTime(HOVER_MS);
  });
  vi.useRealTimers();
}

export const pointAway = () => hoverOver(document.body);

export const bubble = () =>
  document.querySelector<HTMLElement>(`.${TOOLTIP_CLASS}`);
