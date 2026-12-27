/** True when keyboard events should not trigger ShareCut Studio shortcuts. */
export function isTypingTarget(el: EventTarget | null): boolean {
  if (!(el instanceof HTMLElement)) {
    return false;
  }
  const tag = el.tagName;
  return (
    tag === "INPUT" ||
    tag === "TEXTAREA" ||
    tag === "SELECT" ||
    el.isContentEditable
  );
}

export const SPACE_PLAYS = { "data-space-plays": "" } as const;

/** On a stage with keys of its own: it gets those of the picture's window while the page has no better place. */
export const TAKES_WINDOW_KEYS = { "data-takes-window-keys": "" } as const;

export function spacePlaysOn(target: EventTarget | null): boolean {
  return (
    target instanceof HTMLElement && target.hasAttribute("data-space-plays")
  );
}

export function isSpacePlaysKey(e: KeyboardEvent): boolean {
  return e.key === " " && !hasCommandModifier(e) && spacePlaysOn(e.target);
}

/**
 * Space or Enter on a focused button or summary is the browser's click, not a
 * shortcut, except Space on a SPACE_PLAYS object, which the keymap takes when
 * Space is bound. Shift+Space is a chord (Hear), so it is not an activation: words,
 * clips and the Action bar's own buttons are buttons, and Hear must work there.
 */
export function isButtonActivation(e: KeyboardEvent): boolean {
  return (
    e.target instanceof HTMLElement &&
    e.target.matches("button, summary") &&
    !hasCommandModifier(e) &&
    ((e.key === " " && !e.shiftKey && !spacePlaysOn(e.target)) ||
      e.key === "Enter")
  );
}

/**
 * True when Mod (Meta/Ctrl) or Alt is held, i.e. the key is part of a chord.
 * Shift is not a command modifier: Shift+key is still a bare key here.
 * Accepts DOM and React keyboard events.
 */
export function hasCommandModifier(e: {
  metaKey: boolean;
  ctrlKey: boolean;
  altKey: boolean;
}): boolean {
  return e.metaKey || e.ctrlKey || e.altKey;
}

/**
 * A Scrub field's value is a focusable span, not an input, so it owns its keys
 * the way a text field does: the window keymap must not run Split, Mute or
 * Undo from it. Escape is left to the keymap so it still closes the sheet.
 */
export function isScrubValue(el: EventTarget | null): boolean {
  return el instanceof HTMLElement && el.matches('[role="spinbutton"]');
}

const VERTICAL_ARROWS = new Set(["ArrowUp", "ArrowDown"]);

const SCROLL_KEYS = new Set([
  ...VERTICAL_ARROWS,
  "PageUp",
  "PageDown",
  "Home",
  "End",
  " ",
]);

/** Focused boxes that only scroll: they keep the bare scroll keys. */
const SCROLL_REGIONS =
  '.ui-toast-message[tabindex="0"], .stage-host-record-video-body';

/**
 * A toast message that scrolls is a keyboard stop, and keeps the bare keys that
 * scroll it. Shift+Space stays the Hear chord.
 */
export function isScrollRegionKey(e: KeyboardEvent): boolean {
  return (
    e.target instanceof HTMLElement &&
    e.target.matches(SCROLL_REGIONS) &&
    !hasCommandModifier(e) &&
    !e.shiftKey &&
    SCROLL_KEYS.has(e.key)
  );
}

/**
 * A focused choice control keeps the bare arrow keys its choices would use:
 * all four on a radio, which moves among its group, and Up and Down on a
 * segment of a SegmentedControl, where the window keymap would otherwise run
 * Move track. Left and Right on a segment still nudge the playhead.
 */
export function isChoiceControlArrow(e: KeyboardEvent): boolean {
  if (!(e.target instanceof HTMLElement) || hasCommandModifier(e)) {
    return false;
  }
  if (e.target.matches('[role="radio"]')) {
    return e.key.startsWith("Arrow");
  }
  if (e.target.matches('[role="tab"]')) {
    return e.key === "ArrowLeft" || e.key === "ArrowRight";
  }
  return VERTICAL_ARROWS.has(e.key) && e.target.matches(".ui-segmented button");
}
