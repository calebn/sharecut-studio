import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  auditionBoundary,
  fetchBoundaryAudio,
  loadBoundaryContext,
  setClipJoin,
} from "../../api";
import { rollSeam } from "../../commands/seamCommands";
import { useDawStore } from "../../state/dawStore";
import { inspectKeyOf } from "../../state/selection";
import {
  appliedEditRecord,
  clipRow,
  editBoundaries,
  minimalProject,
  sampleTrack,
} from "../../test/fixtures";
import type { ClipRow, Selection } from "../../types/project";
import { BUSY_REASON } from "../../ui/disabledReason";
import { SectionsBody } from "./SectionsBody";

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  setClipJoin: vi.fn(async () => undefined),
  loadBoundaryContext: vi.fn(),
  auditionBoundary: vi.fn(),
  fetchBoundaryAudio: vi.fn(),
}));
vi.mock("../../commands/seamCommands", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../commands/seamCommands")>()),
  rollSeam: vi.fn(async () => ({ status: "done" }) as const),
}));
const hearAcross = vi.hoisted(() => vi.fn());
vi.mock("../../utils/playRange", () => ({ playTimelineRange: hearAcross }));

const left: ClipRow = clipRow({
  id: "c1",
  track_id: "host",
  source_start: 1,
  source_end: 3,
  timeline_start: 0,
  timeline_end: 2,
  fade_out_ms: 100,
});

function right(overrides: Partial<ClipRow> = {}): ClipRow {
  return clipRow({
    id: "c2",
    track_id: "host",
    source_start: 5,
    source_end: 7,
    timeline_start: 2,
    timeline_end: 4,
    fade_in_ms: 100,
    join_left_clip_id: "c1",
    ...overrides,
  });
}

const SEAM: Selection = { kind: "seam", id: "eb:c1:c2", trackId: "host" };

function open(
  second: ClipRow = right(),
  withCut = true,
  first: ClipRow = left,
) {
  const lane = [first, second];
  useDawStore.getState().hydrate(
    "/tmp/ep.json",
    minimalProject({
      tracks: [sampleTrack({ id: "host", speaker: "Mira" })],
      clips: { tracks: { host: lane }, clip_count: 2 },
      applied_edits: {
        count: withCut ? 1 : 0,
        records: withCut
          ? [
              appliedEditRecord({
                track_ids: ["host"],
                source_start: 3,
                source_end: 5,
                reason: "filler",
                applied_at: new Date(Date.now() - 3 * 60_000).toISOString(),
                restore: { state: "ready" },
              }),
            ]
          : [],
      },
      edit_boundaries: editBoundaries(lane),
    }),
  );
  useDawStore.setState({
    selection: SEAM,
    inspectorKey: inspectKeyOf(SEAM),
    joinMutationInFlight: false,
    isPlaying: false,
    joinDraft: null,
  });
  return render(<SectionsBody withRange={false} />);
}

const field = () => screen.getByRole("spinbutton", { name: "Length" });

const typeLength = async (text: string) => {
  await act(async () => {
    fireEvent.keyDown(field(), { key: "Enter" });
  });
  const input = screen.getByRole("textbox", { name: "Length" });
  fireEvent.change(input, { target: { value: text } });
  await act(async () => {
    fireEvent.keyDown(input, { key: "Enter" });
  });
};

const drag = (pixels: number) => {
  fireEvent.pointerDown(field(), { clientX: 100, pointerId: 1, button: 0 });
  fireEvent.pointerMove(field(), { clientX: 110, pointerId: 1 });
  fireEvent.pointerMove(field(), { clientX: 110 + pixels, pointerId: 1 });
};

beforeEach(() => {
  vi.mocked(rollSeam).mockReset().mockResolvedValue({ status: "done" });
  vi.mocked(setClipJoin).mockReset().mockResolvedValue(undefined);
  hearAcross.mockClear();
});

