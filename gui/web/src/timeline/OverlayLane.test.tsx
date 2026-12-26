import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../api";
import { executePointerCommand } from "../commands/pointer";
import { registerDawCommands } from "../commands/register";
import { seekTransport } from "../commands/seek";
import {
  applyDocumentSnapshot,
  redisplayDrafts,
} from "../document/applyDocumentUpdate";
import { resetDocumentAuthority } from "../document/authorityState";
import { noteDocumentSeq, resetDocumentSeq } from "../document/cursor";
import {
  beginDocumentDraft,
  finishDocumentDraft,
} from "../document/pendingDrafts";
import { ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { clipRow, minimalProject, sampleTrack } from "../test/fixtures";
import {
  programOverlay,
  programShot,
  programView,
} from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import type { HistoryEntryId } from "../types/project";
import type { ProgramOverlayView } from "../types/project.generated";
import { OverlayLane } from "./OverlayLane";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  submitDocumentCommand: vi.fn(),
}));
vi.mock("../commands/seek", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../commands/seek")>()),
  seekTransport: vi.fn(async () => undefined),
}));

const PATH = "/episodes/ep/episode.sharecut";
const OVERLAYS = [
  programOverlay("clip", 2, 6, {
    kind: "broll",
    label: "desk.mp4",
    source_start: 1,
  }),
  programOverlay("title", 4, 8, {
    kind: "lower_third",
    label: "Ada",
    row: 1,
  }),
  programOverlay("photo", 12, 15),
];

const setOverlays = (overlays: readonly ProgramOverlayView[]) =>
  useDawStore.setState((state) => ({
    project: {
      ...(state.project ?? minimalProject({})),
      video: programView({
        shots: [
          programShot("s1", 0, 10, "camA"),
          programShot("s2", 10, 40, "camB"),
        ],
        overlays: [...overlays],
      }),
    },
  }));

const show = (video = true) =>
  render(
    <ModelsContext.Provider
      value={{ ...modelsApi({ status: modelStatus(registryRows()) }), video }}
    >
      <OverlayLane width={800} pxPerSec={20} endSec={40} />
    </ModelsContext.Provider>,
  );
const bar = (name: string) => screen.getByRole("button", { name });
const item = (name: string) => bar(name).closest(".overlay-lane-item");
const selection = () => useDawStore.getState().selection;
const press = (target: Element, x: number) =>
  fireEvent.pointerDown(target, { pointerId: 1, clientX: x, button: 0 });
const pull = (target: Element, x: number) =>
  fireEvent.pointerMove(target, { pointerId: 1, clientX: x });
const drop = (target: Element) => fireEvent.pointerUp(target, { pointerId: 1 });
const sent = () => vi.mocked(submitDocumentCommand).mock.calls;

