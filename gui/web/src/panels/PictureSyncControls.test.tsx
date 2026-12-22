import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { PictureSyncControls } from "./PictureSyncControls";

class FakeContext {
  static last: FakeContext | null = null;
  currentTime = 0;
  baseLatency = 0;
  outputLatency = 0.2;
  destination = {};
  beeps: number[] = [];
  resume = vi.fn(async () => undefined);
  close = vi.fn(async () => undefined);
  constructor() {
    FakeContext.last = this;
  }
  createOscillator() {
    return {
      frequency: { value: 0 },
      connect: (node: unknown) => node,
      start: (at: number) => this.beeps.push(at),
      stop: () => undefined,
    };
  }
  createGain() {
    const gain = {
      setValueAtTime: () => undefined,
      linearRampToValueAtTime: () => undefined,
    };
    return { gain, connect: (node: unknown) => node };
  }
}

describe("PictureSyncControls", () => {
  let frames: FrameRequestCallback[] = [];
  const nextFrame = (sec: number) => {
    if (FakeContext.last) FakeContext.last.currentTime = sec;
    const due = frames;
    frames = [];
    for (const frame of due) frame(0);
  };
  beforeEach(() => {
    localStorage.clear();
    frames = [];
    vi.stubGlobal("AudioContext", FakeContext);
    vi.stubGlobal("requestAnimationFrame", (run: FrameRequestCallback) =>
      frames.push(run),
    );
    vi.stubGlobal("cancelAnimationFrame", () => {
      frames = [];
    });
    useDawStore.setState({ isPlaying: true });
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    useDawStore.setState({ isPlaying: false });
  });

  it("flashes when the beep is heard, moves the flash with the nudge, and stops", async () => {
    const user = userEvent.setup();
    const { container } = render(<PictureSyncControls />);
    await user.click(screen.getByRole("button", { name: "Check" }));
    expect(useDawStore.getState().isPlaying).toBe(false);
    const flash = container.querySelector(".video-monitor-sync-flash");
    const lit = (sec: number) => {
      nextFrame(sec);
      return flash?.getAttribute("data-on") === "true";
    };
    nextFrame(0.1);
    const context = FakeContext.last as FakeContext;
    const [beep = 0] = context.beeps;
    expect(beep).toBeCloseTo(0.3, 6);
    // The speakers are 0.2 seconds behind.
    expect(lit(beep + 0.01)).toBe(false);
    expect(lit(beep + 0.21)).toBe(true);
    expect(lit(beep + 0.4)).toBe(false);
    expect(lit(beep + 1.21)).toBe(true);
    expect(context.beeps).toHaveLength(2);

    await user.click(screen.getByRole("button", { name: "+50 ms" }));
    expect(lit(beep + 2.16)).toBe(true);
    await expectNoA11yViolations(container);

    await user.click(screen.getByRole("button", { name: "Stop check" }));
    expect(context.close).toHaveBeenCalled();
    expect(container.querySelector(".video-monitor-sync-flash")).toBeNull();
  });

  it("gives the speakers back when the show plays", async () => {
    const user = userEvent.setup();
    render(<PictureSyncControls />);
    await user.click(screen.getByRole("button", { name: "Check" }));
    act(() => useDawStore.setState({ isPlaying: true }));
    expect(screen.getByRole("button", { name: "Check" })).toBeVisible();
    expect(FakeContext.last?.close).toHaveBeenCalled();
  });
});