describe("seam sheet", () => {
  it("names the cut and who applied it", () => {
    open();
    expect(screen.getByText(/2\.0 s cut · filler/)).toBeTruthy();
    expect(screen.getByText(/applied 3 min ago/)).toBeTruthy();
  });

  it("says nothing was applied on a split", () => {
    open(right({ source_start: 3, source_end: 5 }), false);
    expect(screen.getByText(/Split at/)).toBeTruthy();
    expect(screen.queryByText(/applied/)).toBeNull();
  });

  it("hides the length for a hard edge", () => {
    open(right({ join_in_mode: "cut" }));
    expect(screen.queryByRole("spinbutton", { name: "Length" })).toBeNull();
  });

  it("offers a fade length from zero up to what the clips leave, past 500 ms", () => {
    open(right({ join_in_mode: "fade" }));
    expect(field()).toHaveAttribute("aria-valuemin", "0");
    expect(field()).toHaveAttribute("aria-valuemax", "2000");
  });

  it("commits an 800 ms fade length the clips have room for", async () => {
    open(right({ join_in_mode: "fade" }));
    await typeLength("800");
    expect(setClipJoin).toHaveBeenCalledWith(
      "/tmp/ep.json",
      "c1",
      "c2",
      "fade",
      800,
    );
  });

  it("starts a crossfade at 1 ms", () => {
    open(right({ join_in_mode: "crossfade", join_crossfade_ms: 50 }));
    expect(field()).toHaveAttribute("aria-valuemin", "1");
  });

  it("passes the saved crossfade length to joinRenderNote when rendering plays smaller", () => {
    open(
      right({
        fade_in_ms: 25,
        join_in_mode: "crossfade",
        join_render_mode: "crossfade",
        join_crossfade_ms: 20,
      }),
      true,
      { ...left, fade_out_ms: 25 },
    );
    expect(
      screen.getByText(
        "Renders as a 20 ms crossfade overlap: the 25 ms you set plays as 20 ms because the overlap moves in 10 ms steps.",
      ),
    ).toBeTruthy();
  });

  it("commits a typed length once, with the seam's join mode", async () => {
    open(right({ join_in_mode: "fade" }));
    await typeLength("120");
    expect(setClipJoin).toHaveBeenCalledTimes(1);
    expect(setClipJoin).toHaveBeenCalledWith(
      "/tmp/ep.json",
      "c1",
      "c2",
      "fade",
      120,
    );
  });

  it("shows a draft overlap while a crossfade length is dragged, and commits on release", async () => {
    open(right({ join_in_mode: "crossfade", join_crossfade_ms: 50 }));
    drag(20);
    expect(useDawStore.getState().joinDraft?.id).toBe("c2");
    expect(setClipJoin).not.toHaveBeenCalled();
    await act(async () => {
      fireEvent.pointerUp(field(), { clientX: 130, pointerId: 1 });
    });
    expect(setClipJoin).toHaveBeenCalledTimes(1);
    expect(useDawStore.getState().joinDraft).toBeNull();
  });

  it("replays across the seam once after a successful commit", async () => {
    open(right({ join_in_mode: "fade" }));
    await typeLength("120");
    expect(hearAcross).toHaveBeenCalledTimes(1);
  });

  it("does not replay after a failed commit", async () => {
    vi.mocked(setClipJoin).mockRejectedValueOnce(new Error("nope"));
    open(right({ join_in_mode: "fade" }));
    await typeLength("120");
    expect(hearAcross).not.toHaveBeenCalled();
    expect(screen.getByText("nope")).toBeTruthy();
  });

  it("does not replay while the transport is playing", async () => {
    open(right({ join_in_mode: "fade" }));
    useDawStore.setState({ isPlaying: true });
    await typeLength("120");
    expect(setClipJoin).toHaveBeenCalledTimes(1);
    expect(hearAcross).not.toHaveBeenCalled();
  });

  it("does not replay once the sheet has closed", async () => {
    open(right({ join_in_mode: "fade" }));
    useDawStore.setState({ inspectorKey: null });
    await typeLength("120");
    expect(hearAcross).not.toHaveBeenCalled();
  });

  it("says the seam is gone when its pair no longer exists", () => {
    open();
    act(() => {
      useDawStore.setState({
        selection: { kind: "seam", id: "eb:c1:zz", trackId: "host" },
      });
    });
    expect(screen.getByText("Seam not found")).toBeTruthy();
  });
});

