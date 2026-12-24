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
