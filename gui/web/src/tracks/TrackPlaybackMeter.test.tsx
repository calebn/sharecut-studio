import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Suspense, startTransition, useLayoutEffect, useState } from "react";
import { flushSync } from "react-dom";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  setPlaybackTrackClipped,
  synchronizePlaybackClipLatches,
} from "../audio/playbackClipLatches";
import { bindPlaybackMeterSource } from "../audio/playbackMeterSource";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { at, first } from "../test/at";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { TrackPlaybackMeter } from "./TrackPlaybackMeter";

let tick: FrameRequestCallback | null = null;
let unbind: (() => void) | null = null;
function frame(now = 100) {
  act(() => {
    tick?.(now);
  });
}

beforeEach(() => {
  synchronizePlaybackClipLatches(-1, []);
  useDawStore.setState({
    isPlaying: true,
    sourcePreview: null,
    projectEpoch: 1,
    project: minimalProject({
      tracks: [sampleTrack({ id: "host", label: "Mira" })],
    }),
  });
  vi.stubGlobal(
    "requestAnimationFrame",
    vi.fn((next: FrameRequestCallback) => {
      tick = next;
      return 1;
    }),
  );
  vi.stubGlobal("cancelAnimationFrame", vi.fn());
});
afterEach(() => {
  unbind?.();
  unbind = null;
  vi.unstubAllGlobals();
});

