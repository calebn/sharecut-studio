import { act, fireEvent, render } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../commands/execute";
import { registerDawCommands } from "../commands/register";
import { useDawKeymapListener } from "../keymap/listener";
import { useDawStore } from "../state/dawStore";
import { DawProvider } from "../state/store";
import {
  clipRow,
  minimalProject,
  pendingEditView,
  sampleTrack,
} from "../test/fixtures";
import { stubResizeObserver } from "../test/resizeObserver";
import { TimelineView } from "./TimelineView";

vi.mock("../waveform/statusStore", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../waveform/statusStore")>()),
  useWaveformStatus: () => null,
  useLaneWaveformStatus: () => "idle",
}));
vi.mock("./WaveformLayer", () => ({ WaveformLayer: () => null }));

function Harness() {
  useDawKeymapListener();
  return null;
}

const PATH = "/tmp/p.json";
const ITEM = "button.clip-hit, button.pending-hit";

const cut = (
  id: string,
  trackId: string,
  spans: { start: number; end: number }[],
) =>
  pendingEditView({
    id,
    track_id: trackId,
    track_ids: [trackId],
    timeline_start: spans[0]?.start,
    timeline_end: spans.at(-1)?.end,
    timeline_spans: spans,
  });

function mount(
  trackIds: string[],
  clips: Record<string, ReturnType<typeof clipRow>[]>,
  pending: ReturnType<typeof cut>[],
) {
  clearRegisteredCommands();
  registerDawCommands();
  const initial = minimalProject({
    timeline_duration_sec: 60,
    tracks: trackIds.map((id) => sampleTrack({ id, duration_sec: 60 })),
    clips: { tracks: clips, clip_count: 3 },
    pending_edits: pending,
  });
  useDawStore.getState().hydrate(PATH, initial);
  useDawStore.setState({ stage: "edit", selection: null });
  const view = render(
    <DawProvider projectPath={PATH} initialProject={initial}>
      <Harness />
      <TimelineView />
    </DawProvider>,
  );
  const emptyLane = (id: string) => {
    const next = {
      ...initial,
      clips: {
        ...initial.clips,
        tracks: { ...initial.clips.tracks, [id]: [] },
      },
      pending_edits: initial.pending_edits.filter(
        (edit) => edit.track_id !== id,
      ),
    };
    act(() => useDawStore.getState().hydrate(PATH, next));
  };
  const lane = (id: string) => [
    ...view.container.querySelectorAll<HTMLElement>(
      `.lane-row[data-track-id="${id}"] ${ITEM.replaceAll(", ", `, .lane-row[data-track-id="${id}"] `)}`,
    ),
  ];
  return { lane, emptyLane };
}

describe("TimelineView lane focus rules", () => {
  beforeEach(() => {
    stubResizeObserver();
    Object.defineProperty(HTMLElement.prototype, "clientWidth", {
      configurable: true,
      get() {
        return 1200;
      },
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    Reflect.deleteProperty(HTMLElement.prototype, "clientWidth");
  });

  it("falls back to the first lane with items when the first lane is empty", () => {
    const { lane } = mount(
      ["empty", "guest"],
      {
        empty: [],
        guest: [
          clipRow({
            id: "g",
            track_id: "guest",
            timeline_start: 0,
            timeline_end: 10,
          }),
        ],
      },
      [],
    );
    expect(lane("guest").map((el) => el.tabIndex)).toEqual([0]);
  });

  it("moves the Tab stop to another lane when the focused lane loses its last item", () => {
    const { lane, emptyLane } = mount(
      ["reference", "guest"],
      {
        reference: [
          clipRow({
            id: "r",
            track_id: "reference",
            timeline_start: 0,
            timeline_end: 10,
          }),
        ],
        guest: [
          clipRow({
            id: "g",
            track_id: "guest",
            timeline_start: 0,
            timeline_end: 10,
          }),
        ],
      },
      [],
    );
    const guest = lane("guest")[0] as HTMLElement;
    act(() => guest.focus());
    expect(lane("guest").map((el) => el.tabIndex)).toEqual([0]);
    expect(lane("reference").map((el) => el.tabIndex)).toEqual([-1]);
    emptyLane("guest");
    expect(lane("guest")).toEqual([]);
    expect(lane("reference").map((el) => el.tabIndex)).toEqual([0]);
  });

  it("keeps a multi-span suggestion in time order, one Tab stop per span", () => {
    const { lane } = mount(
      ["reference"],
      {
        reference: [
          clipRow({
            id: "a",
            track_id: "reference",
            timeline_start: 0,
            timeline_end: 1,
          }),
          clipRow({
            id: "b",
            track_id: "reference",
            timeline_start: 30,
            timeline_end: 40,
          }),
        ],
      },
      [
        cut("split", "reference", [
          { start: 2, end: 3 },
          { start: 35, end: 36 },
        ]),
      ],
    );
    expect(lane("reference").map((el) => el.dataset.laneStart)).toEqual([
      "0",
      "2",
      "30",
      "35",
    ]);
  });

  it("lands on the covering item going down and returns going up", () => {
    const { lane } = mount(
      ["reference", "guest"],
      {
        reference: [
          clipRow({
            id: "r",
            track_id: "reference",
            timeline_start: 0,
            timeline_end: 60,
          }),
        ],
        guest: [
          clipRow({
            id: "g",
            track_id: "guest",
            timeline_start: 0,
            timeline_end: 60,
          }),
        ],
      },
      [
        cut("r15", "reference", [{ start: 15, end: 15.4 }]),
        cut("g30", "guest", [{ start: 30, end: 30.4 }]),
      ],
    );
    const origin = lane("reference")[1] as HTMLElement;
    origin.focus();
    fireEvent.keyDown(origin, { key: "ArrowDown" });
    expect(document.activeElement).toBe(lane("guest")[0]);
    fireEvent.keyDown(document.activeElement as HTMLElement, {
      key: "ArrowUp",
    });
    expect(document.activeElement).toBe(origin);
  });

  it("gives clips and suggestions a description that names the lane keys", () => {
    const { lane } = mount(
      ["reference"],
      {
        reference: [
          clipRow({
            id: "r",
            track_id: "reference",
            timeline_start: 0,
            timeline_end: 60,
          }),
        ],
      },
      [cut("r15", "reference", [{ start: 15, end: 15.4 }])],
    );
    for (const el of lane("reference"))
      expect(el.getAttribute("aria-description")).toMatch(/\].*Up or Down/);
  });
});
