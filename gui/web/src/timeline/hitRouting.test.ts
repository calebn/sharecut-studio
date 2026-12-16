import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  CHIP_SETTLE_MS,
  LONG_PRESS_MS,
  TOUCH_SLOP_PX,
} from "../hooks/gestureConstants";
import { TARGET_ID_ATTR } from "../stages/edit/chooserKinds";
import { at, first } from "../test/at";
import { button, press } from "../test/hitDom";
import type { HitPoint } from "./hitCandidates";
import { isReplayed } from "./hitReplay";
import {
  type ArmedTarget,
  attachHitRouting,
  type ChooserView,
  type HitRouter,
  type RoutedTarget,
} from "./hitRouting";
import { HIT_SURFACE_PROPS, hitTargetProps } from "./hitTargets";

let root: HTMLDivElement;
let router: HitRouter;
let log: string[];
let ambiguous: (element: Element, origin: HitPoint) => void;
let views: (ChooserView | null)[];
let preHolds: (HitPoint | null)[];
let arms: (ArmedTarget | null)[];
let targets: (RoutedTarget | null)[];
/** What the selection was rolled back to, once per pinch. */
let restored: string[];
let selection: string;
/** Log only what the router dispatched: the activations it decided. */
let onlyReplays: boolean;

function record(name: string, el: Element): void {
  for (const type of [
    "pointerdown",
    "pointermove",
    "pointerup",
    "pointercancel",
    "click",
  ]) {
    el.addEventListener(type, (e) => {
      if (onlyReplays && !isReplayed(e)) return;
      const p = e as PointerEvent;
      log.push(`${name}:${type}@${p.clientX},${p.clientY}`);
    });
  }
}

beforeEach(() => {
  vi.useFakeTimers();
  log = [];
  views = [];
  preHolds = [];
  arms = [];
  ambiguous = vi.fn();
  targets = [];
  onlyReplays = false;
  restored = [];
  selection = "none";
  root = document.createElement("div");
  document.body.append(root);
  router = attachHitRouting(root, {
    onAmbiguousTap: ambiguous,
    onChooser: (view) => views.push(view),
    onPreHold: (point) => preHolds.push(point),
    onArm: (target) => arms.push(target),
    onTarget: (target) => targets.push(target),
    snapshot: () => {
      const before = selection;
      return () => {
        selection = before;
        restored.push(before);
      };
    },
  });
});

afterEach(() => {
  router.dispose();
  root.remove();
  vi.useRealTimers();
});