const rolled = (leftEnd: number) => {
  const l = clipRow({
    id: "c1",
    track_id: "host",
    source_id: "long",
    source_start: 6,
    source_end: leftEnd,
    source_duration_sec: 30,
    timeline_start: 0,
    timeline_end: leftEnd - 6,
  });
  const r = clipRow({
    id: "c2",
    track_id: "host",
    source_id: "long",
    source_start: leftEnd,
    source_end: 14,
    source_duration_sec: 30,
    timeline_start: leftEnd - 6,
    timeline_end: leftEnd - 6 + (14 - leftEnd),
    join_left_clip_id: "c1",
  });
  return [l, r];
};

function projectOf(lane: ClipRow[]) {
  return minimalProject({
    tracks: [sampleTrack({ id: "host", speaker: "Mira" })],
    clips: { tracks: { host: lane }, clip_count: lane.length },
    edit_boundaries: editBoundaries(lane),
  });
}

function openRolled(leftEnd = 10) {
  useDawStore.getState().hydrate("/tmp/ep.json", projectOf(rolled(leftEnd)));
  useDawStore.setState({
    selection: SEAM,
    inspectorKey: inspectKeyOf(SEAM),
    joinMutationInFlight: false,
    isPlaying: false,
    joinDraft: null,
    guestMode: null,
    shareCapabilities: null,
  });
  return render(<SectionsBody withRange={false} />);
}

const offset = () => screen.getByRole("spinbutton", { name: "Offset" });

const pointerDrag = (pixels: number, modifiers = {}) => {
  fireEvent.pointerDown(offset(), { clientX: 100, pointerId: 1, button: 0 });
  fireEvent.pointerMove(offset(), { clientX: 110, pointerId: 1 });
  fireEvent.pointerMove(offset(), {
    clientX: 110 + pixels,
    pointerId: 1,
    ...modifiers,
  });
};

const release = async (x: number) => {
  await act(async () => {
    fireEvent.pointerUp(offset(), { clientX: x, pointerId: 1 });
  });
};

const typeOffset = async (text: string) => {
  await act(async () => {
    fireEvent.keyDown(offset(), { key: "Enter" });
  });
  const input = screen.getByRole("textbox", { name: "Offset" });
  fireEvent.change(input, { target: { value: text } });
  await act(async () => {
    fireEvent.keyDown(input, { key: "Enter" });
  });
};

const moveStoreTo = (leftEnd: number) =>
  act(() => {
    useDawStore.setState({ project: projectOf(rolled(leftEnd)) });
  });

