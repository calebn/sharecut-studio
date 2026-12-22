import { act, render } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { bindPlaybackClock } from "../audio/playbackClock";
import { useDawStore } from "../state/dawStore";
import { useQuantizedPlayheadSec } from "./useQuantizedPlayheadSec";

const CUT = [0, 11, 30];

function Probe({
  enabled,
  explicitQuantizedSec,
  edges,
  onRender,
}: {
  readonly enabled: boolean;
  readonly explicitQuantizedSec?: number;
  readonly edges?: readonly number[];
  readonly onRender: (value: number | undefined) => void;
}) {
  const bucket = useQuantizedPlayheadSec(enabled, explicitQuantizedSec, edges);
  onRender(bucket);
  return <output>{bucket ?? "off"}</output>;
}

describe("useQuantizedPlayheadSec", () => {
  afterEach(() => {
    vi.restoreAllMocks();
    useDawStore.setState({ playheadSec: 0 });
  });

  it("quantizes playheadSec into 10s buckets and ignores sub-10s ticks", () => {
    useDawStore.setState({ playheadSec: 1.2 });
    const renders: Array<number | undefined> = [];
    const view = render(
      <Probe enabled onRender={(value) => renders.push(value)} />,
    );

    expect(view.getByText("0")).toBeTruthy();
    expect(renders).toEqual([0]);

    // Sub-10s updates inside the same bucket trigger zero re-renders.
    act(() => {
      useDawStore.setState({ playheadSec: 4.8 });
      useDawStore.setState({ playheadSec: 9.95 });
    });
    expect(renders).toEqual([0]);

    // Crossing the 10s boundary re-renders exactly once per transition.
    act(() => {
      useDawStore.setState({ playheadSec: 10.1 });
    });
    expect(view.getByText("10")).toBeTruthy();
    expect(renders).toEqual([0, 10]);

    act(() => {
      useDawStore.setState({ playheadSec: 23.4 });
    });
    expect(view.getByText("20")).toBeTruthy();
    expect(renders).toEqual([0, 10, 20]);
  });

  it("changes at a cut when the listener hears it, not before", () => {
    const unbind = bindPlaybackClock(
      () => null,
      () => ({ outputLatency: 0.3 }) as AudioContext,
    );
    const play = (playheadSec: number) =>
      act(() => useDawStore.setState({ playheadSec, isPlaying: true }));
    play(9);
    const view = render(<Probe enabled edges={CUT} onRender={() => {}} />);
    play(11.05);
    expect(view.getByText("0")).toBeTruthy();
    play(11.35);
    expect(view.getByText("11")).toBeTruthy();
    unbind();
    act(() => useDawStore.setState({ isPlaying: false }));
  });

  it("changes only when the playhead crosses an edge of the edit", () => {
    const edges = [4, 4.3, 11];
    useDawStore.setState({ playheadSec: 1.2 });
    const renders: Array<number | undefined> = [];
    render(
      <Probe enabled edges={edges} onRender={(value) => renders.push(value)} />,
    );
    for (const playheadSec of [3.9, 4, 4.2, 4.3, 10.5, 40, 2]) {
      act(() => {
        useDawStore.setState({ playheadSec });
      });
    }
    expect(renders).toEqual([0, 4, 4.3, 11, 0]);
  });

  it("stays on the last stretch when playback stops at the end", () => {
    const edges = [0, 10, 22];
    useDawStore.setState({ playheadSec: 21.9 });
    const renders: Array<number | undefined> = [];
    render(
      <Probe enabled edges={edges} onRender={(value) => renders.push(value)} />,
    );
    for (const playheadSec of [22, 22.0000004, 22.05]) {
      act(() => {
        useDawStore.setState({ playheadSec });
      });
    }
    expect(renders).toEqual([10]);
  });

  it("attaches zero store subscriptions when disabled or overridden", () => {
    useDawStore.setState({ playheadSec: 15 });
    const subscribeSpy = vi.spyOn(useDawStore, "subscribe");

    const disabledView = render(
      <Probe enabled={false} onRender={() => undefined} />,
    );
    expect(disabledView.getByText("off")).toBeTruthy();
    expect(subscribeSpy).not.toHaveBeenCalled();

    const overrideView = render(
      <Probe enabled explicitQuantizedSec={34} onRender={() => undefined} />,
    );
    expect(overrideView.getByText("30")).toBeTruthy();
    expect(subscribeSpy).not.toHaveBeenCalled();
  });

  it("cleans up its subscription when toggled off and re-reads on re-enable", () => {
    useDawStore.setState({ playheadSec: 8 });
    const unsubscribe = vi.fn();
    let activeListener: Parameters<typeof useDawStore.subscribe>[0] | null =
      null;
    const subscribeSpy = vi
      .spyOn(useDawStore, "subscribe")
      .mockImplementation((listener) => {
        activeListener = listener;
        return unsubscribe;
      });

    const view = render(<Probe enabled onRender={() => undefined} />);
    expect(subscribeSpy).toHaveBeenCalledTimes(1);
    expect(activeListener).not.toBeNull();
    expect(view.getByText("0")).toBeTruthy();

    view.rerender(<Probe enabled={false} onRender={() => undefined} />);
    expect(unsubscribe).toHaveBeenCalledTimes(1);
    expect(view.getByText("off")).toBeTruthy();

    useDawStore.setState({ playheadSec: 27 });
    view.rerender(<Probe enabled onRender={() => undefined} />);
    expect(subscribeSpy).toHaveBeenCalledTimes(2);
    expect(view.getByText("20")).toBeTruthy();
  });
});