describe("attachHitRouting", () => {
  it("replays a crowded pen press, its release and its click on the nearest target", () => {
    const trim = button(hitTargetProps("trim-in", "clip-b", 2), {
      left: 200,
      top: 106,
      right: 208,
      bottom: 174,
    });
    const fade = button(hitTargetProps("fade-in", "clip-b", 2.3), {
      left: 200,
      top: 106,
      right: 212,
      bottom: 118,
    });
    root.append(trim, fade);
    record("trim", trim);
    record("fade", fade);

    // On the fade corner's box, but nearer the trim strip's centre line.
    press(fade, "pointerdown", 204, 117, 7, "pen");
    press(fade, "pointerup", 204, 117, 7, "pen");
    fade.click();
    vi.runAllTimers();

    expect(log).toEqual([
      "trim:pointerdown@204,117",
      "fade:pointerup@204,117",
      "trim:click@204,117",
    ]);
  });

  it("routes a crowded mouse press on the primary button only (#1793)", () => {
    const trim = button(hitTargetProps("trim-in", "clip-b", 2), {
      left: 200,
      top: 106,
      right: 208,
      bottom: 174,
    });
    const fade = button(hitTargetProps("fade-in", "clip-b", 2.3), {
      left: 200,
      top: 106,
      right: 212,
      bottom: 118,
    });
    root.append(trim, fade);
    record("trim", trim);
    const mouse = (mouseButton: number) => {
      const event = new PointerEvent("pointerdown", {
        bubbles: true,
        cancelable: true,
        pointerId: 1,
        pointerType: "mouse",
        button: mouseButton,
        clientX: 204,
        clientY: 117,
      });
      fade.dispatchEvent(event);
    };

    mouse(2);
    const right = [...log];
    mouse(0);

    expect({ right, left: log }).toEqual({
      right: [],
      left: ["trim:pointerdown@204,117"],
    });
    press(fade, "pointerup", 204, 117, 1, "mouse");
    expect(ambiguous).not.toHaveBeenCalled();
  });

  it("leaves a pen press with one target in reach alone", () => {
    const fade = button(hitTargetProps("fade-in", "clip-b", 2.3), {
      left: 200,
      top: 106,
      right: 212,
      bottom: 118,
    });
    const far = button(hitTargetProps("trim-out", "clip-c", 9), {
      left: 400,
      top: 106,
      right: 408,
      bottom: 174,
    });
    root.append(fade, far);
    record("fade", fade);
    record("far", far);

    press(fade, "pointerdown", 204, 110, 7, "pen");
    press(fade, "pointerup", 204, 110, 7, "pen");
    fade.click();
    vi.runAllTimers();

    expect(log).toEqual([
      "fade:pointerdown@204,110",
      "fade:pointerup@204,110",
      "fade:click@0,0",
    ]);
  });

  it("leaves a press on a plain surface alone", () => {
    const body = button(
      { ...HIT_SURFACE_PROPS },
      { left: 200, top: 106, right: 400, bottom: 174 },
    );
    const trim = button(hitTargetProps("trim-in", "clip-b", 2), {
      left: 200,
      top: 106,
      right: 208,
      bottom: 174,
    });
    const fade = button(hitTargetProps("fade-in", "clip-b", 2.3), {
      left: 200,
      top: 106,
      right: 212,
      bottom: 118,
    });
    root.append(body, trim, fade);
    record("body", body);
    record("trim", trim);

    press(body, "pointerdown", 214, 130);

    expect(log).toEqual(["body:pointerdown@214,130"]);
  });

  it("cancels a drag in an armed Select range when a second finger lands, and lets the pinch own both until they lift", () => {
    root.setAttribute("data-range-armed", "");
    const fade = button(hitTargetProps("fade-in", "clip-b", 2.3), {
      left: 200,
      top: 106,
      right: 212,
      bottom: 118,
    });
    const surface = document.createElement("div");
    root.append(fade, surface);
    record("fade", fade);
    record("surface", surface);
    // The fade's own pointerdown selects its clip, as the handle does.
    fade.addEventListener("pointerdown", () => {
      selection = "clip-b";
    });

    press(fade, "pointerdown", 204, 117);
    press(fade, "pointermove", 230, 117);
    press(surface, "pointerdown", 320, 140, 8);
    press(fade, "pointermove", 180, 117);
    press(surface, "pointermove", 360, 140, 8);
    press(fade, "pointerup", 180, 117);
    // The first finger to lift is not a tap, though the other is still down.
    fade.click();
    press(surface, "pointerup", 360, 140, 8);
    fade.click();

    expect(log).toEqual([
      "fade:pointerdown@204,117",
      "fade:pointermove@230,117",
      "fade:pointercancel@204,117",
    ]);
    expect({ selection, restored }).toEqual({
      selection: "none",
      restored: ["none"],
    });

    // Once both lift, the next press is the target's again.
    log = [];
    press(fade, "pointerdown", 204, 117, 9);
    expect(log).toEqual(["fade:pointerdown@204,117"]);
  });

  it("cancels the target a crowded press in an armed Select range was replayed on, not only the one pressed", () => {
    root.setAttribute("data-range-armed", "");
    const trim = button(hitTargetProps("trim-in", "clip-b", 2), {
      left: 200,
      top: 106,
      right: 208,
      bottom: 174,
    });
    const fade = button(hitTargetProps("fade-in", "clip-b", 2.3), {
      left: 200,
      top: 106,
      right: 212,
      bottom: 118,
    });
    root.append(trim, fade);
    record("trim", trim);
    onlyReplays = true;

    press(fade, "pointerdown", 204, 117);
    press(trim, "pointerdown", 300, 140, 8);

    expect(log).toEqual([
      "trim:pointerdown@204,117",
      "trim:pointercancel@204,117",
    ]);
  });

  it("does not route a press outside the timeline", () => {
    const outside = button(hitTargetProps("trim-in", "clip-x", 2), {
      left: 200,
      top: 106,
      right: 208,
      bottom: 174,
    });
    const inside = button(hitTargetProps("fade-in", "clip-b", 2), {
      left: 200,
      top: 106,
      right: 212,
      bottom: 118,
    });
    document.body.append(outside);
    root.append(inside);
    record("outside", outside);
    record("inside", inside);

    press(outside, "pointerdown", 204, 117);

    expect(log).toEqual(["outside:pointerdown@204,117"]);
    outside.remove();
  });
});

/** The edge cluster from the first test: trim strip nearer, fade corner next. */
function edgeCluster() {
  const trim = button(hitTargetProps("trim-in", "clip-b", 2), {
    left: 200,
    top: 106,
    right: 208,
    bottom: 174,
  });
  const fade = button(hitTargetProps("fade-in", "clip-b", 2.3), {
    left: 200,
    top: 106,
    right: 212,
    bottom: 118,
  });
  root.append(trim, fade);
  record("trim", trim);
  record("fade", fade);
  return { trim, fade };
}

