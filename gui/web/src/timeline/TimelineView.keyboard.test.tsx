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

function project() {
  const refClips = [
    clipRow({
      id: "ref-late",
      track_id: "reference",
      timeline_start: 30,
      timeline_end: 40,
    }),
    clipRow({
      id: "ref-early",
      track_id: "reference",
      timeline_start: 0,
      timeline_end: 10,
    }),
  ];
  const guestClip = clipRow({
    id: "guest-1",
    track_id: "guest",
    timeline_start: 0,
    timeline_end: 50,
  });
  const cut = (id: string, trackId: string, at: number) =>
    pendingEditView({
      id,
      track_id: trackId,
      track_ids: [trackId],
      timeline_start: at,
      timeline_end: at + 1,
      source_start: at,
      source_end: at + 1,
      source_start_timeline: at,
      source_end_timeline: at + 1,
      timeline_spans: [{ start: at, end: at + 1 }],
    });
  return minimalProject({
    timeline_duration_sec: 60,
    tracks: [
      sampleTrack({ id: "reference", duration_sec: 60 }),
      sampleTrack({ id: "guest", duration_sec: 60 }),
    ],
    clips: {
      tracks: { reference: refClips, guest: [guestClip] },
      clip_count: 3,
    },
    pending_edits: [
      cut("cut-b", "reference", 20),
      cut("cut-a", "reference", 5),
      cut("cut-g", "guest", 31),
    ],
  });
}

function mount() {
  clearRegisteredCommands();
  registerDawCommands();
  const initial = project();
  useDawStore.getState().hydrate(PATH, initial);
  useDawStore.setState({ stage: "edit", selection: null });
  const view = render(
    <DawProvider projectPath={PATH} initialProject={initial}>
      <Harness />
      <TimelineView />
    </DawProvider>,
  );
  const lane = (id: string) =>
    [
      ...view.container.querySelectorAll<HTMLElement>(
        `.lane-row[data-track-id="${id}"] button.clip-hit, .lane-row[data-track-id="${id}"] button.pending-hit`,
      ),
    ].sort(
      (a, b) =>
        Number.parseFloat(
          a.closest<HTMLElement>("[style*='left']")?.style.left ?? "0",
        ) -
        Number.parseFloat(
          b.closest<HTMLElement>("[style*='left']")?.style.left ?? "0",
        ),
    );
  const tabbable = (id: string) => lane(id).filter((el) => el.tabIndex === 0);
  return { view, lane, tabbable };
}

describe("TimelineView lane roving focus", () => {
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

  it("makes only the first lane's clips and suggestions tabbable when nothing is selected", () => {
    const { lane, tabbable } = mount();
    expect(lane("reference")).toHaveLength(4);
    expect(tabbable("reference")).toHaveLength(4);
    expect(tabbable("guest")).toHaveLength(0);
    for (const el of lane("guest"))
      expect(el).toHaveAttribute("tabindex", "-1");
  });

  it("lists the active lane in time order in the document, so Tab follows time", () => {
    const { view } = mount();
    const ids = [
      ...view.container.querySelectorAll<HTMLElement>(
        '.lane-row[data-track-id="reference"] button.clip-hit, .lane-row[data-track-id="reference"] button.pending-hit',
      ),
    ].map((el) => el.getAttribute("aria-label") ?? "");
    expect(ids).toEqual([
      expect.stringMatching(/^Select reference clip at 00:00\.000/),
      expect.stringMatching(/^Suggested cut.*0:05/),
      expect.stringMatching(/^Suggested cut.*0:20/),
      expect.stringMatching(/^Select reference clip at 00:30\.000/),
    ]);
  });

  it("makes the selected track's lane the active one", () => {
    const { tabbable } = mount();
    act(() => useDawStore.getState().selectTracks(["guest"], null));
    expect(tabbable("guest").length).toBeGreaterThan(0);
    expect(tabbable("reference")).toHaveLength(0);
  });

  it("moves focus down to the nearest start in the next lane and makes it active", () => {
    const { lane, tabbable } = mount();
    const lateClip = lane("reference").at(-1) as HTMLElement;
    lateClip.focus();
    fireEvent.keyDown(lateClip, { key: "ArrowDown" });
    const focused = document.activeElement as HTMLElement;
    expect(focused.closest(".lane-row")?.getAttribute("data-track-id")).toBe(
      "guest",
    );
    expect(focused.getAttribute("aria-label")).toMatch(/0:31|31/);
    expect(tabbable("guest").length).toBeGreaterThan(0);
    expect(tabbable("reference")).toHaveLength(0);
  });

  it("moves focus back up with ArrowUp", () => {
    const { lane } = mount();
    const first = lane("guest")[0] as HTMLElement;
    first.focus();
    fireEvent.keyDown(first, { key: "ArrowUp" });
    expect(
      document.activeElement
        ?.closest(".lane-row")
        ?.getAttribute("data-track-id"),
    ).toBe("reference");
  });

  it("leaves Left and Right to the playhead nudge", () => {
    const { lane } = mount();
    const first = lane("reference")[0] as HTMLElement;
    first.focus();
    const before = useDawStore.getState().playheadSec;
    fireEvent.keyDown(first, { key: "ArrowRight" });
    expect(useDawStore.getState().playheadSec).toBeGreaterThan(before);
    expect(first).toHaveFocus();
  });
});
