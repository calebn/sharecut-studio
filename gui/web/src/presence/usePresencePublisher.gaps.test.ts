import { renderHook } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it } from "vitest";
import { bindPlaybackClock } from "../audio/playbackClock";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { setPresenceCursorSink } from "./followSync";
import { usePresencePublisher } from "./usePresencePublisher";

describe("usePresencePublisher held rate", () => {
  beforeEach(() => {
    useDawStore.getState().hydrate("/tmp/ep.project.json", minimalProject());
  });
  afterEach(() => {
    setPresenceCursorSink(null);
    useDawStore.setState({ chosenPlaybackRate: 1, playbackRate: 1 });
    localStorage.clear();
  });

  it.each([
    [8, 4],
    [0.1, 0.5],
    [3, 3],
  ])("publishes a held rate of %s as %s", (chosen, published) => {
    const release = bindPlaybackClock(() => 7.5);
    useDawStore.setState({
      followingClientId: null,
      isPlaying: true,
      playheadSec: 7,
      playbackRate: 0,
      chosenPlaybackRate: chosen as 1,
    });
    const sent: Record<string, unknown>[] = [];
    const { unmount } = renderHook(() =>
      usePresencePublisher((f) => sent.push(f), "Host"),
    );
    try {
      const transports = sent.flatMap((f) => {
        const t = (f.meta as { transport?: unknown }).transport;
        return t ? [t as Record<string, unknown>] : [];
      });
      expect(transports.length).toBeGreaterThan(0);
      for (const t of transports)
        expect(t).toEqual({
          playing: false,
          playhead_sec: 7.5,
          rate: published,
        });
    } finally {
      unmount();
      release();
    }
  });

  it("falls back to rate 1 when the chosen rate cannot be published", () => {
    useDawStore.setState({
      followingClientId: null,
      isPlaying: true,
      playheadSec: 7,
      playbackRate: 0,
      chosenPlaybackRate: Number.NaN as 1,
    });
    const sent: Record<string, unknown>[] = [];
    const { unmount } = renderHook(() =>
      usePresencePublisher((f) => sent.push(f), "Host"),
    );
    try {
      const transports = sent.flatMap((f) => {
        const t = (f.meta as { transport?: unknown }).transport;
        return t ? [t as Record<string, unknown>] : [];
      });
      expect(transports.length).toBeGreaterThan(0);
      for (const t of transports) expect(t).toMatchObject({ rate: 1 });
    } finally {
      unmount();
    }
  });
});
