import { act, renderHook } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import type { ClipRow } from "../types/project";
import { useTimelineClipMove } from "./useTimelineClipMove";

const runPointerCommand = vi.fn();
vi.mock("../commands/pointer", () => ({
  runPointerCommand: (...args: unknown[]) => runPointerCommand(...args),
}));

function makeSpyClip(id: string, start: number, onRead?: () => void): ClipRow {
  const base = clipRow({
    id,
    track_id: "host",
    source_start: 0,
    source_end: 2,
    timeline_start: start,
    timeline_end: start + 2,
  });
  if (!onRead) return base;
  return {
    ...base,
    get timeline_start() {
      onRead();
      return start;
    },
  };
}

describe("useTimelineClipMove", () => {
  beforeEach(() => {
    runPointerCommand.mockReset();
    useDawStore.getState().hydrate(
      "/tmp/move/ep.sharecut",
      minimalProject({
        tracks: [sampleTrack({ id: "host" })],
      }),
    );
    useDawStore.setState({
      snapEnabled: true,
      playheadSec: 50,
      selection: { kind: "clip", id: "c1", trackId: "host" },
    });
  });

  it("computes clip snap ticks once per drag gesture across repeated pointermove previews", () => {
    let otherReads = 0;
    const moving = makeSpyClip("c1", 0);
    const other = makeSpyClip("c2", 10, () => {
      otherReads += 1;
    });
    const tracks = [sampleTrack({ id: "host" })];
    const clipTracks = { host: [moving, other] };
    document.elementFromPoint = () => null;

    const { result } = renderHook(() =>
      useTimelineClipMove({
        projectTracks: tracks,
        projectClipTracks: clipTracks,
        zoomPxPerSec: 100,
      }),
    );

    act(() => {
      expect(result.current.startBody("c1", false)).toBe(true);
    });
    // Reset after initial laneMovePreviewsByTrack / mount bookkeeping.
    otherReads = 0;

    act(() => {
      result.current.previewMove("c1", {
        deltaSec: 7.95,
        clientX: 100,
        clientY: 10,
        extraTicks: [],
        altKey: false,
      });
    });
    const readsAfterFirstMove = otherReads;
    expect(readsAfterFirstMove).toBeGreaterThan(0);
    expect(result.current.lanePreviewsByTrack.host?.previewStartById.c1).toBe(
      8,
    );

    // 59 more pointermove frames must reuse cached clip snap ticks without scanning `other`.
    for (let i = 1; i < 60; i++) {
      act(() => {
        result.current.previewMove("c1", {
          deltaSec: 7.95 + i * 0.0001,
          clientX: 100 + i,
          clientY: 10,
          extraTicks: [],
          altKey: false,
        });
      });
    }
    expect(otherReads).toBe(readsAfterFirstMove);

    // Dynamic mid-drag playheadSec changes still snap without recomputing clip ticks.
    act(() => {
      useDawStore.setState({ playheadSec: 4.5 });
      result.current.previewMove("c1", {
        deltaSec: 4.46,
        clientX: 200,
        clientY: 10,
        extraTicks: [],
        altKey: false,
      });
    });
    expect(otherReads).toBe(readsAfterFirstMove);
    expect(
      result.current.lanePreviewsByTrack.host?.previewStartById.c1,
    ).toBeCloseTo(4.5, 5);

    act(() => {
      result.current.commitMove("c1", {
        deltaSec: 4.46,
        clientX: 200,
        clientY: 10,
        extraTicks: [],
        altKey: false,
      });
      result.current.endBody("c1");
    });
    expect(runPointerCommand).toHaveBeenCalledTimes(1);
    expect(otherReads).toBe(readsAfterFirstMove);

    // A new drag recomputes ticks cleanly.
    act(() => {
      expect(result.current.startBody("c1", false)).toBe(true);
      result.current.previewMove("c1", {
        deltaSec: 7.95,
        clientX: 100,
        clientY: 10,
        extraTicks: [],
        altKey: false,
      });
    });
    expect(otherReads).toBeGreaterThan(readsAfterFirstMove);
  });
});
