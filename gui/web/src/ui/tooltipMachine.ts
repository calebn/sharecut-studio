/** When the one bubble shows: hover after a rest, keyboard focus at once. `tooltip.ts` feeds it DOM events. */
import type { TipText } from "./tip";

export const HOVER_MS = 500;
export const REST_MS = 100;
/** After leaving a drawn hover tip, a neighbour's opens at once for this long. */
export const WARM_MS = 300;

type Shown = {
  at: "open";
  anchor: Element;
  by: "hover" | "focus";
  drawn: TipText;
  /** The pointer is on this control or came from it, so the bubble holds its area. */
  under: boolean;
};

type Phase =
  | { at: "idle"; warmUntil: number }
  /** `keep` is a focus tip, or a box's own hover tip, that stays drawn while another control arms. */
  | {
      at: "arming";
      anchor: Element;
      since: number;
      openAt: number;
      keep: Shown | null;
    }
  | Shown
  /** Pressed or Escaped. `under` is that the pointer has been on it, so leaving ends the mute. */
  | { at: "muted"; anchor: Element; under: boolean };

/**
 * `quiet` is what a press left silent: focus handed back to it by script opens nothing. A touch can focus any
 * control, so it leaves `"all"`. `navKey` is that the last input was a key that moves focus, which opens anyway.
 */
type Memory = { quiet: Element | "all" | null; navKey: boolean };

export type State = Phase & Memory;

export type TooltipEvent =
  /** The pointer really moved, onto this tip or onto none. */
  | {
      type: "move";
      tip: { anchor: Element; drawn: TipText } | null;
      now: number;
    }
  | { type: "due"; drawn: TipText | null; now: number }
  | { type: "focus"; anchor: Element; drawn: TipText }
  | { type: "blur"; anchor: Element }
  | { type: "press"; anchor: Element | null; touch: boolean }
  /** A component closes a control's tip from the keyboard. */
  | { type: "close"; anchor: Element }
  | { type: "escape" }
  | { type: "key"; nav: boolean; typedIn: Element | null }
  | { type: "changed"; anchor: Element; drawn: TipText | null }
  /** The pointer left the spot a wide control's tip was drawn at. */
  | { type: "strayed"; anchor: Element; now: number }
  /** The control left the page or moved out from under the pointer. */
  | { type: "gone"; anchor: Element; now: number };

export const IDLE: State = {
  at: "idle",
  warmUntil: 0,
  quiet: null,
  navKey: false,
};

const memory = ({ quiet, navKey }: Memory): Memory => ({ quiet, navKey });

function idle(state: State, warmUntil = 0): State {
  return { at: "idle", warmUntil, ...memory(state) };
}

function underPointer<T extends Shown>(shown: T, under: boolean): T {
  return shown.under === under ? shown : { ...shown, under };
}

/** A hover tip beside its tip box does not give way at once to a control in the box: the pointer may be crossing to it. */
function boxed(shown: Shown, other: Element): boolean {
  if (shown.by !== "hover" || shown.drawn.side !== "beside") return false;
  return shown.anchor.closest("[data-tip-box]")?.contains(other) === true;
}

function move(
  state: State,
  { tip, now }: Extract<TooltipEvent, { type: "move" }>,
): State {
  const arm = (keep: Shown | null): State => {
    const { anchor } = tip!;
    return {
      at: "arming",
      anchor,
      since: now,
      openAt: now + HOVER_MS,
      keep,
      ...memory(state),
    };
  };
  const openNow = (): State => ({
    at: "open",
    by: "hover",
    under: true,
    ...tip!,
    ...memory(state),
  });
  const restore = (keep: Shown, under: boolean): State => ({
    ...keep,
    under,
    ...memory(state),
  });
  switch (state.at) {
    case "idle":
      if (!tip) return state;
      return now < state.warmUntil ? openNow() : arm(null);
    case "arming": {
      const { keep } = state;
      if (!tip) {
        if (keep?.by === "focus") return restore(keep, false);
        return idle(state, keep ? now + WARM_MS : 0);
      }
      if (tip.anchor === state.anchor) {
        const openAt = Math.max(state.since + HOVER_MS, now + REST_MS);
        return { ...state, openAt };
      }
      if (tip.anchor === keep?.anchor) return restore(keep, true);
      return keep?.by === "hover" && !boxed(keep, tip.anchor)
        ? openNow()
        : arm(keep);
    }
    case "open":
      if (state.by === "focus") {
        if (tip && tip.anchor !== state.anchor) {
          return arm(underPointer(state, false));
        }
        return underPointer(state, tip !== null);
      }
      if (!tip) return idle(state, now + WARM_MS);
      if (tip.anchor === state.anchor) return state;
      return boxed(state, tip.anchor) ? arm(state) : openNow();
    case "muted":
      if (tip?.anchor === state.anchor) return { ...state, under: true };
      if (tip) return arm(null);
      return state.under ? idle(state) : state;
  }
}

