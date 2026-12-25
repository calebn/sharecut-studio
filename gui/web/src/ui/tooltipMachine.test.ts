import { describe, expect, it } from "vitest";
import {
  HOVER_MS,
  IDLE,
  REST_MS,
  type State,
  step,
  type TooltipEvent,
  WARM_MS,
} from "./tooltipMachine";

const a = document.createElement("button");
const b = document.createElement("button");
const drawn = { text: "a" };
const over = (anchor: Element | null, now = 0): TooltipEvent => ({
  type: "move",
  tip: anchor ? { anchor, drawn } : null,
  now,
});
const due = (now: number): TooltipEvent => ({ type: "due", drawn, now });
const focus = (anchor: Element): TooltipEvent => ({
  type: "focus",
  anchor,
  drawn,
});
const press = (anchor: Element | null, touch = false): TooltipEvent => ({
  type: "press",
  anchor,
  touch,
});
const close = (anchor: Element): TooltipEvent => ({ type: "close", anchor });
const key = (nav: boolean, typedIn: Element | null = null): TooltipEvent => ({
  type: "key",
  nav,
  typedIn,
});
const arrow = key(true);
const escape: TooltipEvent = { type: "escape" };
const blur = (anchor: Element): TooltipEvent => ({ type: "blur", anchor });
const changed = (anchor: Element, text: string | null): TooltipEvent => ({
  type: "changed",
  anchor,
  drawn: text === null ? null : { text },
});

const run = (...events: TooltipEvent[]): State => events.reduce(step, IDLE);
const shown = (state: State) =>
  state.at === "open"
    ? state.anchor
    : state.at === "arming"
      ? (state.keep?.anchor ?? null)
      : null;
const hovered = () => run(over(a), due(HOVER_MS));

describe("hover", () => {
  it("opens at the delay and not before, for a pointer that stays still", () => {
    expect(run(over(a), due(HOVER_MS - 1)).at).toBe("arming");
    expect(shown(run(over(a), due(HOVER_MS)))).toBe(a);
  });

  it("waits for the pointer to rest", () => {
    const moving = run(over(a), over(a, HOVER_MS - 20));
    expect(step(moving, due(HOVER_MS)).at).toBe("arming");
    expect(shown(step(moving, due(HOVER_MS - 20 + REST_MS)))).toBe(a);
  });

  it("forgets a control the pointer left before the delay", () => {
    expect(run(over(a), over(null, 100), due(HOVER_MS)).at).toBe("idle");
  });

  it("opens a neighbour at once, directly or within the warm time", () => {
    expect(shown(step(hovered(), over(b, 600)))).toBe(b);
    const left = step(hovered(), over(null, 600));
    expect(shown(step(left, over(b, 600 + WARM_MS - 1)))).toBe(b);
    expect(step(left, over(b, 600 + WARM_MS)).at).toBe("arming");
  });
});

describe("press and Escape", () => {
  it("close and mute until the pointer leaves, and do not warm", () => {
    for (const closing of [press(a), { type: "escape" } as const]) {
      const muted = step(hovered(), closing);
      expect(muted.at).toBe("muted");
      expect(step(muted, over(a, 600)).at).toBe("muted");
      const left = step(muted, over(null, 700));
      expect(left.at).toBe("idle");
      expect(step(left, over(a, 710)).at).toBe("arming");
    }
  });

  it("a press drops a pending open", () => {
    expect(run(over(a), press(a), due(HOVER_MS)).at).toBe("muted");
  });

  it("does not reopen for focus handed back to the pressed control, until a navigation key", () => {
    const pressed = run(press(a), over(null));
    expect(step(pressed, focus(a)).at).toBe("idle");
    expect(step(step(pressed, key(false)), focus(a)).at).toBe("idle");
    expect(shown(step(step(pressed, arrow), focus(a)))).toBe(a);
    expect(shown(step(pressed, focus(b)))).toBe(b);
  });

  it("after a touch, opens nothing for focus given by script, and opens for an arrow to it", () => {
    const touched = step(hovered(), press(a, true));
    expect(touched.at).toBe("idle");
    expect(step(touched, focus(a)).at).toBe("idle");
    expect(step(touched, focus(b)).at).toBe("idle");
    expect(shown(step(step(touched, arrow), focus(b)))).toBe(b);
  });

  it("opens for a clicked control the arrows come back to", () => {
    const back = run(press(a), arrow, focus(b), blur(a), arrow, focus(a));
    expect(shown(back)).toBe(a);
  });

  it("stays quiet for a clicked control given focus back after arrows and Escape", () => {
    const back = run(press(a), arrow, focus(b), escape, blur(b), focus(a));
    expect(shown(back)).toBeNull();
  });

  it("a close from the keyboard stays quiet for script focus, until a navigation key", () => {
    const closed = run(arrow, focus(a), close(a), blur(a));
    expect(step(closed, focus(a))).toBe(closed);
    expect(shown(step(step(closed, arrow), focus(a)))).toBe(a);
  });

  it("closing a control focus has left leaves the other control's tip open", () => {
    const moved = run(arrow, focus(a), blur(a), focus(b));
    expect(shown(step(moved, close(a)))).toBe(b);
    const arming = run(focus(a), over(b), close(a));
    expect(arming).toMatchObject({ at: "arming", anchor: b, keep: null });
  });

  it("Escape during the wait cancels it, along with any tip still drawn", () => {
    for (const waiting of [run(over(b)), run(focus(a), over(b))]) {
      const escaped = step(waiting, escape);
      expect(escaped).toMatchObject({ at: "muted", anchor: b });
      expect(shown(step(escaped, due(HOVER_MS)))).toBeNull();
      expect(step(escaped, over(null)).at).toBe("idle");
    }
  });

  it("returns the same state for a key that changes nothing", () => {
    for (const state of [IDLE, hovered(), run(over(a))]) {
      expect(step(state, key(false))).toBe(state);
    }
  });

  it("keeps a focus tip muted after Escape while the pointer rests, then idles", () => {
    const escaped = run(focus(a), { type: "escape" });
    expect(step(escaped, over(null)).at).toBe("muted");
    const rested = step(escaped, over(a));
    expect(rested.at).toBe("muted");
    expect(step(rested, over(null)).at).toBe("idle");
    const left = step(escaped, { type: "blur", anchor: a });
    expect(step(left, over(a)).at).toBe("arming");
    expect(step(rested, { type: "blur", anchor: a })).toBe(rested);
  });
});