describe("touch input grammar", () => {
  beforeEach(() => {
    onlyReplays = true;
    // jsdom does no layout: no chip is under any point unless a test says so.
    document.elementFromPoint = () => null;
    // What the press layer (useTouchPress) does with a deferred touch.
    root.addEventListener(
      "pointerdown",
      (e) => {
        if (router.defers(e)) e.stopPropagation();
      },
      true,
    );
  });

  it("hands an unselected touch to the press layer, pressing nothing while it moves", () => {
    const { fade } = edgeCluster();
    const down = press(fade, "pointerdown", 204, 117);
    press(fade, "pointermove", 260, 117);
    vi.runAllTimers();

    expect(router.defers(down)).toBe(true);
    expect(views).toEqual([]);
    expect(log).toEqual([]);
  });

  it("taps the winner on a release within the slop, while the pointer is live", () => {
    const { fade, trim } = edgeCluster();
    press(fade, "pointerdown", 204, 117);
    expect(ambiguous).not.toHaveBeenCalled();
    press(fade, "pointerup", 206, 118);
    expect(ambiguous).toHaveBeenCalledExactlyOnceWith(trim, { x: 204, y: 117 });
    vi.runAllTimers();

    expect(log).toEqual([
      "trim:pointerdown@204,117",
      "trim:pointerup@204,117",
      "trim:click@204,117",
    ]);
  });

  it("does not teach the chooser on an ordinary tap with only one target", () => {
    const { trim, fade } = edgeCluster();
    fade.remove();
    press(trim, "pointerdown", 204, 117);
    press(trim, "pointerup", 204, 117);
    vi.runAllTimers();
    expect(ambiguous).not.toHaveBeenCalled();
    expect(log).toEqual([
      "trim:pointerdown@204,117",
      "trim:pointerup@204,117",
      "trim:click@204,117",
    ]);
  });

  it("drops a tap or hold whose finger slid past the slop", () => {
    const { fade } = edgeCluster();
    press(fade, "pointerdown", 204, 117);
    press(fade, "pointerup", 204 + TOUCH_SLOP_PX + 1, 117);
    press(fade, "pointerdown", 204, 117, 8);
    press(fade, "pointermove", 204, 117 + TOUCH_SLOP_PX + 1, 8);
    router.longPress();
    vi.runAllTimers();

    expect(views).toEqual([]);
    expect(log).toEqual([]);
    expect(ambiguous).not.toHaveBeenCalled();
  });

  it("drops a hold once a second finger joins, cancelling the press layer's press", () => {
    const { fade } = edgeCluster();
    press(fade, "pointerdown", 204, 117);
    press(fade, "pointerdown", 260, 117, 9);
    router.longPress();
    vi.runAllTimers();

    expect(views).toEqual([]);
    expect(log).toEqual(["fade:pointercancel@204,117"]);
  });

  it("closes an open chooser, and cancels a grabbed target, when a second finger lands", () => {
    const { fade } = edgeCluster();
    press(fade, "pointerdown", 204, 117);
    router.longPress();
    expect(views.at(-1)).not.toBeNull();
    press(fade, "pointerdown", 300, 140, 8);
    expect(views.at(-1)).toBeNull();
    expect(views.some((v) => v?.fingerDown === false)).toBe(false);
    press(fade, "pointerup", 204, 117);
    press(fade, "pointerup", 300, 140, 8);
    expect(views.some((v) => v?.fingerDown === false)).toBe(false);

    const lone = button(hitTargetProps("chapter", "ch-1", 9), {
      left: 600,
      top: 10,
      right: 610,
      bottom: 30,
    });
    root.append(lone);
    record("lone", lone);
    press(lone, "pointerdown", 605, 20, 10);
    router.longPress();
    press(lone, "pointermove", 640, 20, 10);
    press(lone, "pointerdown", 300, 140, 11);
    press(lone, "pointermove", 700, 20, 10);
    press(lone, "pointerup", 700, 20, 10);
    vi.runAllTimers();

    expect(log).toEqual([
      "fade:pointercancel@204,117",
      "lone:pointerdown@605,20",
      "lone:pointermove@640,20",
      "lone:pointercancel@605,20",
    ]);
  });

  it("opens the chooser on a long press over 2+ targets, ranked, without pressing any", () => {
    const { fade } = edgeCluster();
    press(fade, "pointerdown", 204, 117);
    router.longPress();

    expect(log).toEqual([]);
    expect(ambiguous).not.toHaveBeenCalled();
    expect(
      views.map((v) => ({
        kinds: v?.hits.map((h) => h.candidate.kind),
        fingerDown: v?.fingerDown,
      })),
    ).toEqual([{ kinds: ["trim-in", "fade-in"], fingerDown: true }]);
  });

  it("explicitly chooses a comment beside a directly hit selected activation band", () => {
    const pin = button(hitTargetProps("comment", "c1", 2), {
      left: 181,
      top: 76,
      right: 225,
      bottom: 100,
    });
    const farther = button(hitTargetProps("comment", "c2", 2.3), {
      left: 211,
      top: 76,
      right: 255,
      bottom: 100,
    });
    const band = button(hitTargetProps("bleed-attenuation", "region-key", 2), {
      left: 180,
      top: 76,
      right: 400,
      bottom: 100,
    });
    farther.setAttribute("data-hit-selected", "true");
    band.setAttribute("data-hit-selected", "true");
    root.append(pin, farther, band);
    onlyReplays = true;
    record("pin", pin);
    record("farther", farther);
    record("band", band);

    press(band, "pointerdown", 190, 88);
    router.longPress();
    expect(views.at(-1)?.hits.map(({ candidate }) => candidate.id)).toEqual([
      "c1",
      "c2",
      "region-key",
    ]);
    press(band, "pointerup", 190, 88);
    router.choose(1, "touch");
    vi.runAllTimers();

    expect(targets.at(-1)).toEqual({ kind: "comment", id: "c2" });
    expect(log.map((entry) => entry.split(":")[0])).toEqual([
      "farther",
      "farther",
      "farther",
    ]);
  });

  it("grabs a lone target on a long press; released in place, it is a tap", () => {
    const fade = button(hitTargetProps("fade-in", "clip-b", 2.3), {
      left: 200,
      top: 106,
      right: 212,
      bottom: 118,
    });
    root.append(fade);
    record("fade", fade);
    press(fade, "pointerdown", 206, 112);
    router.longPress();
    press(fade, "pointermove", 208, 112);
    press(fade, "pointerup", 208, 112);
    vi.runAllTimers();
    press(fade, "pointerdown", 206, 112, 8);
    router.longPress();
    press(fade, "pointermove", 240, 112, 8);
    press(fade, "pointerup", 240, 112, 8);
    vi.runAllTimers();

    expect(log).toEqual([
      "fade:pointerdown@206,112",
      "fade:pointermove@208,112",
      "fade:pointerup@208,112",
      "fade:click@208,112",
      "fade:pointerdown@206,112",
      "fade:pointermove@240,112",
      "fade:pointerup@240,112",
    ]);
  });

  it("defers a touch on a selected target too: one finger moving never edits it", () => {
    const { fade } = edgeCluster();
    fade.setAttribute("data-hit-selected", "true");
    const down = press(fade, "pointerdown", 204, 117);
    expect(router.defers(down)).toBe(true);
    press(fade, "pointermove", 260, 117);
    press(fade, "pointerup", 260, 117);
    vi.runAllTimers();

    expect(log).toEqual([]);
    expect(targets).toEqual([]);
  });

  it("drags a selected trim strip at once from where it was pressed, with no precision hand-off", () => {
    const { trim } = edgeCluster();
    trim.setAttribute("data-hit-selected", "true");
    const down = press(trim, "pointerdown", 204, 140);
    expect(router.defers(down)).toBe(true);
    press(trim, "pointermove", 208, 140);
    expect(log).toEqual([]);
    press(trim, "pointermove", 230, 140);
    press(trim, "pointermove", 260, 140);
    press(trim, "pointerup", 260, 140);
    vi.runAllTimers();

    expect(log.slice(0, 3)).toEqual([
      "trim:pointerdown@204,140",
      "trim:pointermove@230,140",
      "trim:pointermove@260,140",
    ]);
    expect(router.defers(down)).toBe(false);
    expect(arms[0]).toMatchObject({ kind: "trim-in", quiet: true });
  });

  it("scrolls instead of trimming when the first move past the slop is mostly vertical, and never trims later", () => {
    const { trim } = edgeCluster();
    trim.setAttribute("data-hit-selected", "true");
    press(trim, "pointerdown", 204, 140);
    press(trim, "pointermove", 208, 160);
    press(trim, "pointermove", 260, 170);
    press(trim, "pointerup", 260, 170);
    vi.runAllTimers();

    expect(arms).toEqual([]);
    expect(log).toEqual([]);
  });

  it("trims when a move is mostly sideways even with some vertical drift", () => {
    const { trim } = edgeCluster();
    trim.setAttribute("data-hit-selected", "true");
    press(trim, "pointerdown", 204, 140);
    press(trim, "pointermove", 222, 146);
    press(trim, "pointerup", 240, 146);
    vi.runAllTimers();

    expect(arms[0]).toMatchObject({ kind: "trim-in", quiet: true });
  });

  it.each([
    ["roll", "seam"],
    ["fade-in", "fade"],
    ["envelope-point", "point"],
    ["pending-start", "pending"],
    ["chapter", "chapter"],
  ])("scrolls from an unselected %s beside a selected trim strip", (kind) => {
    const trim = button(hitTargetProps("trim-out", "clip-a", 2), {
      left: 200,
      top: 106,
      right: 208,
      bottom: 174,
    });
    trim.setAttribute("data-hit-selected", "true");
    const neighbour = button(hitTargetProps(kind as "roll", "n-1", 2.1), {
      left: 209,
      top: 120,
      right: 221,
      bottom: 150,
    });
    root.append(trim, neighbour);
    record("trim", trim);
    record("neighbour", neighbour);
    const down = press(neighbour, "pointerdown", 214, 135);
    expect(router.defers(down)).toBe(true);
    press(neighbour, "pointermove", 240, 135);
    press(neighbour, "pointermove", 270, 135);
    press(neighbour, "pointerup", 270, 135);
    vi.runAllTimers();

    expect(log).toEqual([]);
  });

  it("scrolls from an unselected trim strip, a selected fade corner and a clip body", () => {
    const { trim, fade } = edgeCluster();
    const body = button(hitTargetProps("clip", "clip-b", 2), {
      left: 100,
      top: 106,
      right: 400,
      bottom: 174,
    });
    root.append(body);
    record("body", body);
    press(trim, "pointerdown", 204, 140);
    press(trim, "pointermove", 260, 140);
    press(trim, "pointerup", 260, 140);
    fade.setAttribute("data-hit-selected", "true");
    press(fade, "pointerdown", 204, 112);
    press(fade, "pointermove", 260, 112);
    press(fade, "pointerup", 260, 112);
    trim.setAttribute("data-hit-selected", "true");
    press(body, "pointerdown", 230, 150);
    press(body, "pointermove", 290, 150);
    press(body, "pointerup", 290, 150);
    vi.runAllTimers();

    expect(log).toEqual([]);
  });

  it("taps the clip body for a tap on a selected strip's catch zone, and the strip for a tap on the strip", () => {
    const block = document.createElement("div");
    block.className = "clip-block";
    const trim = button(hitTargetProps("trim-in", "clip-b", 2), {
      left: 200,
      top: 106,
      right: 208,
      bottom: 174,
    });
    trim.setAttribute("data-hit-selected", "true");
    const body = button(hitTargetProps("clip", "clip-b", 2), {
      left: 200,
      top: 106,
      right: 400,
      bottom: 174,
    });
    body.classList.add("clip-hit");
    block.append(body, trim);
    root.append(block);
    record("body", body);
    record("trim", trim);
    press(trim, "pointerdown", 226, 140);
    press(trim, "pointerup", 226, 140);
    vi.runAllTimers();
    expect(log.slice(0, 2)).toEqual([
      "body:pointerdown@226,140",
      "body:pointerup@226,140",
    ]);

    const doubled: Element[] = [];
    body.addEventListener("dblclick", () => doubled.push(body));
    trim.dispatchEvent(
      new MouseEvent("dblclick", {
        bubbles: true,
        clientX: 226,
        clientY: 140,
        detail: 2,
      }),
    );
    expect(doubled).toEqual([body]);

    log.length = 0;
    press(trim, "pointerdown", 204, 140);
    press(trim, "pointerup", 204, 140);
    vi.runAllTimers();
    expect(log.slice(0, 2)).toEqual([
      "trim:pointerdown@204,140",
      "trim:pointerup@204,140",
    ]);
  });

  it("holds a selected trim strip still arms it as before", () => {
    const { trim } = edgeCluster();
    trim.setAttribute("data-hit-selected", "true");
    press(trim, "pointerdown", 204, 170);
    router.longPress();
    press(trim, "pointermove", 240, 170);
    press(trim, "pointerup", 240, 170);
    vi.runAllTimers();

    expect(arms[0]).toMatchObject({ kind: "trim-in", quiet: undefined });

    expect(log.slice(0, 2)).toEqual([
      "trim:pointerdown@204,170",
      "trim:pointermove@240,170",
    ]);
  });

  it("still defers a touch on an unselected target beside a selected one", () => {
    const { trim, fade } = edgeCluster();
    trim.setAttribute("data-hit-selected", "true");
    const down = press(fade, "pointerdown", 210, 112);
    expect(router.defers(down)).toBe(true);
    router.longPress();

    expect(views.at(-1)?.hits.map((h) => h.candidate.kind)).toEqual([
      "trim-in",
      "fade-in",
    ]);
  });

  it("leaves an armed Select range its touches", () => {
    const { fade } = edgeCluster();
    root.setAttribute("data-range-armed", "true");
    const down = press(fade, "pointerdown", 204, 117);

    expect(router.defers(down)).toBe(false);
  });

  it("stays open after the lift, then taps the picked target at its real place", () => {
    const { fade } = edgeCluster();
    press(fade, "pointerdown", 204, 117);
    router.longPress();
    press(fade, "pointerup", 204, 117);
    expect(views.at(-1)?.fingerDown).toBe(false);

    const chip = document.createElement("button");
    chip.setAttribute(TARGET_ID_ATTR, "1");
    document.body.append(chip);
    document.elementFromPoint = () => chip;
    press(chip, "pointerdown", 120, 40, 9);
    press(chip, "pointerup", 120, 40, 9);
    vi.runAllTimers();
    chip.remove();

    expect(views.at(-1)).toBeNull();
    expect(log).toEqual([
      "fade:pointerdown@206,112",
      "fade:pointerup@206,112",
      "fade:click@206,112",
    ]);
  });

  it("leaves the chips open, with none over, after a lift past them", () => {
    const { fade } = edgeCluster();
    press(fade, "pointerdown", 204, 117);
    router.longPress();
    document.elementFromPoint = () => null;
    press(fade, "pointermove", 300, 53);
    press(fade, "pointerup", 300, 53);
    expect(views.at(-1)).toMatchObject({
      fingerDown: false,
      over: null,
      armed: false,
    });
    expect(views.at(-1)).not.toHaveProperty("page");
  });

  it("closes with no change on pointercancel or close()", () => {
    const { fade } = edgeCluster();
    press(fade, "pointerdown", 204, 117);
    router.longPress();
    press(fade, "pointercancel", 204, 117);
    expect(views.at(-1)).toBeNull();

    press(fade, "pointerdown", 204, 117, 10);
    router.longPress();
    router.close();
    expect(views.at(-1)).toBeNull();
    expect(log).toEqual([]);
    expect(views.some((v) => v?.fingerDown === false)).toBe(false);
  });

  function pressedThenSlidOff() {
    const { fade } = edgeCluster();
    const chip = document.createElement("button");
    chip.setAttribute(TARGET_ID_ATTR, "1");
    document.body.append(chip);
    document.elementFromPoint = (x: number) => (x > 230 ? chip : null);
    press(fade, "pointerdown", 204, 117);
    router.longPress();
    press(fade, "pointerup", 204, 117);
    press(chip, "pointerdown", 250, 40, 9);
    return { chip };
  }

  it("reports the lifted view again when a chip pressed after the lift is slid off and lifted", () => {
    const { chip } = pressedThenSlidOff();
    expect(views.at(-1)).toMatchObject({ fingerDown: true, over: 1 });
    press(chip, "pointermove", 200, 40, 9);
    press(chip, "pointerup", 200, 40, 9);
    chip.remove();
    expect(views.at(-1)).toEqual(
      expect.objectContaining({ fingerDown: false, over: null, armed: false }),
    );
    expect(views.at(-1)).not.toBeNull();
  });

  it("closes, with no lifted view, on a pointercancel of the finger pressed on a chip after the lift", () => {
    const { chip } = pressedThenSlidOff();
    const seen = views.length;
    press(chip, "pointercancel", 250, 40, 9);
    chip.remove();
    expect(views.at(-1)).toBeNull();
    expect(views.slice(seen).some((v) => v?.fingerDown === false)).toBe(false);
  });

  it("swallows the click of the tap that closed it", () => {
    onlyReplays = false;
    const { fade } = edgeCluster();
    press(fade, "pointerdown", 204, 117);
    router.longPress();
    press(fade, "pointerup", 204, 117);
    vi.advanceTimersByTime(1000);
    router.close();
    fade.click();
    expect(log).toEqual([]);
  });

  it("lets a fresh tap elsewhere click at once after a chip drag lifts", () => {
    const { fade } = edgeCluster();
    const chip = document.createElement("button");
    chip.setAttribute(TARGET_ID_ATTR, "1");
    const confirm = document.createElement("button");
    document.body.append(chip, confirm);
    document.elementFromPoint = (x: number) => (x > 230 ? chip : null);
    press(fade, "pointerdown", 204, 117);
    router.longPress();
    press(fade, "pointermove", 236, 53);
    vi.advanceTimersByTime(CHIP_SETTLE_MS);
    press(fade, "pointermove", 250, 53);
    press(fade, "pointerup", 250, 53);
    vi.runAllTimers();
    chip.remove();
    const clicked = vi.fn();
    confirm.addEventListener("click", clicked);

    press(confirm, "pointerdown", 20, 20, 8);
    press(confirm, "pointerup", 20, 20, 8);
    confirm.click();
    confirm.remove();
    expect(clicked).toHaveBeenCalledOnce();
  });

  it("never grabs a chip the finger only rests on, however long", () => {
    const { fade } = edgeCluster();
    const chip = document.createElement("button");
    chip.setAttribute(TARGET_ID_ATTR, "1");
    document.body.append(chip);
    document.elementFromPoint = (x: number) => (x > 230 ? chip : null);

    press(fade, "pointerdown", 204, 117);
    router.longPress();
    press(fade, "pointermove", 236, 53);
    expect(views.at(-1)?.over).toBe(1);
    vi.advanceTimersByTime(LONG_PRESS_MS * 4);
    expect(log).toEqual([]);
    expect(views.at(-1)).toMatchObject({ over: 1, fingerDown: true });
    press(fade, "pointerup", 236, 53);
    vi.runAllTimers();
    expect(views.at(-1)).toBeNull();
    // Lifting after the long rest picks the target with a tap, in place.
    expect(log).toEqual([
      "fade:pointerdown@206,112",
      "fade:pointerup@206,112",
      "fade:click@206,112",
    ]);
    chip.remove();
  });

  /** Two chips in a row: chip 0 left of x 240, chip 1 from there. */
  function chipRow() {
    const chips = ["0", "1"].map((index) => {
      const chip = document.createElement("button");
      chip.setAttribute(TARGET_ID_ATTR, index);
      document.body.append(chip);
      return chip;
    });
    document.elementFromPoint = (x: number, y: number) =>
      y > 80 ? null : x < 240 ? first(chips) : at(chips, 1);
    return chips;
  }

  it("drags a settled chip's target on a slide along its axis, with no rest", () => {
    const { fade } = edgeCluster();
    const chips = chipRow();
    press(fade, "pointerdown", 204, 117);
    router.longPress();
    press(fade, "pointermove", 250, 53);
    expect(views.at(-1)).toMatchObject({ over: 1, armed: false });
    vi.advanceTimersByTime(CHIP_SETTLE_MS);
    expect(views.at(-1)).toMatchObject({ over: 1, armed: true });
    // 14 px right, 1 px down: along the fade's time axis.
    press(fade, "pointermove", 264, 54);
    press(fade, "pointerup", 274, 54);
    vi.runAllTimers();
    for (const chip of chips) chip.remove();

    expect(views.at(-1)).toBeNull();
    expect(targets).toEqual([{ kind: "fade-in", id: "clip-b" }]);
    // Offset from where the finger settled (250,53) to the fade (206,112),
    // along time only: the 1 px down never reaches it.
    expect(log).toEqual([
      "fade:pointerdown@206,112",
      "fade:pointermove@220,112",
      "fade:pointerup@230,112",
    ]);
  });

  it("never grabs while the finger sweeps across the chips, or moves off the axis", () => {
    const { fade } = edgeCluster();
    const chips = chipRow();
    press(fade, "pointerdown", 204, 117);
    router.longPress();
    for (let x = 200; x <= 300; x += 12) {
      press(fade, "pointermove", x, 53);
      vi.advanceTimersByTime(16);
    }
    // Settled on chip 1, then straight down (off a time-only axis).
    vi.advanceTimersByTime(CHIP_SETTLE_MS);
    press(fade, "pointermove", 296, 70);
    expect(views.at(-1)).toMatchObject({ over: 1, armed: false });
    press(fade, "pointerup", 296, 70);
    vi.runAllTimers();
    for (const chip of chips) chip.remove();

    expect(log).toEqual([
      "fade:pointerdown@206,112",
      "fade:pointerup@206,112",
      "fade:click@206,112",
    ]);
  });

  it("drags a chip pressed again after the lift on its first slide along the axis", () => {
    const { fade } = edgeCluster();
    const chips = chipRow();
    press(fade, "pointerdown", 204, 117);
    router.longPress();
    press(fade, "pointerup", 204, 117);
    expect(views.at(-1)).toMatchObject({ fingerDown: false });

    press(at(chips, 1), "pointerdown", 250, 40, 9);
    expect(views.at(-1)).toMatchObject({
      fingerDown: true,
      over: 1,
      armed: true,
    });
    press(at(chips, 1), "pointermove", 262, 40, 9);
    press(at(chips, 1), "pointerup", 270, 41, 9);
    vi.runAllTimers();
    for (const chip of chips) chip.remove();

    expect(log).toEqual([
      "fade:pointerdown@206,112",
      "fade:pointermove@218,112",
      "fade:pointerup@226,112",
    ]);
  });

  it("selects a chip pressed again and lifted without moving", () => {
    const { fade } = edgeCluster();
    const chips = chipRow();
    press(fade, "pointerdown", 204, 117);
    router.longPress();
    press(fade, "pointerup", 204, 117);
    press(first(chips), "pointerdown", 200, 40, 9);
    press(first(chips), "pointermove", 204, 41, 9);
    press(first(chips), "pointerup", 204, 41, 9);
    vi.runAllTimers();
    for (const chip of chips) chip.remove();

    expect(targets).toEqual([{ kind: "trim-in", id: "clip-b" }]);
    expect(log).toEqual([
      "trim:pointerdown@204,117",
      "trim:pointerup@204,117",
      "trim:click@204,117",
    ]);
  });

  it("cancels scrolling only while it owns the finger", () => {
    const { fade } = edgeCluster();
    const scroll = () => {
      const event = new Event("touchmove", { bubbles: true, cancelable: true });
      fade.dispatchEvent(event);
      return event.defaultPrevented;
    };
    press(fade, "pointerdown", 204, 117);
    const whilePressing = scroll();
    router.longPress();
    const whileOpen = scroll();

    expect({ whilePressing, whileOpen }).toEqual({
      whilePressing: false,
      whileOpen: true,
    });
  });
});

