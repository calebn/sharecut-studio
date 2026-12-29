import { beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../api";
import { _resetClipboardForTests, getClipboard } from "../edit/clipboard";
import { makeRangeTarget } from "../edit/rangeSelection";
import { useDawStore } from "../state/dawStore";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import type { ClipRow, Selection } from "../types/project";
import { clearRegisteredCommands, execute } from "./execute";
import { registerDawCommands } from "./register";

vi.mock("../api", async (original) => ({
  ...(await original<typeof import("../api")>()),
  rippleDeleteClips: vi.fn(async () => ({
    undo: null,
    droppedChapterTitles: [],
  })),
  pasteSegment: vi.fn(async () => null),
}));

const row = (
  id: string,
  track: string,
  start: number,
  end: number,
  more: Partial<ClipRow> = {},
) =>
  clipRow({
    id,
    track_id: track,
    source_start: start,
    source_end: end,
    timeline_start: start,
    timeline_end: end,
    ...more,
  });
const project = (host: ClipRow[]) =>
  minimalProject({
    timeline_duration_sec: 12,
    tracks: [sampleTrack({ id: "host" }), sampleTrack({ id: "guest" })],
    clips: {
      tracks: { host, guest: [row("g1", "guest", 0, 12)] },
      clip_count: host.length + 1,
    },
  });
const THREE = [
  row("c1", "host", 0, 4),
  row("c2", "host", 4, 8),
  row("c3", "host", 8, 12),
];
const pick = (selection: Selection, host = THREE) =>
  useDawStore.setState({ project: project(host), selection });
const copied = () =>
  getClipboard()?.extracts.map((e) => [
    e.track_id,
    e.source_start,
    e.source_end,
    e.relative_timeline_start,
  ]);

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  _resetClipboardForTests();
  vi.mocked(api.rippleDeleteClips).mockClear();
  useDawStore.setState({
    projectPath: "/tmp/ep",
    guestMode: null,
    shareCapabilities: null,
    stage: "edit",
  });
});

describe("Copy and Cut", () => {
  it("copies a time range on its tracks", async () => {
    pick({
      kind: "range",
      target: makeRangeTarget(
        project(THREE),
        [{ start: 2, end: 5 }],
        ["host", "guest"],
      )!,
    });
    expect(await execute("edit.copy")).toEqual({ status: "ok" });
    expect(copied()).toEqual([
      ["host", 2, 4, 0],
      ["host", 4, 5, 2],
      ["guest", 2, 5, 0],
    ]);
  });

  it("copies no range whose audio changed since, as Cut does", async () => {
    const target = makeRangeTarget(
      project(THREE),
      [{ start: 2, end: 5 }],
      ["host"],
    )!;
    pick({ kind: "range", target }, [
      { ...THREE[0]!, source_start: 20, source_end: 24 },
      ...THREE.slice(1),
    ]);
    expect(await execute("edit.copy")).toMatchObject({
      status: "disabled",
      reason: expect.stringContaining("Select the range again"),
    });
    expect(getClipboard()).toBeNull();
  });

  it("pastes music clips over the show only where nothing lies between them", async () => {
    const beds = [
      row("m1", "bed", 0, 2),
      row("m2", "bed", 5, 7),
      row("m3", "bed", 10, 12),
    ];
    const show = minimalProject({
      timeline_duration_sec: 60,
      tracks: [sampleTrack({ id: "bed", role: "music" })],
      clips: { tracks: { bed: beds }, clip_count: 3 },
    });
    useDawStore.setState({
      project: show,
      selection: { kind: "clip", id: "m1", trackId: "bed", ids: ["m1", "m3"] },
    });
    await execute("edit.copy");
    expect(await execute("edit.paste", { atTime: 1 })).toMatchObject({
      status: "disabled",
      reason: expect.stringContaining("would be replaced"),
    });
    expect(api.pasteSegment).not.toHaveBeenCalled();
    expect(await execute("edit.paste", { atTime: 30 })).toEqual({
      status: "ok",
    });
    expect(api.pasteSegment).toHaveBeenCalledOnce();
  });

  it("copies the selected clips alone, as far apart as they are", async () => {
    pick({ kind: "clip", id: "c3", trackId: "host", ids: ["c1", "c3"] });
    await execute("edit.copy");
    expect(copied()).toEqual([
      ["host", 0, 4, 0],
      ["host", 8, 12, 8],
    ]);
  });

  it("cuts every selected clip", async () => {
    pick({ kind: "clip", id: "c1", trackId: "host", ids: ["c1", "c2"] });
    await execute("edit.cut");
    expect(vi.mocked(api.rippleDeleteClips).mock.calls[0]?.[1]).toEqual([
      "c1",
      "c2",
    ]);
    expect(copied()).toHaveLength(2);
  });

  it.each([
    [
      ["c1", "c2"],
      [["crossfade"], 100],
    ],
    [["c2"], [["fade"], 0]],
  ])("of %j keeps a crossfade only with both its clips", async (ids, want) => {
    const host = [
      row("c1", "host", 0, 4, { fade_out_ms: 100 }),
      row("c2", "host", 3.9, 8, {
        fade_in_ms: 100,
        join_in_mode: "crossfade",
      }),
    ];
    pick({ kind: "clip", id: "c2", trackId: "host", ids }, host);
    await execute("edit.copy");
    const last = getClipboard()?.extracts.at(-1);
    expect(getClipboard()?.extracts).toHaveLength(ids.length);
    expect([[last?.join_in_mode], last?.fade_in_ms]).toEqual(want);
  });
});
