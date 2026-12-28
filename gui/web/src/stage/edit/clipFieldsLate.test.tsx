/** The clip's number fields, open or dragged while something else changes. */
import { act, fireEvent, render, screen } from "@testing-library/react";
import { beforeEach, expect, it, vi } from "vitest";
import { setClipFade } from "../../api";
import { executePointerCommand } from "../../commands/pointer";
import { saveClipEdge } from "../../edit/clipEdgeSave";
import { useDawStore } from "../../state/dawStore";
import {
  editBoundaries,
  minimalProject,
  sampleTrack,
} from "../../test/fixtures";
import type { ClipRow } from "../../types/project";
import { SectionsBody } from "./SectionsBody";

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  setClipFade: vi.fn(async () => ({ queued: false, undo: null })),
}));
vi.mock("../../edit/clipEdgeSave", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../edit/clipEdgeSave")>()),
  saveClipEdge: vi.fn(async () => ({ undo: null })),
}));
vi.mock("../../commands/pointer", () => ({
  executePointerCommand: vi.fn(async () => ({ status: "ok" })),
}));

const MOVED = "That clip changed while you were moving it. Try again.";
const row = (id: string, from: number, to: number, at: number): ClipRow => ({
  id,
  track_id: "host",
  source_start: from,
  source_end: to,
  timeline_start: at,
  timeline_end: at + to - from,
  fade_in_ms: 10,
  fade_out_ms: 20,
  join_in_mode: "fade",
  source_id: null,
  source_duration_sec: 100,
  recording_key: null,
});
const mine = row("b", 20, 40, 20);
const shown = [row("a", 0, 20, 0), mine];
/** Ten seconds before the clip are cut, so it plays ten seconds sooner. */
const cutBefore = [row("a", 0, 10, 0), row("b", 20, 40, 10)];

const project = (clips: ClipRow[], label = "Mira") =>
  minimalProject({
    tracks: [sampleTrack({ id: "host", speaker: "Mira", label })],
    clips: { tracks: { host: clips }, clip_count: clips.length },
    edit_boundaries: editBoundaries(clips),
  });
const land = (clips: ClipRow[], label?: string) =>
  act(async () => {
    useDawStore.setState({ project: project(clips, label) });
  });
const field = (name: string) => screen.getByRole("spinbutton", { name });
const openField = async (name: string) => {
  await act(async () => {
    fireEvent.keyDown(field(name), { key: "Enter" });
  });
  return screen.getByRole("textbox", { name });
};
const enter = (input: HTMLElement) =>
  act(async () => {
    fireEvent.keyDown(input, { key: "Enter" });
  });

beforeEach(() => {
  vi.mocked(setClipFade).mockClear();
  vi.mocked(saveClipEdge).mockClear();
  vi.mocked(executePointerCommand).mockClear();
  useDawStore.getState().hydrate("/tmp/ep.json", project(shown));
  useDawStore.setState({
    selection: { kind: "clip", id: "b", trackId: "host" },
    timelineDragging: false,
    joinMutationInFlight: false,
    statusAnnouncement: "",
  });
  render(<SectionsBody withRange={false} />);
});

it.each(["leaving", "Enter"])(
  "a field that was only opened keeps someone else's value on %s",
  async (how) => {
    const input = await openField("Fade in");
    await land([shown[0] as ClipRow, { ...mine, fade_in_ms: 300 }]);
    if (how === "Enter") await enter(input);
    else await act(async () => fireEvent.blur(input));
    expect(setClipFade).not.toHaveBeenCalled();
    expect(field("Fade in")).toHaveAttribute("aria-valuenow", "300");
  },
);

it.each([
  ["Start", "22"],
  ["End", "28"],
  ["End", "38"],
])(
  "a typed %s of %s is not saved when the clip moved meanwhile, and says so",
  async (name, text) => {
    const input = await openField(name);
    fireEvent.change(input, { target: { value: text } });
    await land(cutBefore);
    await enter(input);
    expect(executePointerCommand).not.toHaveBeenCalled();
    expect(saveClipEdge).not.toHaveBeenCalled();
    expect(useDawStore.getState().statusAnnouncement).toBe(MOVED);
  },
);

it("a typed End is saved when something else changed", async () => {
  const input = await openField("End");
  fireEvent.change(input, { target: { value: "38" } });
  await land(shown, "Renamed");
  await enter(input);
  expect(vi.mocked(saveClipEdge).mock.calls[0]?.[2]).toMatchObject({
    edge: "out",
    sourceSec: 38,
  });
});

const drag = (name: string) => {
  fireEvent.pointerDown(field(name), { clientX: 100, pointerId: 1, button: 0 });
  fireEvent.pointerMove(field(name), { clientX: 110, pointerId: 1 });
  fireEvent.pointerMove(field(name), { clientX: 150, pointerId: 1 });
};
const release = (name: string) =>
  act(async () => {
    fireEvent.pointerUp(field(name), { pointerId: 1 });
  });

