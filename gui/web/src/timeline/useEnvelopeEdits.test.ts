import { act, renderHook } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { minimalProject, sampleTrack } from "../test/fixtures";
import type { AutomationPoint } from "../types/project";
import { useEnvelopeEdits } from "./useEnvelopeEdits";

const setEnvelope = vi.fn();
vi.mock("../api", () => ({
  setEnvelope: (...args: unknown[]) => setEnvelope(...args),
}));

const at = (...times: number[]): AutomationPoint[] =>
  times.map((time, index) => ({ id: `p${index}`, time, value: 1 }));

const project = (points: AutomationPoint[]) =>
  minimalProject({
    tracks: [sampleTrack({ id: "host" })],
    timeline_duration_sec: 60,
    envelopes: [{ track_id: "host", parameter: "volume", points }],
  });

/** Somebody else cut three seconds before every point. */
const theyCut = () =>
  act(() => useDawStore.setState({ project: project(at(7, 17, 27)) }));

const savedTimes = () =>
  (setEnvelope.mock.calls[0]?.[2] as AutomationPoint[]).map((p) => p.time);

const edits = () =>
  renderHook(() => useEnvelopeEdits("host", [], false, 0)).result;

beforeEach(() => {
  setEnvelope.mockReset().mockResolvedValue(null);
  useDawStore.getState().setLayerVisible("showLevels", true);
  useDawStore.getState().hydrate("/tmp/p.json", project(at(10, 20, 30)));
});

it("keeps a dragged point where it was put when someone cuts meanwhile", async () => {
  const lane = edits();
  act(() => {
    lane.current.onDragStart("p1");
    lane.current.onMove("p1", { timeSeconds: 21.5 });
  });
  theyCut();
  await act(async () => {
    await lane.current.onDragEnd("p1", true);
  });
  expect(savedTimes()).toEqual([7, 18.5, 27]);
});

it.each([
  ["before", 12, [10, 16, 26], [10, 10.001, 26]],
  ["after", 28, [10, 20, 24], [10, 23.999, 24]],
])(
  "stops at the next point when a cut %s it leaves less room",
  async (_side, to, points, saved) => {
    const lane = edits();
    act(() => {
      lane.current.onDragStart("p1");
      lane.current.onMove("p1", { timeSeconds: to });
    });
    act(() => useDawStore.setState({ project: project(at(...points)) }));
    await act(async () => {
      await lane.current.onDragEnd("p1", true);
    });
    expect(savedTimes()).toEqual(saved);
  },
);

it("saves nothing when a drag ends where it began", async () => {
  const lane = edits();
  act(() => {
    lane.current.onDragStart("p1");
    lane.current.onMove("p1", { timeSeconds: 20 });
  });
  theyCut();
  await act(async () => {
    await lane.current.onDragEnd("p1", true);
  });
  expect(setEnvelope).not.toHaveBeenCalled();
});

it.each([
  ["time", { timeSeconds: 20.5 }, 17.5],
  ["level", { db: -6 }, 17],
])(
  "keeps a point nudged in %s in its place when someone cuts meanwhile",
  async (_axis, change, time) => {
    const lane = edits();
    act(() => {
      lane.current.onMove("p1", change);
    });
    theyCut();
    await act(async () => {
      lane.current.onNudgeEnd("p1");
    });
    expect(savedTimes()).toEqual([7, time, 27]);
  },
);