describe("seam sheet Offset", () => {
  it("opens at zero with the legal range around it, in ms to one decimal", () => {
    openRolled();
    expect(offset()).toHaveAttribute("aria-valuenow", "0");
    expect(offset()).toHaveAttribute("aria-valuemin", "-3950");
    expect(offset()).toHaveAttribute("aria-valuemax", "3950");
    expect(offset()).toHaveTextContent("0.0ms");
  });

  it("reads the roll since the sheet opened and keeps the legal range on the same sources", () => {
    openRolled();
    moveStoreTo(10.0123);
    expect(Number(offset().getAttribute("aria-valuenow"))).toBeCloseTo(12.3, 9);
    expect(Number(offset().getAttribute("aria-valuemin"))).toBeCloseTo(
      -3950,
      9,
    );
    expect(Number(offset().getAttribute("aria-valuemax"))).toBeCloseTo(3950, 9);
  });

  it("re-derives the range from the live interval when a neighbor closes it", () => {
    openRolled();
    const [l, r] = rolled(10.0123);
    if (!l || !r) throw new Error("no clips");
    const next = clipRow({
      id: "c3",
      track_id: "host",
      source_id: "long",
      source_start: 12,
      source_end: 13,
      timeline_start: r.timeline_end,
      timeline_end: r.timeline_end + 1,
    });
    act(() => {
      useDawStore.setState({ project: projectOf([l, r, next]) });
    });
    expect(Number(offset().getAttribute("aria-valuemin"))).toBeCloseTo(
      -3950,
      9,
    );
    expect(Number(offset().getAttribute("aria-valuemax"))).toBeCloseTo(
      12.3 + 1987.7,
      9,
    );
  });

  it("drags a pixel to a millisecond, ten with Shift, a tenth with Alt", () => {
    openRolled();
    pointerDrag(3);
    expect(offset()).toHaveAttribute("aria-valuenow", "3");
    fireEvent.pointerUp(offset(), { clientX: 113, pointerId: 1 });
    cleanup();
    openRolled();
    pointerDrag(3, { shiftKey: true });
    expect(offset()).toHaveAttribute("aria-valuenow", "30");
    cleanup();
    openRolled();
    pointerDrag(3, { altKey: true });
    expect(offset()).toHaveAttribute("aria-valuenow", "0.3");
  });

  it("rolls once on release and not at all on Escape", async () => {
    openRolled();
    pointerDrag(3);
    expect(rollSeam).not.toHaveBeenCalled();
    await release(113);
    expect(rollSeam).toHaveBeenCalledTimes(1);
    const [snapshot, deltaMs] = vi.mocked(rollSeam).mock.calls[0] ?? [];
    expect(snapshot?.id).toBe("eb:c1:c2");
    expect(deltaMs).toBeCloseTo(3, 9);

    vi.mocked(rollSeam).mockClear();
    pointerDrag(3);
    fireEvent.keyDown(offset(), { key: "Escape" });
    await release(113);
    expect(rollSeam).not.toHaveBeenCalled();
  });

  it("publishes live rollPreview while scrubbing Offset and clears on Escape, save settle, or unmount", async () => {
    openRolled();
    pointerDrag(25);
    expect(useDawStore.getState().rollPreview).toEqual({
      trackId: "host",
      leftClipId: "c1",
      rightClipId: "c2",
      deltaSec: expect.closeTo(0.025, 9),
      fromLeftEndSec: 10,
    });

    fireEvent.keyDown(offset(), { key: "Escape" });
    expect(useDawStore.getState().rollPreview).toBeNull();
    await release(135);

    let finishSave: () => void = () => undefined;
    vi.mocked(rollSeam).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finishSave = () => resolve({ status: "done" });
        }),
    );
    pointerDrag(15);
    expect(useDawStore.getState().rollPreview?.deltaSec).toBeCloseTo(0.015, 9);
    fireEvent.pointerUp(offset(), { clientX: 125, pointerId: 1 });
    expect(useDawStore.getState().rollPreview?.deltaSec).toBeCloseTo(0.015, 9);
    await act(async () => {
      finishSave();
      await Promise.resolve();
    });
    expect(useDawStore.getState().rollPreview).toBeNull();

    pointerDrag(10);
    expect(useDawStore.getState().rollPreview).not.toBeNull();
    cleanup();
    expect(useDawStore.getState().rollPreview).toBeNull();
  });

  it("sends only the change from the displayed offset when a value is typed", async () => {
    openRolled();
    moveStoreTo(10.005);
    await typeOffset("12.3");
    expect(rollSeam).toHaveBeenCalledTimes(1);
    expect(vi.mocked(rollSeam).mock.calls[0]?.[1]).toBeCloseTo(7.3, 9);
  });

  it("resets to where the seam was when the sheet opened", async () => {
    openRolled();
    moveStoreTo(10.0123);
    await act(async () => {
      fireEvent.click(
        screen.getByRole("button", { name: "Reset Offset to 0.0 ms" }),
      );
    });
    expect(rollSeam).toHaveBeenCalledTimes(1);
    expect(vi.mocked(rollSeam).mock.calls[0]?.[1]).toBeCloseTo(-12.3, 9);
  });

  it("sends the geometry of the first preview when the store moves before release", async () => {
    openRolled();
    pointerDrag(3);
    moveStoreTo(10.02);
    await release(113);
    const [snapshot, deltaMs] = vi.mocked(rollSeam).mock.calls[0] ?? [];
    expect(snapshot?.left.source_end).toBe(10);
    expect(deltaMs).toBeCloseTo(3, 9);
  });

  it("says the clips do not touch and offers no Offset across a gap", () => {
    const [l, r] = rolled(10);
    if (!l || !r) throw new Error("no clips");
    useDawStore
      .getState()
      .hydrate(
        "/tmp/ep.json",
        projectOf([l, { ...r, timeline_start: 6, timeline_end: 10 }]),
      );
    useDawStore.setState({ selection: SEAM, inspectorKey: inspectKeyOf(SEAM) });
    render(<SectionsBody withRange={false} />);
    expect(screen.queryByRole("spinbutton", { name: "Offset" })).toBeNull();
    expect(screen.getByText("The clips do not touch")).toBeTruthy();
  });

  it("shares one wait description for Length and Offset while the seam saves", () => {
    open();
    const length = screen.getByRole("spinbutton", { name: "Length" });
    const roll = screen.getByRole("spinbutton", { name: "Offset" });
    expect(length).not.toHaveAttribute("aria-readonly");
    expect(roll).not.toHaveAttribute("aria-readonly");
    act(() => useDawStore.setState({ joinMutationInFlight: true }));
    const status = screen.getByText(BUSY_REASON, { exact: true });
    expect(status.closest('[role="status"]')).not.toBeNull();
    for (const control of [length, roll]) {
      expect(control).toHaveAttribute("aria-readonly", "true");
      expect(control).toHaveAccessibleDescription(BUSY_REASON);
      expect(control.getAttribute("aria-describedby")).toBe(status.id);
    }
    act(() => useDawStore.setState({ joinMutationInFlight: false }));
    expect(screen.queryByText(BUSY_REASON, { exact: true })).toBeNull();
    for (const control of [length, roll]) {
      expect(control).not.toHaveAttribute("aria-readonly");
      expect(control).not.toHaveAccessibleDescription(BUSY_REASON);
    }
  });

  it("is read-only with a reason when the clips leave no room", () => {
    const l = clipRow({
      id: "c1",
      track_id: "host",
      source_id: "long",
      source_start: 0,
      source_end: 0.05,
      source_duration_sec: 0.05,
      timeline_start: 0,
      timeline_end: 0.05,
    });
    const r = clipRow({
      id: "c2",
      track_id: "host",
      source_id: "long",
      source_start: 0.05,
      source_end: 0.1,
      timeline_start: 0.05,
      timeline_end: 0.1,
      join_left_clip_id: "c1",
    });
    useDawStore.getState().hydrate("/tmp/ep.json", projectOf([l, r]));
    useDawStore.setState({ selection: SEAM, inspectorKey: inspectKeyOf(SEAM) });
    render(<SectionsBody withRange={false} />);
    expect(offset()).toHaveAttribute("aria-readonly", "true");
    expect(screen.getByText("The clips leave no room to roll")).toBeTruthy();
    act(() => useDawStore.setState({ joinMutationInFlight: true }));
    expect(offset()).toHaveAttribute("aria-readonly", "true");
    expect(offset()).not.toHaveAccessibleDescription(BUSY_REASON);
    expect(screen.getByText("The clips leave no room to roll")).toBeTruthy();
    act(() => useDawStore.setState({ joinMutationInFlight: false }));
    expect(offset()).toHaveAttribute("aria-readonly", "true");
  });

  it("is read-only for a guest without edit", () => {
    useDawStore.getState().hydrate("share:tok", projectOf(rolled(10)));
    useDawStore.setState({
      selection: SEAM,
      inspectorKey: inspectKeyOf(SEAM),
      shareCapabilities: [],
    });
    render(<SectionsBody withRange={false} />);
    expect(offset()).toHaveAttribute("aria-readonly", "true");
  });
});

