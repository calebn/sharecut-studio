/** When the one bubble shows: hover after a rest, keyboard focus at once. `tooltip.ts` feeds it DOM events. */
import type { TipText } from "./tip";

export const HOVER_MS = 500;
export const REST_MS = 100;
/** After leaving a drawn hover tip, a neighbour's opens at once for this long. */
export const WARM_MS = 300;

type Open = {
  at: "open";
  anchor: Element;
  by: "hover" | "focus";
  drawn: TipText;
};

type Phase =
  | { at: "idle"; warmUntil: number }
  /** `keep` is a focus tip that stays drawn while another control arms. */
  | {
      at: "arming";
      anchor: Element;
      since: number;
      openAt: number;
      keep: Open | null;
    }
  | Open
  /** Pressed or Escaped. `under` is that the pointer has been on it, so leaving ends the mute. */
  | { at: "muted"; anchor: Element; under: boolean };

/** `pressed` is the control last pressed: focus handed back to it opens nothing until Tab. */
export type State = Phase & { pressed: Element | null };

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
  | { type: "escape" }
  | { type: "key"; tab: boolean; typedIn: Element | null }
  | { type: "changed"; anchor: Element; drawn: TipText | null }
  /** The control left the page or moved out from under the pointer. */
  | { type: "gone"; anchor: Element; now: number };

export const IDLE: State = { at: "idle", warmUntil: 0, pressed: null };

function idle(state: State, warmUntil = 0): State {
  return { at: "idle", warmUntil, pressed: state.pressed };
}

function move(
  state: State,
  { tip, now }: Extract<TooltipEvent, { type: "move" }>,
): State {
  const { pressed } = state;
  const arm = (keep: Open | null): State => {
    const { anchor } = tip!;
    return {
      at: "arming",
      anchor,
      since: now,
      openAt: now + HOVER_MS,
      keep,
      pressed,
    };
  };
  const openNow = (): State => ({
    at: "open",
    by: "hover",
    ...tip!,
    pressed,
  });
  switch (state.at) {
    case "idle":
      if (!tip) return state;
      return now < state.warmUntil ? openNow() : arm(null);
    case "arming": {
      const { keep } = state;
      if (!tip) return keep ? { ...keep, pressed } : idle(state);
      if (tip.anchor === state.anchor) {
        const openAt = Math.max(state.since + HOVER_MS, now + REST_MS);
        return { ...state, openAt };
      }
      if (tip.anchor === keep?.anchor) return { ...keep, pressed };
      return arm(keep);
    }
    case "open":
      if (state.by === "focus") {
        return tip && tip.anchor !== state.anchor ? arm(state) : state;
      }
      if (!tip) return idle(state, now + WARM_MS);
      return tip.anchor === state.anchor ? state : openNow();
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
      const { anchor, keep, pressed } = state;
      if (!event.drawn) return keep ? { ...keep, pressed } : idle(state);
      return { at: "open", by: "hover", anchor, drawn: event.drawn, pressed };
    }
    case "focus": {
      const { anchor, drawn } = event;
      if (anchor === state.pressed) return state;
      if (state.at === "open" && state.anchor === anchor) return state;
      return { at: "open", by: "focus", anchor, drawn, pressed: state.pressed };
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
      if (touch) return { ...IDLE };
      return anchor
        ? { at: "muted", anchor, under: true, pressed: anchor }
        : { ...IDLE };
    }
    case "escape":
      if (state.at === "open") {
        const { anchor, by, pressed } = state;
        return { at: "muted", anchor, under: by === "hover", pressed };
      }
      return state.at === "arming" && state.keep
        ? { ...state, keep: null }
        : state;
    case "key": {
      if (event.tab) return { ...state, pressed: null };
      const typing =
        (state.at === "open" || state.at === "arming") &&
        state.anchor === event.typedIn;
      return typing
        ? {
            at: "muted",
            anchor: state.anchor,
            under: true,
            pressed: state.pressed,
          }
        : state;
    }
    case "changed":
      if (state.at !== "open" || state.anchor !== event.anchor) return state;
      return event.drawn ? { ...state, drawn: event.drawn } : idle(state);
    case "gone":
      if (state.at === "open" && state.anchor === event.anchor) {
        return idle(state, state.by === "hover" ? event.now + WARM_MS : 0);
      }
      if (state.at === "arming" && state.anchor === event.anchor) {
        return state.keep
          ? { ...state.keep, pressed: state.pressed }
          : idle(state);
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
