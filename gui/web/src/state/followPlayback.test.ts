import { beforeEach, expect, it } from "vitest";
import { useDawStore } from "./dawStore";

const clip = (id: string, s: number, e: number, t: number) => ({
  id,
  track_id: "a",
  source_id: null,
  source_start: s,
  source_end: e,
  timeline_start: t,
  timeline_end: t + e - s,
  fade_in_ms: 0,
  fade_out_ms: 0,
  join_in_mode: "fade",
  mute_regions: [],
  recording_key: null,
  source_duration_sec: 600,
});
const project = (clips: unknown[], dur: number) =>
  ({
    meta: { name: "x" },
    tracks: [{ id: "a", role: "dialogue", speaker: "A" }],
    clips: { tracks: { a: clips } },
    timeline_duration_sec: dur,
    chapters: [],
    transcript: { utterances: [] },
    history: { head_id: 1 },
    comments: [],
    render_status: { proxy_hashes: {} },
    effects_by_track: {},
    envelopes: [],
  }) as never;
const whole = project([clip("c", 0, 600, 0)], 600);
const cut = project([clip("c", 0, 20, 0), clip("d", 50, 600, 20)], 570);

beforeEach(() => useDawStore.setState(useDawStore.getInitialState(), true));

it("a guest playing one passage still stops at its end after a cut before it", () => {
  useDawStore
    .getState()
    .hydrate("share:tok", whole, "comment", ["view", "play"]);
  useDawStore.getState().beginAudition({ playheadSec: 100, untilSec: 110 });
  useDawStore.getState().setProject(cut);
  const s = useDawStore.getState();
  expect(s.playheadSec).toBe(70);
  expect(s.playUntilSec).toBe(80);
  expect(s.playStartSec).toBe(70);
});
it("and after the cut is undone", () => {
  useDawStore.getState().hydrate("share:tok", cut, "comment", ["view", "play"]);
  useDawStore.getState().beginAudition({ playheadSec: 70, untilSec: 80 });
  useDawStore.getState().setProject(whole);
  const s = useDawStore.getState();
  expect(s.playheadSec).toBe(100);
  expect(s.playUntilSec).toBe(110);
});
it("Stop returns a guest to the words they started from", () => {
  useDawStore
    .getState()
    .hydrate("share:tok", whole, "comment", ["view", "play"]);
  useDawStore.getState().setPlayheadSec(100);
  useDawStore.getState().setIsPlaying(true);
  useDawStore.getState().setProject(cut);
  useDawStore.getState().stopPlayback();
  expect(useDawStore.getState().playheadSec).toBe(70);
});

it("a passage that was cut away under the listener ends there", () => {
  const { hydrate, beginAudition, setProject } = useDawStore.getState();
  hydrate("share:tok", whole, "comment", ["view", "play"]);
  beginAudition({ playheadSec: 25, untilSec: 40 });
  setProject(cut);
  const s = useDawStore.getState();
  expect(s.playUntilSec).toBeCloseTo(s.playheadSec, 2);
});

it("a passage that ends at a join keeps its end when what follows moves away", () => {
  const { hydrate, beginAudition, setProject } = useDawStore.getState();
  hydrate("share:tok", cut, "comment", ["view", "play"]);
  beginAudition({ playheadSec: 10, untilSec: 20 });
  setProject(whole);
  expect(useDawStore.getState().playUntilSec).toBeCloseTo(20, 6);
  expect(useDawStore.getState().playheadSec).toBe(10);
});
