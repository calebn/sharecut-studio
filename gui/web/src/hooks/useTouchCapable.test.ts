import { act, renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { stubMatchMedia } from "../test/matchMedia";
import { resetTouchSeenForTests, useTouchCapable } from "./useTouchCapable";

const pointerdown = (pointerType: string) =>
  act(() => {
    const event = new Event("pointerdown", { bubbles: true });
    Object.defineProperty(event, "pointerType", { value: pointerType });
    window.dispatchEvent(event);
  });

describe("useTouchCapable", () => {
  beforeEach(resetTouchSeenForTests);
  afterEach(() => vi.unstubAllGlobals());

  it("is true when a coarse pointer exists, with no event", () => {
    stubMatchMedia(true);
    expect(renderHook(() => useTouchCapable()).result.current).toBe(true);
  });

  it("turns true on a touch pointerdown and stays true through mouse input", () => {
    stubMatchMedia(false);
    const { result } = renderHook(() => useTouchCapable());
    expect(result.current).toBe(false);
    pointerdown("mouse");
    expect(result.current).toBe(false);
    pointerdown("touch");
    expect(result.current).toBe(true);
    pointerdown("mouse");
    act(() => {
      window.dispatchEvent(new Event("pointermove"));
    });
    expect(result.current).toBe(true);
  });

  it("is false without matchMedia and without a touch", () => {
    vi.stubGlobal("matchMedia", undefined);
    expect(renderHook(() => useTouchCapable()).result.current).toBe(false);
  });

  it("follows a change of the coarse query", () => {
    const media = stubMatchMedia(false);
    const { result } = renderHook(() => useTouchCapable());
    expect(result.current).toBe(false);
    act(() => media.setMatches(true));
    expect(result.current).toBe(true);
    act(() => media.setMatches(false));
    expect(result.current).toBe(false);
  });
});