it("a drag on Start goes on when something else changed", async () => {
  drag("Start");
  await land(shown, "Renamed");
  await release("Start");
  expect(executePointerCommand).toHaveBeenCalledExactlyOnceWith(
    "edit.moveClips",
    expect.objectContaining({
      clips: [{ clip_id: "b", track_id: "host", timeline_start: 20.4 }],
    }),
  );
  expect(useDawStore.getState().statusAnnouncement).toBe("");
});

it("a drag on Start goes on when only the clip's fade changed", async () => {
  drag("Start");
  await land([shown[0] as ClipRow, { ...mine, fade_in_ms: 300 }]);
  await release("Start");
  expect(executePointerCommand).toHaveBeenCalledOnce();
});

it.each(["Start", "End"])(
  "a drag on %s ends with one message when the clip itself moved",
  async (name) => {
    const said = vi.spyOn(useDawStore.getState(), "announceStatus");
    drag(name);
    await land(cutBefore);
    fireEvent.pointerMove(field(name), { clientX: 160, pointerId: 1 });
    await release(name);
    expect(said).toHaveBeenCalledExactlyOnceWith(MOVED, { tone: "error" });
    expect(executePointerCommand).not.toHaveBeenCalled();
    expect(saveClipEdge).not.toHaveBeenCalled();
    said.mockRestore();
  },
);

it.each([
  ["another clip", { kind: "clip", id: "a", trackId: "host" }],
  ["a track", { kind: "track", trackId: "host" }],
] as const)(
  "a typed End is saved on its own clip when %s is picked",
  async (_name, selection) => {
    const input = await openField("End");
    fireEvent.change(input, { target: { value: "38" } });
    await act(async () => {
      useDawStore.getState().setSelection(selection, null);
    });
    if (input.isConnected) await act(async () => fireEvent.blur(input));
    expect(saveClipEdge).toHaveBeenCalledOnce();
    const [, saved, edit] = vi.mocked(saveClipEdge).mock.calls[0] ?? [];
    expect(saved?.id).toBe("b");
    expect(edit).toMatchObject({ edge: "out", sourceSec: 38 });
  },
);

it("an opened field saves nothing when another clip is picked", async () => {
  await openField("End");
  await act(async () => {
    useDawStore
      .getState()
      .setSelection({ kind: "clip", id: "a", trackId: "host" }, null);
  });
  expect(saveClipEdge).not.toHaveBeenCalled();
  expect(field("End")).toHaveAttribute("aria-valuenow", "20");
});

it("says it when that save fails, and not on the clip shown now", async () => {
  vi.mocked(saveClipEdge).mockRejectedValueOnce(new Error("Trim refused"));
  const input = await openField("End");
  fireEvent.change(input, { target: { value: "38" } });
  await act(async () => {
    useDawStore
      .getState()
      .setSelection({ kind: "clip", id: "a", trackId: "host" }, null);
  });
  expect(useDawStore.getState().statusAnnouncement).toBe("Trim refused");
  expect(screen.queryByText("Trim refused")).toBeNull();
});

it("a failed save of the clip left behind keeps the shown clip's error", async () => {
  const fail: Array<(why: Error) => void> = [];
  vi.mocked(saveClipEdge).mockImplementation(
    () => new Promise((_, reject) => fail.push(reject)),
  );
  const type = async (value: string) => {
    const input = await openField("End");
    fireEvent.change(input, { target: { value } });
    return input;
  };
  await type("38");
  await act(async () => {
    useDawStore
      .getState()
      .setSelection({ kind: "clip", id: "a", trackId: "host" }, null);
  });
  await enter(await type("18"));
  await act(async () => fail[1]?.(new Error("Second refused")));
  await act(async () => fail[0]?.(new Error("First refused")));
  vi.mocked(saveClipEdge).mockImplementation(async () => ({ undo: null }));
  expect(screen.getByText("Second refused")).toBeInTheDocument();
  expect(screen.queryByText("First refused")).toBeNull();
  expect(useDawStore.getState().statusAnnouncement).toBe("First refused");
});

it.each(["Start", "Fade in"])(
  "a typed %s is not saved in a duplicate opened over it",
  async (name) => {
    const input = await openField(name);
    fireEvent.change(input, { target: { value: "35" } });
    await act(async () => {
      useDawStore.getState().hydrate("/tmp/copy.json", project(shown));
    });
    expect(input).not.toBeInTheDocument();
    expect(setClipFade).not.toHaveBeenCalled();
    expect(executePointerCommand).not.toHaveBeenCalled();
  },
);