describe("focus", () => {
  it("opens at once and closes on its own blur", () => {
    const open = run(focus(a));
    expect(shown(open)).toBe(a);
    expect(step(open, { type: "blur", anchor: b })).toBe(open);
    expect(step(open, { type: "blur", anchor: a }).at).toBe("idle");
  });

  it("stays drawn when the pointer rests on its control and leaves", () => {
    expect(shown(run(focus(a), over(a), over(null)))).toBe(a);
  });

  it("stays drawn while another control arms, and the newest cause wins", () => {
    const arming = run(focus(a), over(b));
    expect(shown(arming)).toBe(a);
    expect(shown(step(arming, due(HOVER_MS)))).toBe(b);
    expect(shown(step(arming, over(null)))).toBe(a);
    expect(shown(step(arming, over(a)))).toBe(a);
    expect(step(arming, { type: "blur", anchor: a })).toMatchObject({
      at: "arming",
      keep: null,
    });
  });
});

describe("focus on a control hover opened", () => {
  it("takes the bubble over, so it outlives the pointer and ends on blur", () => {
    const taken = step(hovered(), focus(a));
    expect(taken).toMatchObject({ at: "open", by: "focus", under: true });
    const left = step(taken, over(null, 600));
    expect(shown(left)).toBe(a);
    expect(step(left, blur(a)).at).toBe("idle");
  });

  it("changes nothing for a focus tip the pointer then rests on", () => {
    const rested = run(focus(a), over(a));
    expect(step(rested, focus(a))).toBe(rested);
  });

  it("stays quiet for script focus on a pressed control", () => {
    const pressed = run(over(a), press(a));
    expect(step(pressed, focus(a))).toBe(pressed);
  });
});

describe("what a focus bubble holds", () => {
  it("holds its area only while the pointer is on its control or came from it", () => {
    const open = run(focus(a));
    expect(open).toMatchObject({ under: false });
    const rested = step(open, over(a));
    expect(rested).toMatchObject({ under: true });
    expect(step(rested, over(null))).toMatchObject({ under: false });
    expect(step(rested, over(b))).toMatchObject({ keep: { under: false } });
    expect(step(run(focus(a), over(b)), over(a))).toMatchObject({
      under: true,
    });
  });

  it("redraws or drops the kept tip when its text changes while another arms", () => {
    const arming = run(focus(a), over(b));
    expect(step(arming, changed(a, "new"))).toMatchObject({
      keep: { drawn: { text: "new" } },
    });
    expect(step(arming, changed(a, null))).toMatchObject({
      at: "arming",
      keep: null,
    });
  });
});

describe("the control itself", () => {
  it("redraws changed text and closes on empty text or removal", () => {
    const open = hovered();
    expect(
      step(open, { type: "changed", anchor: a, drawn: { text: "b" } }),
    ).toMatchObject({ drawn: { text: "b" } });
    expect(step(open, { type: "changed", anchor: a, drawn: null }).at).toBe(
      "idle",
    );
    expect(step(open, { type: "gone", anchor: a, now: 0 }).at).toBe("idle");
    expect(step(open, { type: "gone", anchor: b, now: 0 })).toBe(open);
  });

  it("typing in the tipped field closes it", () => {
    expect(step(hovered(), key(false, a)).at).toBe("muted");
    const open = hovered();
    expect(step(open, key(false, b))).toBe(open);
  });
});

describe("a tip box", () => {
  const box = document.createElement("div");
  box.setAttribute("data-tip-box", "");
  const name = document.createElement("button");
  const mute = document.createElement("button");
  box.append(name, mute);
  const tipped = (
    anchor: Element,
    now: number,
    side?: "beside",
  ): TooltipEvent => ({
    type: "move",
    tip: { anchor, drawn: side ? { ...drawn, side } : drawn },
    now,
  });

  it("closes a beside tip when the pointer passes a sibling and leaves", () => {
    const state = run(
      tipped(name, 0, "beside"),
      due(HOVER_MS),
      tipped(mute, 600),
      over(null, 700),
    );
    expect(state.at).toBe("idle");
    expect(step(state, over(b, 700 + WARM_MS - 1)).at).toBe("open");
  });

  it("swaps a plain tip to its sibling at once", () => {
    const state = run(tipped(name, 0), due(HOVER_MS), tipped(mute, 600));
    expect(shown(state)).toBe(mute);
  });
});
