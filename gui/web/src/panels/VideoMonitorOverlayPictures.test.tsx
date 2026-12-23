import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { drawOverlayPicture } from "../api";
import { useDawStore } from "../state/dawStore";
import { buildMonitorOverlaysFromList } from "../video/monitorOverlays";
import { ConnectedVideoMonitorOverlayLayers } from "./VideoMonitorOverlayLayers";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  drawOverlayPicture: vi.fn(),
}));

const PATH = "/episodes/ep/episode.sharecut";
const row = (id: string, kind: string, start: number, end: number) => ({
  id,
  kind,
  start_sec: start,
  end_sec: end,
  ref: `ref-${id}`,
  z: 0,
});
const IDLE_PREPARE = {
  cameras: [],
  error: null,
  retry: () => {},
  askAgain: () => {},
  cancel: () => {},
};
const at = (playheadSec: number, isPlaying = false) =>
  act(() => useDawStore.setState({ playheadSec, isPlaying }));
const asked = () =>
  vi
    .mocked(drawOverlayPicture)
    .mock.calls.map(([, id, aspect, sec]) => [id, aspect, sec]);
const show = (rows = [row("title", "lower_third", 1, 3)]) =>
  render(
    <ConnectedVideoMonitorOverlayLayers
      projectPath={PATH}
      reloadEpoch={0}
      prepare={IDLE_PREPARE}
      aspectRatio="16:9"
      bundle={buildMonitorOverlaysFromList(rows)}
    />,
  );

describe("overlays as an export draws them", () => {
  beforeEach(() => {
    let count = 0;
    URL.createObjectURL = vi.fn(() => `blob:${++count}`);
    URL.revokeObjectURL = vi.fn();
    vi.mocked(drawOverlayPicture).mockImplementation(async () => new Blob());
    at(2);
  });
  afterEach(() => {
    vi.clearAllMocks();
    at(0);
  });

  it("shows the host's picture of a name title and has the next overlay ready", async () => {
    show([
      row("title", "lower_third", 1, 3),
      row("late", "still", 9, 10),
      row("logo", "still", 5, 7),
    ]);
    const title = await screen.findByRole("img", { name: "ref-title" });
    expect(title).toHaveAttribute("src", "blob:1");
    await waitFor(() =>
      expect(asked()).toEqual([
        ["title", "16:9", 0],
        ["logo", "16:9", 0],
      ]),
    );
    at(6);
    expect(screen.getByRole("img", { name: "ref-logo" })).toHaveAttribute(
      "src",
      "blob:2",
    );
    expect(screen.queryByRole("img", { name: "ref-title" })).toBeNull();
  });

  it("follows the playhead in b-roll while paused and stays on its start while playing", async () => {
    show([row("cutaway", "broll", 1, 5)]);
    const picture = await screen.findByRole("img", { name: "ref-cutaway" });
    at(2.5);
    // The last moment stays until the new one is drawn.
    expect(picture).toHaveAttribute("src", "blob:1");
    await waitFor(() => expect(picture).toHaveAttribute("src", "blob:2"));
    at(3, true);
    await waitFor(() => expect(picture).toHaveAttribute("src", "blob:3"));
    at(4, true);
    expect(asked()).toEqual([
      ["cutaway", "16:9", 1],
      ["cutaway", "16:9", 1.5],
      ["cutaway", "16:9", 0],
    ]);
  });

  it("puts a card with the name where the host can't draw it", async () => {
    vi.mocked(drawOverlayPicture).mockRejectedValue(new Error("no file"));
    show([row("logo", "still", 1, 3)]);
    expect(await screen.findByText("ref-logo")).toBeInTheDocument();
    expect(screen.queryByRole("img")).toBeNull();
    expect(drawOverlayPicture).toHaveBeenCalledTimes(2);
  });

  it("keeps the card while the playhead moves in a clip that can't be drawn", async () => {
    vi.mocked(drawOverlayPicture).mockRejectedValue(new Error("no file"));
    show([row("cutaway", "broll", 1, 5)]);
    await screen.findByText("ref-cutaway");
    at(3);
    expect(screen.getByText("ref-cutaway")).toBeInTheDocument();
    vi.mocked(drawOverlayPicture).mockResolvedValue(new Blob());
    at(3.5);
    await screen.findByRole("img", { name: "ref-cutaway" });
    expect(screen.queryByText("ref-cutaway")).toBeNull();
  });
});
