import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { FakeResizeObserver, stubResizeObserver } from "../test/resizeObserver";
import { isTextClipped, useClippedText } from "./clippedText";

type Metrics = {
  scrollWidth: number;
  clientWidth: number;
  scrollHeight: number;
  clientHeight: number;
  rangeWidth: number;
  boxWidth: number;
};

const FITS: Metrics = {
  scrollWidth: 100,
  clientWidth: 100,
  scrollHeight: 18,
  clientHeight: 18,
  rangeWidth: 90,
  boxWidth: 100,
};

function measured(metrics: Metrics) {
  const element = document.createElement("span");
  element.textContent = "A name";
  document.body.append(element);
  const apply = (next: Metrics) => {
    for (const key of [
      "scrollWidth",
      "clientWidth",
      "scrollHeight",
      "clientHeight",
    ] as const) {
      Object.defineProperty(element, key, {
        configurable: true,
        value: next[key],
      });
    }
    vi.spyOn(element, "getBoundingClientRect").mockReturnValue({
      width: next.boxWidth,
    } as DOMRect);
    vi.spyOn(Range.prototype, "getBoundingClientRect").mockReturnValue({
      width: next.rangeWidth,
    } as DOMRect);
  };
  apply(metrics);
  return { element, apply };
}

afterEach(() => {
  document.body.replaceChildren();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
});

describe("isTextClipped", () => {
  it("is true when the content is wider than the box", () => {
    const { element } = measured({ ...FITS, scrollWidth: 359 });
    expect(isTextClipped(element)).toBe(true);
  });

  it("is true when the content is taller than the box", () => {
    const { element } = measured({ ...FITS, scrollHeight: 35 });
    expect(isTextClipped(element)).toBe(true);
  });

  it("is true when the text overflows by a fraction of a pixel", () => {
    const { element } = measured({ ...FITS, rangeWidth: 100.3 });
    expect(isTextClipped(element)).toBe(true);
  });

  it("is false when the text fits", () => {
    const { element } = measured(FITS);
    expect(isTextClipped(element)).toBe(false);
  });
});

describe("useClippedText", () => {
  beforeEach(() => stubResizeObserver());

  function setup(active: boolean, text: string, metrics: Metrics) {
    const { element, apply } = measured(metrics);
    const ref = { current: element };
    const view = renderHook(
      (props: { active: boolean; text: string }) =>
        useClippedText(ref, props.active, props.text),
      { initialProps: { active, text } },
    );
    return { element, apply, ...view };
  }

  it("watches nothing while inactive", () => {
    const { result } = setup(false, "A", { ...FITS, scrollWidth: 300 });
    expect(FakeResizeObserver.all).toHaveLength(0);
    expect(result.current).toBe(false);
  });

  it("measures and watches one element while active, and lets go after", () => {
    const { result, rerender } = setup(true, "A", {
      ...FITS,
      scrollWidth: 300,
    });
    expect(result.current).toBe(true);
    expect(FakeResizeObserver.all).toHaveLength(1);
    expect(FakeResizeObserver.all[0]?.disconnected).toBe(false);
    rerender({ active: false, text: "A" });
    expect(FakeResizeObserver.all[0]?.disconnected).toBe(true);
    expect(result.current).toBe(false);
  });

  it("measures again on a resize and on a text change", () => {
    const { result, apply, element, rerender } = setup(true, "A", FITS);
    expect(result.current).toBe(false);
    apply({ ...FITS, scrollWidth: 300 });
    act(() => FakeResizeObserver.of(element).fire(element));
    expect(result.current).toBe(true);
    apply(FITS);
    rerender({ active: true, text: "B" });
    expect(result.current).toBe(false);
  });
});