export function step(state: State, event: TooltipEvent): State {
  switch (event.type) {
    case "move":
      return move(state, event);
    case "due": {
      if (state.at !== "arming" || event.now < state.openAt) return state;
      const { anchor, keep } = state;
      const { drawn } = event;
      if (!drawn) return keep ? { ...keep, ...memory(state) } : idle(state);
      return {
        at: "open",
        by: "hover",
        under: true,
        anchor,
        drawn,
        ...memory(state),
      };
    }
    case "focus": {
      const { anchor, drawn } = event;
      const silenced = state.quiet === "all" || state.quiet === anchor;
      if (silenced && !state.navKey) return state;
      const takeover = state.at === "open" && state.anchor === anchor;
      if (takeover && state.by === "focus") return state;
      return {
        at: "open",
        by: "focus",
        // Focus that lands on a hovered control keeps the hover's hold on the bubble.
        under: takeover,
        anchor,
        drawn,
        quiet: silenced ? null : state.quiet,
        navKey: state.navKey,
      };
    }
    case "blur":
      // An Escaped focus tip the pointer never reached has nothing left to mute.
      if (state.at === "muted") {
        return state.anchor === event.anchor && !state.under
          ? idle(state)
          : state;
      }
      if (state.at === "open") {
        return state.by === "focus" && state.anchor === event.anchor
          ? idle(state)
          : state;
      }
      if (state.at === "arming" && state.keep?.anchor === event.anchor) {
        return { ...state, keep: null };
      }
      return state;
    case "press": {
      const { anchor, touch } = event;
      const next = {
        quiet: touch ? ("all" as const) : anchor,
        navKey: false,
      };
      return anchor && !touch
        ? { at: "muted", anchor, under: true, ...next }
        : { at: "idle", warmUntil: 0, ...next };
    }
    case "close": {
      const { anchor } = event;
      const next: Memory = {
        quiet: state.quiet === "all" ? "all" : anchor,
        navKey: false,
      };
      if (
        (state.at === "open" || state.at === "arming") &&
        state.anchor === anchor
      ) {
        return { at: "muted", anchor, under: true, ...next };
      }
      if (state.at === "arming" && state.keep?.anchor === anchor) {
        return { ...state, keep: null, ...next };
      }
      return { ...state, ...next };
    }
    case "escape": {
      const next: Memory = { quiet: state.quiet, navKey: false };
      if (state.at === "open" || state.at === "arming") {
        const under = state.at === "arming" || state.under;
        return { at: "muted", anchor: state.anchor, under, ...next };
      }
      return state.navKey ? { ...state, ...next } : state;
    }
    case "key": {
      const { nav: navKey, typedIn } = event;
      const typing =
        (state.at === "open" || state.at === "arming") &&
        state.anchor === typedIn;
      if (typing) {
        return {
          at: "muted",
          anchor: state.anchor,
          under: true,
          quiet: state.quiet,
          navKey,
        };
      }
      return navKey === state.navKey ? state : { ...state, navKey };
    }
    case "changed": {
      const { anchor, drawn } = event;
      if (state.at === "open" && state.anchor === anchor) {
        return drawn ? { ...state, drawn } : idle(state);
      }
      if (state.at === "arming" && state.keep?.anchor === anchor) {
        return { ...state, keep: drawn ? { ...state.keep, drawn } : null };
      }
      return state;
    }
    case "strayed":
      // Arms again rather than closing warm, which would reopen it on the next move.
      if (
        state.at !== "open" ||
        state.by !== "hover" ||
        state.anchor !== event.anchor
      ) {
        return state;
      }
      return {
        at: "arming",
        anchor: state.anchor,
        since: event.now,
        openAt: event.now + HOVER_MS,
        keep: null,
        ...memory(state),
      };
    case "gone":
      if (state.at === "open" && state.anchor === event.anchor) {
        return idle(state, state.by === "hover" ? event.now + WARM_MS : 0);
      }
      if (state.at === "arming" && state.anchor === event.anchor) {
        return state.keep ? { ...state.keep, ...memory(state) } : idle(state);
      }
      if (state.at === "arming" && state.keep?.anchor === event.anchor) {
        return { ...state, keep: null };
      }
      if (state.at === "muted" && state.anchor === event.anchor) {
        return idle(state);
      }
      return state;
  }
}
