import { expect, userEvent, waitFor } from "storybook/test";
import { TOOLTIP_CLASS } from "../ui/tooltip";

const bubble = () => document.querySelector<HTMLElement>(`.${TOOLTIP_CLASS}`);

let nudge = 0;

/** Moves the pointer onto `target` with real coordinates: a bare `userEvent.hover` reports none, which is no move. */
export function pointAt(target: Element) {
  const { left, top, width, height } = target.getBoundingClientRect();
  nudge = 1 - nudge;
  return userEvent.pointer({
    target,
    coords: {
      clientX: left + width / 2 + nudge,
      clientY: top + height / 2,
    },
  });
}

/** The drawn tooltip, once it has had its hover delay. It is `aria-hidden`, so no role query finds it. */
export const shownTip = () =>
  waitFor(
    async () => {
      const tip = bubble();
      await expect(tip).not.toBeNull();
      return tip as HTMLElement;
    },
    { timeout: 2000 },
  );

export const expectNoTip = () => expect(bubble()).toBeNull();

/** `getByTip` for stories: Testing Library's React build turns on act warnings in a real browser. */
export function storyByTip(root: Element, text: string | RegExp): HTMLElement {
  const found = [...root.querySelectorAll<HTMLElement>("[data-tip]")].filter(
    ({ dataset }) =>
      typeof text === "string"
        ? dataset.tip === text
        : text.test(dataset.tip ?? ""),
  );
  const [only] = found;
  if (found.length !== 1 || !only) {
    throw new Error(
      `Expected one element with the tip ${String(text)}, found ${found.length}`,
    );
  }
  return only;
}