describe("OverlayLane", () => {
  beforeEach(() => {
    vi.mocked(submitDocumentCommand)
      .mockReset()
      .mockResolvedValue({
        command: { payload: { result: { changed: true } } },
        history_head_id: "h2",
      });
    useDawStore.setState({
      projectPath: PATH,
      project: minimalProject({}),
      selection: null,
      playheadSec: 0,
      scrollLeft: 0,
      snapEnabled: false,
      guestMode: null,
    });
    setOverlays(OVERLAYS);
  });

  it("draws each overlay at its time, the top row above", async () => {
    const { container } = show();
    expect(item("B-Roll: desk.mp4")).toHaveStyle({ left: "40px", top: "50%" });
    expect(item("Lower third: Ada")).toHaveStyle({ left: "80px", top: "0%" });
    expect(item("Still: photo.png")).toHaveStyle({ left: "240px", top: "50%" });
    expect(container.querySelector(".overlay-lane")).toHaveAttribute(
      "data-lines",
      "2",
    );
    await expectNoA11yViolations(container);
  });

  it("is not there without overlays or without video", () => {
    const { container, unmount } = show(false);
    expect(container).toBeEmptyDOMElement();
    unmount();
    setOverlays([]);
    expect(show().container).toBeEmptyDOMElement();
  });

  it("selects an overlay and goes to it, unless the playhead is on it", () => {
    show();
    fireEvent.click(bar("Still: photo.png"));
    expect(selection()).toEqual({ kind: "overlay", id: "photo" });
    expect(vi.mocked(seekTransport)).toHaveBeenLastCalledWith(12, {
      shownOn: ["timeline"],
    });
    vi.mocked(seekTransport).mockClear();
    act(() => useDawStore.setState({ playheadSec: 5 }));
    fireEvent.click(bar("Lower third: Ada"));
    expect(seekTransport).not.toHaveBeenCalled();
  });

  it("moves one with a drag, and shows it there until the host's answer is in", async () => {
    show();
    const photo = bar("Still: photo.png");
    press(photo, 300);
    pull(photo, 340);
    expect(item("Still: photo.png")).toHaveStyle({ left: "280px" });
    expect(screen.getByText("00:14.000")).toBeVisible();
    drop(photo);
    await waitFor(() =>
      expect(sent()).toEqual([
        [
          PATH,
          "MoveOverlay",
          { overlay_id: "photo", start: 14, times_head_id: "root" },
        ],
      ]),
    );
    expect(selection()).toEqual({ kind: "overlay", id: "photo" });
    expect(item("Still: photo.png")).toHaveStyle({ left: "280px" });

    act(() =>
      setOverlays(
        OVERLAYS.map((overlay) =>
          overlay.id === "photo" ? { ...overlay, start: 14, end: 17 } : overlay,
        ),
      ),
    );
    act(() => setOverlays(OVERLAYS));
    // Undone: back where it was.
    expect(item("Still: photo.png")).toHaveStyle({ left: "240px" });
  });

  it("trims an edge with a drag or the arrow keys, one command each", async () => {
    show();
    fireEvent.click(bar("B-Roll: desk.mp4"));
    const start = screen.getByRole("slider", {
      name: "Trim start of B-Roll: desk.mp4",
    });
    press(start, 40);
    pull(start, 0);
    drop(start);
    // Its clip has one second before the picture it starts on.
    await waitFor(() =>
      expect(sent()).toEqual([
        [
          PATH,
          "TrimOverlay",
          { overlay_id: "clip", start: 1, times_head_id: "root" },
        ],
      ]),
    );
    act(() =>
      setOverlays(
        OVERLAYS.map((overlay) =>
          overlay.id === "clip"
            ? { ...overlay, start: 1, source_start: 0 }
            : overlay,
        ),
      ),
    );

    const end = screen.getByRole("slider", {
      name: "Trim end of B-Roll: desk.mp4",
    });
    fireEvent.keyDown(end, { key: "ArrowRight", shiftKey: true });
    fireEvent.keyDown(end, { key: "ArrowRight", shiftKey: true, repeat: true });
    expect(sent()).toHaveLength(1);
    fireEvent.keyUp(end, { key: "ArrowRight" });
    await waitFor(() => expect(sent()).toHaveLength(2));
    expect(sent()[1]?.[2]).toEqual({
      overlay_id: "clip",
      end: expect.closeTo(6.2),
      times_head_id: "root",
    });
  });

  it("keeps quick trims in order, each from where the last one left the edge", async () => {
    const replies: (() => void)[] = [];
    vi.mocked(submitDocumentCommand).mockImplementation(
      () =>
        new Promise((resolve) => {
          replies.push(() =>
            resolve({
              command: { payload: { result: { changed: true } } },
              history_head_id: "h2",
            }),
          );
        }),
    );
    show();
    fireEvent.click(bar("Still: photo.png"));
    const end = screen.getByRole("slider", {
      name: "Trim end of Still: photo.png",
    });
    for (let tap = 0; tap < 3; tap += 1) {
      fireEvent.keyDown(end, { key: "ArrowRight", shiftKey: true });
      fireEvent.keyUp(end, { key: "ArrowRight" });
    }
    expect(end).toHaveAttribute("aria-valuenow", "15.3");
    expect(end).toHaveAttribute("aria-valuemax", "40");
    for (const [index, at] of [15.1, 15.2, 15.3].entries()) {
      await waitFor(() => expect(sent()).toHaveLength(index + 1));
      expect(sent()[index]?.[2]).toEqual({
        overlay_id: "photo",
        end: expect.closeTo(at),
        times_head_id: "root",
      });
      await act(async () => replies[index]?.());
      // The project catches up one edit at a time; the bar waits for the last.
      act(() =>
        setOverlays(
          OVERLAYS.map((overlay) =>
            overlay.id === "photo"
              ? { ...overlay, end: Number(sent()[index]?.[2]?.end) }
              : overlay,
          ),
        ),
      );
      expect(end).toHaveAttribute("aria-valuenow", "15.3");
    }
    act(() => setOverlays(OVERLAYS));
    expect(end).toHaveAttribute("aria-valuenow", "15");
  });

  describe("when someone cuts 10 seconds before an overlay at 20", () => {
    const AT_20 = programOverlay("title", 20, 23, {
      kind: "lower_third",
      label: "Ada",
    });
    /** The project at a step of History, as the server's save *seq* left it. */
    const land = (head: string, start: number, end: number, seq: number) =>
      act(() => {
        noteDocumentSeq(seq);
        setOverlays([{ ...AT_20, start, end }]);
        useDawStore.setState(({ project }) => ({
          project: project && {
            ...project,
            history: { ...project.history, head_id: head as HistoryEntryId },
          },
        }));
      });
    const answers: ((seq: number) => void)[] = [];
    const title = () => bar("Lower third: Ada");
    const trimEnd = () =>
      screen.getByRole("slider", { name: "Trim end of Lower third: Ada" });
    /** Moves it a second later. */
    const drag = () => {
      press(title(), 500);
      pull(title(), 520);
      drop(title());
    };

    beforeEach(() => {
      resetDocumentSeq();
      answers.length = 0;
      vi.mocked(submitDocumentCommand).mockImplementation(
        () =>
          new Promise((resolve) => {
            answers.push((seq) =>
              resolve({
                command: { payload: { result: { changed: true } } },
                history_head_id: `h${seq}`,
                server_seq: seq,
              }),
            );
          }),
      );
      show();
      land("h0", 20, 23, 1);
    });

    it("sends a second drag with the step that its times are of, though it goes out late", async () => {
      drag();
      drag();
      expect(sent()).toHaveLength(0);
      await waitFor(() => expect(sent()).toHaveLength(1));
      land("h2", 10, 13, 2);
      land("h3", 11, 14, 3);
      await act(async () => answers[0]?.(3));
      await waitFor(() => expect(sent()).toHaveLength(2));
      expect(sent().map(([, , payload]) => payload)).toEqual([
        { overlay_id: "title", start: 21, times_head_id: "h0" },
        { overlay_id: "title", start: 22, times_head_id: "h0" },
      ]);
    });

    it("starts a later drag from where the host put the one before", async () => {
      drag();
      await waitFor(() => expect(sent()).toHaveLength(1));
      land("h3", 11, 14, 3);
      await act(async () => answers[0]?.(3));
      expect(item("Lower third: Ada")).toHaveStyle({ left: "220px" });
      drag();
      await waitFor(() => expect(sent()).toHaveLength(2));
      expect(sent()[1]?.[2]).toEqual({
        overlay_id: "title",
        start: 12,
        times_head_id: "h3",
      });
    });

    it("keeps a trim by key that was held while the move before it was answered", async () => {
      drag();
      await waitFor(() => expect(sent()).toHaveLength(1));
      fireEvent.keyDown(trimEnd(), { key: "ArrowRight", shiftKey: true });
      land("h3", 11, 14, 3);
      await act(async () => answers[0]?.(3));
      fireEvent.keyUp(trimEnd(), { key: "ArrowRight" });
      await waitFor(() => expect(sent()).toHaveLength(2));
      expect(sent()[1]?.slice(1)).toEqual([
        "TrimOverlay",
        {
          overlay_id: "title",
          end: expect.closeTo(24.1),
          times_head_id: "h0",
        },
      ]);
    });

    it("names no step while an own ripple trim is on its way", async () => {
      beginDocumentDraft("trim", "TrimClipEdge", {
        clip_id: "c1",
        edge: "out",
        source_sec: 5,
        mode: "ripple",
      });
      try {
        drag();
        await waitFor(() => expect(sent()).toHaveLength(1));
        expect(sent()[0]?.[2]).toEqual({ overlay_id: "title", start: 21 });
      } finally {
        finishDocumentDraft("trim");
      }
    });
  });

  it("stays put while another edit lands before its own", async () => {
    show();
    const photo = bar("Still: photo.png");
    press(photo, 300);
    pull(photo, 340);
    drop(photo);
    await waitFor(() => expect(sent()).toHaveLength(1));
    act(() => setOverlays([...OVERLAYS]));
    expect(item("Still: photo.png")).toHaveStyle({ left: "280px" });
  });

  it("sends a drag though the host rounds the time it began at differently", async () => {
    show();
    const photo = bar("Still: photo.png");
    press(photo, 300);
    pull(photo, 340);
    act(() =>
      setOverlays(
        OVERLAYS.map((o) => ({ ...o, start: o.start * (1 + Number.EPSILON) })),
      ),
    );
    drop(photo);
    await waitFor(() => expect(sent()).toHaveLength(1));
  });

  it("forgets a drag that is cancelled while another edit is on its way", async () => {
    show();
    const photo = bar("Still: photo.png");
    press(photo, 300);
    pull(photo, 340);
    drop(photo);
    await waitFor(() => expect(sent()).toHaveLength(1));
    press(photo, 340);
    pull(photo, 440);
    expect(item("Still: photo.png")).toHaveStyle({ left: "380px" });
    fireEvent.keyDown(document, { key: "Escape" });
    expect(item("Still: photo.png")).toHaveStyle({ left: "280px" });
    act(() =>
      setOverlays(
        OVERLAYS.map((o) =>
          o.id === "photo" ? { ...o, start: 14, end: 17 } : o,
        ),
      ),
    );
    act(() => setOverlays(OVERLAYS));
    expect(item("Still: photo.png")).toHaveStyle({ left: "240px" });
    expect(sent()).toHaveLength(1);
  });

  it("drops the trims made on top of a move that the host refuses", async () => {
    let refuse!: (reason: Error) => void;
    vi.mocked(submitDocumentCommand).mockReturnValue(
      new Promise((_, reject) => {
        refuse = reject;
      }),
    );
    show();
    const photo = bar("Still: photo.png");
    press(photo, 300);
    pull(photo, 340);
    drop(photo);
    const end = screen.getByRole("slider", {
      name: "Trim end of Still: photo.png",
    });
    fireEvent.keyDown(end, { key: "ArrowRight", shiftKey: true });
    fireEvent.keyUp(end, { key: "ArrowRight" });
    expect(end).toHaveAttribute("aria-valuenow", "17.1");
    await waitFor(() => expect(sent()).toHaveLength(1));
    await act(async () => refuse(new Error("Read-only.")));
    expect(end).toHaveAttribute("aria-valuenow", "15");
    expect(sent()).toHaveLength(1);
  });

  it("keeps clear of where an overlay is going, not where it was", async () => {
    vi.mocked(submitDocumentCommand).mockReturnValue(new Promise(() => {}));
    setOverlays([programOverlay("a", 12, 15), programOverlay("b", 30, 33)]);
    show();
    press(bar("Still: a.png"), 300);
    pull(bar("Still: a.png"), 500);
    drop(bar("Still: a.png"));
    press(bar("Still: b.png"), 600);
    pull(bar("Still: b.png"), 480);
    expect(item("Still: a.png")).toHaveStyle({ left: "440px" });
    expect(item("Still: b.png")).toHaveStyle({ left: "500px" });
    pull(bar("Still: b.png"), 240);
    expect(item("Still: b.png")).toHaveStyle({ left: "240px" });
    drop(bar("Still: b.png"));
  });

  it("still sends a drag made on top of a move that is queued", async () => {
    let answer!: (reply: Record<string, unknown>) => void;
    vi.mocked(submitDocumentCommand).mockReturnValueOnce(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    show();
    const photo = bar("Still: photo.png");
    press(photo, 300);
    pull(photo, 340);
    drop(photo);
    press(photo, 340);
    pull(photo, 380);
    await act(async () => answer({ queued: true }));
    drop(photo);
    await waitFor(() => expect(sent()).toHaveLength(2));
    expect(sent()[1]?.[2]).toEqual({
      overlay_id: "photo",
      start: 16,
      times_head_id: "root",
    });
  });

  it("ignores the arrow keys of a handle while its overlay is dragged", async () => {
    show();
    const photo = bar("Still: photo.png");
    const end = screen.getByRole("slider", {
      name: "Trim end of Still: photo.png",
    });
    press(photo, 300);
    pull(photo, 340);
    fireEvent.keyDown(end, { key: "ArrowRight" });
    fireEvent.keyUp(end, { key: "ArrowRight" });
    expect(sent()).toHaveLength(0);
    pull(photo, 360);
    drop(photo);
    await waitFor(() => expect(sent()).toHaveLength(1));
    expect(sent()[0]?.[2]).toEqual({
      overlay_id: "photo",
      start: 15,
      times_head_id: "root",
    });
  });

  it("goes by the project when a saved edit doesn't show up in it", async () => {
    vi.useFakeTimers();
    try {
      show();
      const photo = bar("Still: photo.png");
      press(photo, 300);
      pull(photo, 340);
      drop(photo);
      await act(() => vi.advanceTimersByTimeAsync(1900));
      expect(item("Still: photo.png")).toHaveStyle({ left: "280px" });
      await act(() => vi.advanceTimersByTimeAsync(200));
      expect(item("Still: photo.png")).toHaveStyle({ left: "240px" });
    } finally {
      vi.useRealTimers();
    }
  });

  it("doesn't take the click that ends a drag for a second press", () => {
    registerDawCommands();
    show();
    const photo = bar("Still: photo.png");
    fireEvent.click(photo, { detail: 1 });
    press(photo, 300);
    pull(photo, 340);
    drop(photo);
    fireEvent.click(photo, { detail: 2 });
    expect(useDawStore.getState().inspectorKey).toBeNull();
  });

  it("inspects with a double-tap, though the first tap moved the show", () => {
    registerDawCommands();
    const { container } = show();
    fireEvent.click(bar("Still: photo.png"), { detail: 1 });
    vi.mocked(seekTransport).mockClear();
    const under = container.querySelector(".shot-lane-seek")!;
    fireEvent.click(under, { detail: 2 });
    expect(selection()).toEqual({ kind: "overlay", id: "photo" });
    expect(useDawStore.getState().inspectorKey).toBe("overlay:photo");
    expect(seekTransport).not.toHaveBeenCalled();

    fireEvent.click(under, { detail: 1 });
    expect(selection()).toBeNull();
  });

  it("is one Tab stop, on the selected overlay or the next one", () => {
    show();
    const stops = () =>
      screen
        .getAllByRole("button")
        .filter((button) => button.tabIndex === 0)
        .map((button) => button.getAttribute("aria-label"));
    act(() => useDawStore.setState({ playheadSec: 10 }));
    expect(stops()).toEqual(["Still: photo.png"]);
    fireEvent.click(bar("Lower third: Ada"));
    act(() => useDawStore.setState({ playheadSec: 5 }));
    expect(stops()).toEqual(["Lower third: Ada"]);
    bar("Lower third: Ada").focus();
    fireEvent.keyDown(bar("Lower third: Ada"), { key: "ArrowDown" });
    expect(bar("B-Roll: desk.mp4")).toHaveFocus();
  });

  it("puts it back when Escape ends the drag or the host refuses", async () => {
    show();
    const photo = bar("Still: photo.png");
    press(photo, 300);
    pull(photo, 340);
    fireEvent.keyDown(document, { key: "Escape" });
    expect(item("Still: photo.png")).toHaveStyle({ left: "240px" });
    expect(sent()).toHaveLength(0);

    vi.mocked(submitDocumentCommand).mockRejectedValue(new Error("Read-only."));
    const announceStatus = vi.fn();
    useDawStore.setState({ announceStatus });
    press(photo, 300);
    pull(photo, 340);
    drop(photo);
    await waitFor(() =>
      expect(announceStatus).toHaveBeenCalledWith(
        "Could not save the overlay change: Read-only.",
        { tone: "error" },
      ),
    );
    expect(item("Still: photo.png")).toHaveStyle({ left: "240px" });
  });

  it("removes the selected one with Delete, and drops the selection when it is gone", async () => {
    registerDawCommands();
    useDawStore.setState({ stage: "edit" });
    show();
    fireEvent.click(bar("Still: photo.png"));
    await act(() => executePointerCommand("edit.delete"));
    expect(sent()).toEqual([[PATH, "RemoveOverlay", { overlay_id: "photo" }]]);
  });

  it("rebases MoveOverlay and TrimOverlay drags after an offline ripple trim back to savedHead", async () => {
    const preTrim = minimalProject({
      project_path: PATH,
      tracks: [sampleTrack({ id: "host", role: "dialogue" })],
      clips: {
        tracks: {
          host: [
            clipRow({
              id: "c1",
              track_id: "host",
              source_start: 0,
              source_end: 15,
              timeline_start: 0,
              timeline_end: 15,
              source_duration_sec: 60,
            }),
          ],
        },
        clip_count: 1,
      },
      video: programView({
        shots: [programShot("s1", 0, 40, "camA")],
        overlays: [programOverlay("photo", 20, 23)],
      }),
      history: {
        ...minimalProject().history,
        head_id: "h0" as HistoryEntryId,
      },
    });
    resetDocumentAuthority(PATH);
    useDawStore.setState({ projectPath: PATH, project: preTrim });
    applyDocumentSnapshot({ server_seq: 1, project: preTrim });
    beginDocumentDraft("trim-1", "TrimClipEdge", {
      clip_id: "c1",
      edge: "out",
      source_sec: 10,
      mode: "ripple",
    });
    redisplayDrafts();
    try {
      // With the 5s ripple trim applied optimistically, photo [20, 23) draws at [15, 18) -> 300px.
      const view = render(
        <ModelsContext.Provider
          value={{
            ...modelsApi({ status: modelStatus(registryRows()) }),
            video: true,
          }}
        >
          <OverlayLane width={800} pxPerSec={20} endSec={40} />
        </ModelsContext.Provider>,
      );
      expect(item("Still: photo.png")).toHaveStyle({ left: "300px" });

      const photo = bar("Still: photo.png");
      press(photo, 300);
      pull(photo, 340);
      drop(photo);
      await waitFor(() => expect(sent()).toHaveLength(1));
      expect(sent()[0]?.slice(1)).toEqual([
        "MoveOverlay",
        { overlay_id: "photo", start: 22, times_head_id: "h0" },
      ]);

      const endHandle = view.getByRole("slider", {
        name: "Trim end of Still: photo.png",
      });
      fireEvent.keyDown(endHandle, { key: "ArrowRight", shiftKey: true });
      fireEvent.keyUp(endHandle, { key: "ArrowRight" });
      await waitFor(() => expect(sent()).toHaveLength(2));
      expect(sent()[1]?.slice(1)).toEqual([
        "TrimOverlay",
        {
          overlay_id: "photo",
          end: expect.closeTo(25.1),
          times_head_id: "h0",
        },
      ]);

      // Dragging photo [17, 20.1) back across the queued cut seam at 10 s ([9, 12.1)) omits times_head_id.
      press(photo, 340);
      pull(photo, 180);
      drop(photo);
      await waitFor(() => expect(sent()).toHaveLength(3));
      expect(sent()[2]?.slice(1)).toEqual([
        "MoveOverlay",
        { overlay_id: "photo", start: 9 },
      ]);
    } finally {
      finishDocumentDraft("trim-1");
      resetDocumentAuthority(PATH);
    }
  });
});
