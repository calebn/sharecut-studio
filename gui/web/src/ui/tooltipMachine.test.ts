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

  it("does not reopen for focus handed back to the pressed control, until Tab", () => {
    const pressed = run(press(a), over(null));
    expect(step(pressed, focus(a)).at).toBe("idle");
    const tabbed = step(pressed, { type: "key", tab: true, typedIn: null });
    expect(shown(step(tabbed, focus(a)))).toBe(a);
    expect(shown(step(pressed, focus(b)))).toBe(b);
  });

  it("a touch closes and remembers nothing", () => {
    const touched = step(hovered(), press(a, true));
    expect(touched.at).toBe("idle");
    expect(shown(step(touched, focus(a)))).toBe(a);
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

  it("is not changed by the pointer leaving or resting on its control", () => {
    const open = run(focus(a));
    expect(step(open, over(null))).toBe(open);
    expect(step(open, over(a))).toBe(open);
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
    expect(step(hovered(), { type: "key", tab: false, typedIn: a }).at).toBe(
      "muted",
    );
    const open = hovered();
    expect(step(open, { type: "key", tab: false, typedIn: b })).toEqual(open);
  });
});