describe("track playback peak meter", () => {
  it("shows measured peak, retains clip across pause and seek, and clears on request", async () => {
    let samples = [1];
    unbind = bindPlaybackMeterSource({ read: () => samples });
    const { container } = render(
      <TrackPlaybackMeter trackId="host" label="Mira" />,
    );
    frame();
    const meter = screen.getByRole("meter", { name: "Mira playback level" });
    expect(meter).toHaveAttribute("aria-valuenow", "0");
    expect(meter).toHaveAttribute("aria-valuetext", "Clipping: peak 0 dBFS");
    const clear = screen.getByRole("button", {
      name: "Clear clip light for Mira",
    });
    expect(clear).toBeEnabled();
    expect(
      screen.getByRole("img", { name: "Clipping detected" }),
    ).toBeVisible();
    samples = [0];
    act(() => useDawStore.setState({ isPlaying: false, playheadSec: 2 }));
    expect(clear).toBeEnabled();
    expect(meter).toHaveAttribute(
      "aria-valuetext",
      "Playback stopped. Clipping detected",
    );
    expect(cancelAnimationFrame).toHaveBeenCalled();
    await userEvent.click(clear);
    expect(clear).toBeDisabled();
    await expectNoA11yViolations(container);
  });

  it("distinguishes unavailable evidence and source replacement without clearing a clip", () => {
    unbind = bindPlaybackMeterSource({ read: () => [1] });
    render(<TrackPlaybackMeter trackId="host" label="Mira" />);
    frame();
    act(() => {
      unbind?.();
      unbind = bindPlaybackMeterSource({ read: () => null });
    });
    frame(150);
    expect(screen.getByRole("meter")).toHaveAttribute(
      "aria-valuetext",
      "Playback level unavailable. Clipping detected",
    );
    expect(screen.getByRole("button")).toBeEnabled();
    act(() => useDawStore.setState({ projectEpoch: 2 }));
    expect(screen.getByRole("button")).toBeDisabled();
  });

  it("freezes reduced-motion bars while continuing overload protection", () => {
    vi.stubGlobal("matchMedia", () => ({ matches: true }));
    unbind = bindPlaybackMeterSource({ read: () => [1] });
    render(<TrackPlaybackMeter trackId="host" label="Mira" />);
    frame();
    expect(screen.getByRole("meter")).toHaveAttribute("aria-valuenow", "-60");
    expect(screen.getByRole("button")).toBeEnabled();
  });

  it("retains the clip latch across responsive shell remounts until cleared", async () => {
    unbind = bindPlaybackMeterSource({ read: () => [1] });
    const first = render(<TrackPlaybackMeter trackId="host" label="Mira" />);
    frame();
    act(() => useDawStore.setState({ isPlaying: false }));
    first.unmount();
    const second = render(<TrackPlaybackMeter trackId="host" label="Mira" />);
    expect(screen.getByRole("button")).toBeEnabled();
    await userEvent.click(screen.getByRole("button"));
    second.unmount();
    render(<TrackPlaybackMeter trackId="host" label="Mira" />);
    expect(screen.getByRole("button")).toBeDisabled();
  });

  it("drops removed track latches while the meter source and leaf are absent", () => {
    unbind = bindPlaybackMeterSource({ read: () => [1] });
    const first = render(<TrackPlaybackMeter trackId="host" label="Mira" />);
    frame();
    act(() => {
      unbind?.();
      unbind = null;
    });
    first.unmount();
    act(() =>
      useDawStore.setState({ project: minimalProject(), isPlaying: false }),
    );
    act(() =>
      useDawStore.setState({
        project: minimalProject({ tracks: [sampleTrack({ id: "host" })] }),
      }),
    );
    act(() => {
      unbind = bindPlaybackMeterSource({ read: () => [0] });
    });
    render(<TrackPlaybackMeter trackId="host" label="Mira" />);
    expect(screen.getByRole("button")).toBeDisabled();
  });

  it("clears both rail and labeled inspector latch while paused", async () => {
    useDawStore.setState({ isPlaying: false });
    render(
      <>
        <TrackPlaybackMeter trackId="host" label="Mira" />
        <TrackPlaybackMeter trackId="host" label="Mira" inspector />
      </>,
    );
    act(() => setPlaybackTrackClipped("host", true));
    const controls = screen.getAllByRole("button", {
      name: "Clear clip light for Mira",
    });
    expect(first(controls)).toBeEnabled();
    expect(at(controls, 1)).toHaveTextContent("Clear clip light");
    await userEvent.click(at(controls, 1));
    expect(first(controls)).toBeDisabled();
    expect(at(controls, 1)).toHaveAttribute("aria-disabled", "true");
    for (const meter of screen.getAllByRole("meter")) {
      expect(meter).toHaveAttribute("aria-valuetext", "Playback stopped");
    }
    expect(useDawStore.getState().isPlaying).toBe(false);
  });

  it("keeps the labeled inspector button focusable and says visibly why there is nothing to clear", async () => {
    useDawStore.setState({ isPlaying: false });
    const { container } = render(
      <TrackPlaybackMeter trackId="host" label="Mira" inspector />,
    );
    const clear = screen.getByRole("button", {
      name: "Clear clip light for Mira",
    });
    const note = screen.getByText("No clipping to clear.");
    expect(note).toBeVisible();
    expect(clear).toHaveAttribute("aria-disabled", "true");
    expect(clear).toHaveAttribute("aria-describedby", note.id);
    expect(clear).toBeEnabled();
    clear.focus();
    expect(clear).toHaveFocus();
    await userEvent.click(clear);
    expect(screen.getByText("No clipping to clear.")).toBeVisible();
    await expectNoA11yViolations(container);
    act(() => setPlaybackTrackClipped("host", true));
    expect(clear).not.toHaveAttribute("aria-disabled");
    expect(clear).not.toHaveAccessibleDescription(/No clipping to clear/);
    expect(screen.queryByText("No clipping to clear.")).toBeNull();
  });

  it("retires availability before the first frame of each committed source entry", () => {
    const a = { read: vi.fn(() => [0.1]) };
    const b = { read: vi.fn(() => [0.2]) };
    unbind = bindPlaybackMeterSource(a);
    const { container } = render(
      <TrackPlaybackMeter trackId="host" label="Mira" />,
    );
    const root = container.querySelector(".track-playback-meter");
    const meter = screen.getByRole("meter");
    expect(root).toHaveAttribute("data-available", "false");
    frame(0);
    expect(root).toHaveAttribute("data-available", "true");
    expect(meter).toHaveAttribute("aria-valuenow", "-20");
    act(() => {
      unbind = bindPlaybackMeterSource(b);
    });
    expect(root).toHaveAttribute("data-available", "false");
    expect(meter).toHaveAttribute("aria-valuenow", "-20");
    act(() => {
      unbind = bindPlaybackMeterSource(a);
    });
    expect(root).toHaveAttribute("data-available", "false");
    expect(a.read).toHaveBeenCalledTimes(1);
    expect(b.read).not.toHaveBeenCalled();
    frame(40);
    expect(root).toHaveAttribute("data-available", "true");
    expect(a.read).toHaveBeenCalledTimes(2);
  });

  it("resets availability on resume and epoch replacement while retaining clip ownership", () => {
    unbind = bindPlaybackMeterSource({ read: () => [1] });
    const { container } = render(
      <TrackPlaybackMeter trackId="host" label="Mira" />,
    );
    const root = container.querySelector(".track-playback-meter");
    frame(0);
    act(() => useDawStore.setState({ isPlaying: false }));
    expect(root).toHaveAttribute("data-available", "false");
    expect(screen.getByRole("button")).toBeEnabled();
    act(() => useDawStore.setState({ isPlaying: true }));
    expect(root).toHaveAttribute("data-available", "false");
    frame(40);
    expect(root).toHaveAttribute("data-available", "true");
    act(() => useDawStore.setState({ projectEpoch: 2 }));
    expect(root).toHaveAttribute("data-available", "false");
    expect(screen.getByRole("button")).toBeDisabled();
  });

  it("clears clip using the latest analysed frame even before level publication is due", async () => {
    let samples = [0.1];
    unbind = bindPlaybackMeterSource({ read: () => samples });
    render(<TrackPlaybackMeter trackId="host" label="Mira" />);
    frame(0);
    act(() => setPlaybackTrackClipped("host", true));
    samples = [0.2];
    frame(10);
    expect(screen.getByRole("meter")).toHaveAttribute("aria-valuenow", "-20");
    await userEvent.click(screen.getByRole("button"));
    expect(screen.getByRole("meter")).toHaveAttribute("aria-valuenow", "-14");
    expect(screen.getByRole("button")).toBeDisabled();
  });

  it("keeps the committed source subscription through an abandoned track render", () => {
    const read = vi.fn((_trackId: string) => [0.1]);
    unbind = bindPlaybackMeterSource({ read });
    const never = new Promise<void>(() => {});
    let tentativeRenders = 0;
    function PendingRender({ suspend }: { suspend: boolean }): null {
      if (suspend) {
        tentativeRenders += 1;
        throw never;
      }
      return null;
    }
    const view = (trackId: string, suspend: boolean) => (
      <Suspense fallback={<p>Pending meter track</p>}>
        <TrackPlaybackMeter trackId={trackId} label="Mira" />
        <PendingRender suspend={suspend} />
      </Suspense>
    );
    const { rerender, container } = render(view("host", false));
    frame(0);
    act(() => {
      startTransition(() => rerender(view("tentative", true)));
    });
    expect(tentativeRenders).toBeGreaterThan(0);
    expect(screen.queryByText("Pending meter track")).toBeNull();
    rerender(view("host", false));
    expect(container.querySelector(".track-playback-meter")).toHaveAttribute(
      "data-available",
      "true",
    );
    frame(40);
    expect(read.mock.calls).toEqual([["host"], ["host"]]);
  });

  it("does not revive default-priority frame availability after committed track round trips", () => {
    unbind = bindPlaybackMeterSource({ read: () => [0.1] });
    let changeTrack!: (trackId: string) => void;
    function Harness() {
      const [trackId, setTrackId] = useState("host");
      useLayoutEffect(() => {
        changeTrack = setTrackId;
      }, []);
      return <TrackPlaybackMeter trackId={trackId} label={trackId} />;
    }
    const { container } = render(<Harness />);
    act(() => {
      tick?.(0);
      flushSync(() => changeTrack("other"));
      expect(
        screen.getByRole("meter", { name: "other playback level" }),
      ).toBeInTheDocument();
      flushSync(() => changeTrack("host"));
      expect(
        screen.getByRole("meter", { name: "host playback level" }),
      ).toBeInTheDocument();
    });
    expect(container.querySelector(".track-playback-meter")).toHaveAttribute(
      "data-available",
      "false",
    );
    frame(40);
    expect(container.querySelector(".track-playback-meter")).toHaveAttribute(
      "data-available",
      "true",
    );
  });

  it("never samples idle transport", () => {
    const read = vi.fn(() => [1]);
    unbind = bindPlaybackMeterSource({ read });
    useDawStore.setState({ isPlaying: false });
    render(<TrackPlaybackMeter trackId="host" label="Mira" />);
    expect(requestAnimationFrame).not.toHaveBeenCalled();
    expect(read).not.toHaveBeenCalled();
  });

  it("uses plain-language tooltip copy without premix or master jargon", () => {
    const { container } = render(
      <TrackPlaybackMeter trackId="host" label="Mira" />,
    );
    const meterRoot = container.querySelector(".track-playback-meter");
    const tipText = meterRoot?.getAttribute("data-tip") ?? "";
    expect(tipText).toBe("Peak track level before mixing");
    expect(tipText.toLowerCase()).not.toContain("premix");
    expect(tipText.toLowerCase()).not.toContain("master");
  });
});