describe("seam sheet A/B", () => {
  const revoke = vi.fn();
  let nextUrl = 0;

  const windowOf = (side: string) => ({
    url: `/api/boundary/audition/opaque/${side}`,
    window_start_sec: 8.5,
    window_end_sec: 11.5,
    duration_sec: side === "proposed" ? 3.1 : 3,
    seam_offset_sec: 1.5,
  });
  const answer = (deltaSec: number) => ({
    token: "ctx-token",
    actual_edit: {
      kind: "roll" as const,
      left_clip_id: "c1",
      right_clip_id: "c2",
      delta_sec: deltaSec,
    },
    current: windowOf("current"),
    proposed: windowOf("proposed"),
  });

  beforeEach(() => {
    nextUrl = 0;
    revoke.mockReset();
    vi.stubGlobal("URL", {
      ...URL,
      createObjectURL: vi.fn(() => `blob:ab-${++nextUrl}`),
      revokeObjectURL: revoke,
    });
    vi.mocked(loadBoundaryContext)
      .mockReset()
      .mockResolvedValue({ token: "ctx-token" } as Awaited<
        ReturnType<typeof loadBoundaryContext>
      >);
    vi.mocked(auditionBoundary)
      .mockReset()
      .mockImplementation(async (_p, _t, edit) =>
        answer("delta_sec" in edit ? edit.delta_sec : 0),
      );
    vi.mocked(fetchBoundaryAudio)
      .mockReset()
      .mockResolvedValue(new Blob(["wav"]));
    useDawStore.setState({ sourcePreview: null });
  });

  afterEach(() => {
    cleanup();
    vi.unstubAllGlobals();
  });

  const pressA = async () => {
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "A" }));
    });
  };

  it("asks to roll first and makes no request while the seam is where it was", () => {
    openRolled();
    expect(screen.getByText("Roll the seam to compare")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "A" })).toBeNull();
    expect(loadBoundaryContext).not.toHaveBeenCalled();
    expect(auditionBoundary).not.toHaveBeenCalled();
  });

  it("needs the host app for a share key, even after a roll, and calls no boundary route", () => {
    useDawStore.getState().hydrate("share:tok", projectOf(rolled(10)));
    useDawStore.setState({
      selection: SEAM,
      inspectorKey: inspectKeyOf(SEAM),
      shareCapabilities: ["edit"],
    });
    render(<SectionsBody withRange={false} />);
    moveStoreTo(10.0123);
    expect(screen.getByText("A/B needs the host app")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "A" })).toBeNull();
    expect(loadBoundaryContext).not.toHaveBeenCalled();
    expect(auditionBoundary).not.toHaveBeenCalled();
    expect(fetchBoundaryAudio).not.toHaveBeenCalled();
  });

  it("plays the rolled-back window for A and the current one for B from one audition", async () => {
    openRolled();
    moveStoreTo(10.0123);
    expect(screen.getByText("1.5 s before and after")).toBeTruthy();
    await pressA();
    await vi.waitFor(() =>
      expect(useDawStore.getState().sourcePreview?.ownerId).toBe(
        "seam-ab:eb:c1:c2",
      ),
    );
    expect(auditionBoundary).toHaveBeenCalledTimes(1);
    const call = vi.mocked(auditionBoundary).mock.calls[0];
    expect(call?.[2]).toMatchObject({ kind: "roll" });
    expect((call?.[2] as { delta_sec: number }).delta_sec).toBeCloseTo(
      -0.0123,
      9,
    );
    expect(call?.[5]).toBe(1.5);
    expect(useDawStore.getState().sourcePreview).toMatchObject({
      media: { kind: "rendered", url: "blob:ab-1" },
      endSec: 3.1,
    });
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "B" }));
    });
    expect(auditionBoundary).toHaveBeenCalledTimes(1);
    expect(useDawStore.getState().sourcePreview).toMatchObject({
      media: { kind: "rendered", url: "blob:ab-2" },
      endSec: 3,
    });
  });

  it("says the comparison is being prepared while the windows render", async () => {
    openRolled();
    moveStoreTo(10.0123);
    vi.mocked(auditionBoundary).mockImplementationOnce(
      () => new Promise(() => undefined),
    );
    await pressA();
    expect(screen.getByText("Preparing the comparison…")).toBeTruthy();
  });

  it("offers A/B on a cut seam rolled by the same offset", async () => {
    const [l, r] = rolled(10.0123);
    if (!l || !r) throw new Error("no clips");
    const lane = [l, { ...r, source_start: 12, source_end: 16 }];
    useDawStore.getState().hydrate("/tmp/ep.json", projectOf(rolled(10)));
    useDawStore.setState({ selection: SEAM, inspectorKey: inspectKeyOf(SEAM) });
    render(<SectionsBody withRange={false} />);
    act(() => {
      useDawStore.setState({
        project: minimalProject({
          tracks: [sampleTrack({ id: "host", speaker: "Mira" })],
          clips: { tracks: { host: lane }, clip_count: 2 },
          edit_boundaries: editBoundaries(lane),
          applied_edits: {
            count: 1,
            records: [
              appliedEditRecord({
                track_ids: ["host"],
                source_start: 10.0123,
                source_end: 12,
                reason: "filler",
                restore: { state: "ready" },
              }),
            ],
          },
        }),
      });
    });
    expect(screen.getByText(/cut · filler/)).toBeTruthy();
    expect(screen.getByRole("button", { name: "A" })).toBeTruthy();
  });

  it("says the seam cannot return when the server clamps the reverse roll, and plays nothing", async () => {
    vi.mocked(auditionBoundary).mockResolvedValueOnce(answer(-0.01));
    openRolled();
    moveStoreTo(10.0123);
    await pressA();
    await vi.waitFor(() =>
      expect(
        screen.getByText("The seam can't return to where it was"),
      ).toBeTruthy(),
    );
    expect(screen.queryByRole("button", { name: "A" })).toBeNull();
    expect(useDawStore.getState().sourcePreview).toBeNull();
  });

  it("disables A/B again and revokes the cached windows once Undo returns the seam", async () => {
    openRolled();
    moveStoreTo(10.0123);
    await pressA();
    await vi.waitFor(() =>
      expect(useDawStore.getState().sourcePreview).not.toBeNull(),
    );
    moveStoreTo(10);
    expect(screen.getByText("Roll the seam to compare")).toBeTruthy();
    expect(revoke.mock.calls.map(([url]) => url).sort()).toEqual([
      "blob:ab-1",
      "blob:ab-2",
    ]);
  });

  it("does not replay over the comparison when A is pressed during a save", async () => {
    openRolled();
    moveStoreTo(10.0123);
    let finish: () => void = () => undefined;
    vi.mocked(rollSeam).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = () => resolve({ status: "done" });
        }),
    );
    await typeOffset("20");
    await pressA();
    await act(async () => finish());
    expect(hearAcross).not.toHaveBeenCalled();
  });

  it("holds A/B while a roll is saving", () => {
    openRolled();
    moveStoreTo(10.0123);
    expect(screen.getByRole("button", { name: "A" })).toBeTruthy();
    act(() => {
      useDawStore.setState({ joinMutationInFlight: true });
    });
    expect(screen.getByText("A/B is ready once the roll saves")).toBeTruthy();
    expect(screen.queryByRole("button", { name: "A" })).toBeNull();
  });

  it("moves focus to the row when Undo turns A/B into a note", async () => {
    openRolled();
    moveStoreTo(10.0123);
    const a = screen.getByRole("button", { name: "A" });
    act(() => a.focus());
    moveStoreTo(10);
    await vi.waitFor(() =>
      expect(document.activeElement?.textContent).toBe(
        "Roll the seam to compare",
      ),
    );
  });

  it("says a roll refused for another save and a queued roll", async () => {
    openRolled();
    vi.mocked(rollSeam).mockImplementationOnce(async () => {
      useDawStore.setState({ joinMutationInFlight: true });
      return { status: "skipped" };
    });
    await typeOffset("20");
    expect(
      screen.getByText(
        "Another seam save is still running. Try the roll again in a moment.",
      ),
    ).toBeTruthy();
    act(() => {
      useDawStore.setState({ joinMutationInFlight: false });
    });
    vi.mocked(rollSeam).mockResolvedValueOnce({ status: "queued" });
    await typeOffset("30");
    expect(
      screen.getByText("The roll is queued. It saves when you reconnect."),
    ).toBeTruthy();
  });
});
