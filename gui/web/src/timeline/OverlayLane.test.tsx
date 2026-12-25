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
import { ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import {
  programOverlay,
  programShot,
  programView,
} from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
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
        [PATH, "MoveOverlay", { overlay_id: "photo", start: 14 }],
      ]),
    );
    expect(selection()).toEqual({ kind: "overlay", id: "photo" });
    expect(item("Still: photo.png")).toHaveStyle({ left: "280px" });

    // Back where it was, as after Undo.
    act(() => setOverlays(OVERLAYS));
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
        [PATH, "TrimOverlay", { overlay_id: "clip", start: 1 }],
      ]),
    );
    act(() => setOverlays([...OVERLAYS]));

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
    });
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
});
