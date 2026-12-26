import "@testing-library/jest-dom/vitest";
import { readFileSync } from "node:fs";
import { join } from "node:path";
import { cleanup } from "@testing-library/react";
import { afterAll, afterEach, expect, vi } from "vitest";
import { resetServerClock } from "../presence/clock";
import { resetLoadingClockForTests } from "../stage/frame/loadingClock";
import { resetHostReach } from "../state/hostReach";
import { resetLiveApprovalSync } from "../state/liveApprovalSync";
import { resetLiveReviewSync } from "../state/liveReviewSync";
import { resetPublishKeyForTests } from "../state/publishKey";
import { resetReviewPictureSync } from "../state/reviewPictureSync";
import { resetFeedbackRepeatForTests } from "../state/uiSlice";
import { resetBarFocusCarryForTests } from "../system/useBarFocusRescue";
import { resetWaveformQualityTierForTests } from "../waveform/qualityTier";
import { resetQuestions } from "./ask";

declare module "vitest" {
  interface Assertion<R, T> {
    /** A gate: `aria-disabled`, no native `disabled`, and `data-tip` when a reason is given. */
    toBeGated(reason?: unknown): R;
  }
}

expect.extend({
  toBeGated(element: Element, reason?: unknown) {
    const native = element.matches(":disabled");
    const aria = element.getAttribute("aria-disabled");
    const tip = element.getAttribute("data-tip");
    return {
      pass:
        !native &&
        aria === "true" &&
        (reason === undefined || this.equals(tip, reason)),
      message: () =>
        `expected the element ${this.isNot ? "not " : ""}to be gated: ` +
        `native disabled=${native}, aria-disabled=${aria}, data-tip=${tip}`,
    };
  },
});

if (typeof document !== "undefined") {
  const playerAb = document.createElement("style");
  playerAb.textContent = readFileSync(
    join(import.meta.dirname, "../styles/partials/system-player-ab.css"),
    "utf8",
  );
  document.head.append(playerAb);
}

// axe color-contrast probes canvas; jsdom has no implementation.
HTMLCanvasElement.prototype.getContext = vi.fn().mockReturnValue(null);

// jsdom plays nothing and reports a missing feature for each video that leaves the page.
HTMLMediaElement.prototype.load = () => undefined;

// jsdom has no Popover API and its UA stylesheet hides every closed
// [popover]: showing one drops the attribute so Menu panels render.
HTMLElement.prototype.showPopover ??= function showPopover(this: HTMLElement) {
  this.removeAttribute("popover");
};
HTMLElement.prototype.hidePopover ??= () => undefined;

// jsdom's pointer capture only knows the mouse (pointerId 1) and throws
// NotFoundError for every other id, so no synthetic touch could be captured.
for (const name of [
  "setPointerCapture",
  "releasePointerCapture",
  "hasPointerCapture",
]) {
  if (typeof Element !== "undefined") {
    Reflect.deleteProperty(Element.prototype, name);
  }
}

// jsdom's matchMedia evaluates a fixed viewport and no pointer type. Tests
// install their own, and the code under them treats a missing one as desktop.
if (typeof window !== "undefined") {
  Reflect.deleteProperty(window, "matchMedia");
}

// jsdom has no hit testing; axe's elementsFromPoint polyfill calls this.
document.elementFromPoint ??= () => null;

Object.defineProperty(Range.prototype, "getBoundingClientRect", {
  configurable: true,
  value: () => ({ width: 0 }) as DOMRect,
});

class ResizeObserverStub {
  observe(): void {}
  unobserve(): void {}
  disconnect(): void {}
}
vi.stubGlobal("ResizeObserver", ResizeObserverStub);

// Keep Vitest on the >= 4-core standard tier regardless of CI runner vCPU count;
// qualityTier tests override hardware explicitly.
if (
  typeof navigator !== "undefined" &&
  (!Number.isFinite(navigator.hardwareConcurrency) ||
    navigator.hardwareConcurrency < 4)
) {
  Object.defineProperty(navigator, "hardwareConcurrency", {
    configurable: true,
    value: 8,
  });
}

afterEach(() => {
  cleanup();
  // Module-level singletons (one DAW store per JS runtime): reset so no test
  // sees another's server clock offset or cached publish key.
  resetServerClock();
  resetPublishKeyForTests();
  resetBarFocusCarryForTests();
  resetHostReach();
  resetLiveApprovalSync();
  resetLiveReviewSync();
  resetReviewPictureSync();
  resetLoadingClockForTests();
  resetQuestions();
  resetFeedbackRepeatForTests();
  resetWaveformQualityTierForTests();
});

// React queues work after every commit, and a file whose tests never wait
// leaves it all queued. A busy runner then takes several turns to get through
// it, and what is left when jsdom goes away throws "window is not defined".
const nextTurn = globalThis.setImmediate;
afterAll(async () => {
  for (let turn = 0; turn < 100; turn++)
    await new Promise<void>((done) => nextTurn(done));
});