describe("ambiguous touch pre-hold feedback", () => {
  const origin = { x: 204, y: 117 };

  function targetsAtOrigin(crowded = true) {
    const fade = button(hitTargetProps("fade-in", "clip-b", 2.3), {
      left: 200,
      top: 106,
      right: 212,
      bottom: 118,
    });
    const trim = button(hitTargetProps("trim-in", "clip-b", 2), {
      left: 200,
      top: 106,
      right: 208,
      bottom: 174,
    });
    root.append(fade);
    if (crowded) root.append(trim);
    return fade;
  }

  it("shows one neutral contact after 120ms and clears before the chooser opens at the ordinary hold", () => {
    const fade = targetsAtOrigin();
    press(fade, "pointerdown", origin.x, origin.y);
    vi.advanceTimersByTime(119);
    expect(preHolds).toEqual([]);
    expect(views).toEqual([]);
    vi.advanceTimersByTime(1);
    expect(preHolds).toEqual([origin]);
    expect(views).toEqual([]);
    expect(targets).toEqual([]);
    vi.advanceTimersByTime(LONG_PRESS_MS - 120);
    router.longPress();
    expect(preHolds).toEqual([origin, null]);
    expect(views[0]?.hits).toHaveLength(2);
    expect(targets).toEqual([]);
    press(fade, "pointercancel", origin.x, origin.y);
    vi.advanceTimersByTime(LONG_PRESS_MS);
    expect(preHolds).toEqual([origin, null]);
  });

  it.each([
    "release",
    "move",
    "scroll",
    "cancel",
    "interrupt",
    "pinch",
    "off-timeline pinch",
    "dispose",
  ] as const)("drops a pending cue on %s and never shows it late", (action) => {
    const fade = targetsAtOrigin();
    const down = press(fade, "pointerdown", origin.x, origin.y);
    vi.advanceTimersByTime(119);
    cancel(action, fade, down);
    vi.advanceTimersByTime(LONG_PRESS_MS);
    expect(preHolds).toEqual([]);
  });

  it.each([
    "release",
    "move",
    "scroll",
    "cancel",
    "interrupt",
    "pinch",
    "off-timeline pinch",
    "dispose",
  ] as const)(
    "clears a visible cue on %s and never restores it for that press",
    (action) => {
      const fade = targetsAtOrigin();
      const down = press(fade, "pointerdown", origin.x, origin.y);
      vi.advanceTimersByTime(120);
      expect(preHolds).toEqual([origin]);
      cancel(action, fade, down);
      vi.advanceTimersByTime(LONG_PRESS_MS);
      expect(preHolds).toEqual([origin, null]);
    },
  );

  function cancel(action: string, fade: Element, down: PointerEvent) {
    switch (action) {
      case "release":
        press(fade, "pointerup", origin.x, origin.y);
        break;
      case "move":
        press(fade, "pointermove", origin.x + TOUCH_SLOP_PX + 1, origin.y);
        press(fade, "pointermove", origin.x, origin.y);
        break;
      case "scroll":
        root.dispatchEvent(new Event("scroll"));
        break;
      case "cancel":
        press(fade, "pointercancel", origin.x, origin.y);
        break;
      case "interrupt":
        router.cancelPress(down);
        break;
      case "pinch":
        press(fade, "pointerdown", origin.x + 60, origin.y + 60, 8);
        break;
      case "off-timeline pinch":
        press(document.body, "pointerdown", origin.x + 60, origin.y + 60, 8);
        break;
      case "dispose":
        router.dispose();
        break;
      default:
        throw new Error(action);
    }
  }

  it("ignores another pointer's move and drift within slop", () => {
    const fade = targetsAtOrigin();
    press(fade, "pointerdown", origin.x, origin.y);
    press(fade, "pointermove", origin.x + 80, origin.y, 8, "mouse");
    press(fade, "pointermove", origin.x + TOUCH_SLOP_PX, origin.y);
    vi.advanceTimersByTime(120);
    expect(preHolds).toEqual([origin]);
  });

  it.each(["mouse", "pen", "armed range", "single", "empty"] as const)(
    "shows no pre-hold cue for %s",
    (kind) => {
      const fade = targetsAtOrigin(kind !== "single");
      const type = kind === "mouse" || kind === "pen" ? kind : "touch";
      if (kind === "armed range") root.setAttribute("data-range-armed", "");
      const surface = button(HIT_SURFACE_PROPS, {
        left: 500,
        top: 100,
        right: 800,
        bottom: 200,
      });
      root.append(surface);
      if (kind === "empty") press(surface, "pointerdown", 650, 150);
      else press(fade, "pointerdown", origin.x, origin.y, 7, type);
      vi.advanceTimersByTime(LONG_PRESS_MS);
      expect(preHolds).toEqual([]);
    },
  );
});
