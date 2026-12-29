/**
 * Real mouse and touch input for the real-browser tests, through Chromium's own
 * input pipeline, so hit testing, pointer capture, scrolling and the
 * pointercancel a scroll causes are the real ones. Points are in the test
 * frame's own client pixels.
 */

export type Point = { x: number; y: number };

/** `cdp()` from `vitest/browser`, passed in: importing it here would load browser types into the app project. */
export type Cdp = {
  send: (
    method: "Input.dispatchMouseEvent" | "Input.dispatchTouchEvent",
    params: never,
  ) => Promise<unknown>;
};

export function centreOf(el: Element): Point {
  const r = el.getBoundingClientRect();
  return { x: r.x + r.width / 2, y: r.y + r.height / 2 };
}

/** CDP speaks in the runner page's pixels; the test frame may be offset and scaled in it. */
function toRunner({ x, y }: Point): Point {
  const frame = window.frameElement;
  if (!frame) return { x, y };
  const box = frame.getBoundingClientRect();
  const scale = box.width / window.innerWidth;
  return { x: box.left + x * scale, y: box.top + y * scale };
}

type MouseType = "mousePressed" | "mouseMoved" | "mouseReleased";

export function realMouse(cdp: () => Cdp) {
  const send = async (type: MouseType, at: Point, held: boolean) => {
    await cdp().send("Input.dispatchMouseEvent", {
      type,
      ...toRunner(at),
      button: type === "mouseMoved" && !held ? "none" : "left",
      buttons: held ? 1 : 0,
      clickCount: type === "mouseMoved" ? 0 : 1,
    } as never);
  };
  return {
    down: async (at: Point) => {
      await send("mouseMoved", at, false);
      await send("mousePressed", at, true);
    },
    drag: async (from: Point, to: Point, steps = 8) => {
      for (let step = 1; step <= steps; step += 1) {
        await send("mouseMoved", between(from, to, step / steps), true);
      }
    },
    up: (at: Point) => send("mouseReleased", at, false),
  };
}

/** Needs a touch context: a `*.measureTouch.layout.browser.test.tsx` file. */
export function realFinger(cdp: () => Cdp) {
  const send = async (
    type: "touchStart" | "touchMove" | "touchEnd",
    at?: Point,
  ) => {
    await cdp().send("Input.dispatchTouchEvent", {
      type,
      touchPoints: at ? [{ ...toRunner(at), id: 1 }] : [],
    } as never);
  };
  return {
    down: (at: Point) => send("touchStart", at),
    drag: async (from: Point, to: Point, steps = 8) => {
      for (let step = 1; step <= steps; step += 1) {
        await send("touchMove", between(from, to, step / steps));
      }
    },
    up: () => send("touchEnd"),
    tap: async (at: Point) => {
      await send("touchStart", at);
      await send("touchEnd");
    },
  };
}

function between(from: Point, to: Point, t: number): Point {
  return { x: from.x + (to.x - from.x) * t, y: from.y + (to.y - from.y) * t };
}
