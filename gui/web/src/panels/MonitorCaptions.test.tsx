import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { drawCaptionPicture, fetchCaptionCues } from "../api";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { moveProgram, showEpisode } from "../test/videoReframeFixtures";
import type { HistoryEntryId } from "../types/project";
import { MonitorCaptions } from "./MonitorCaptions";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  drawCaptionPicture: vi.fn(async () => new Blob(["png"])),
  fetchCaptionCues: vi.fn(),
}));

const PATH = "/episodes/ep/episode.sharecut";
const cue = (start_sec: number, end_sec: number, ...lines: string[]) => ({
  start_sec,
  end_sec,
  lines,
  margin_v: 0,
});
const at = (playheadSec: number) =>
  act(() => useDawStore.setState({ playheadSec }));

describe("MonitorCaptions", () => {
  beforeEach(() => {
    URL.createObjectURL = vi.fn(() => "blob:caption");
    URL.revokeObjectURL = vi.fn();
    vi.mocked(fetchCaptionCues).mockResolvedValue([
      cue(1, 2, "Hello there", "everyone"),
      cue(4, 5, "Welcome"),
    ]);
    showEpisode(PATH);
    at(1.5);
  });
  afterEach(() => {
    vi.clearAllMocks();
    act(() => useDawStore.setState({ project: null, projectPath: "" }));
  });

  it("shows the caption of the moment and has the next one ready", async () => {
    render(<MonitorCaptions projectPath={PATH} aspect="9:16" />);
    const image = await screen.findByRole("img", {
      name: "Hello there everyone",
    });
    expect(image).toHaveAttribute("src", "blob:caption");
    expect(fetchCaptionCues).toHaveBeenCalledTimes(1);
    expect(
      vi.mocked(drawCaptionPicture).mock.calls.map((call) => call.slice(0, 3)),
    ).toEqual([
      [PATH, "9:16", cue(1, 2, "Hello there", "everyone")],
      [PATH, "9:16", cue(4, 5, "Welcome")],
    ]);

    at(3);
    expect(screen.queryByRole("img")).toBeNull();
    at(4.5);
    expect(screen.getByRole("img", { name: "Welcome" })).toBeInTheDocument();
    expect(drawCaptionPicture).toHaveBeenCalledTimes(2);
  });

  it("follows an edit and keeps the old captions until the new are in", async () => {
    render(<MonitorCaptions projectPath={PATH} aspect="16:9" />);
    await screen.findByRole("img", { name: "Hello there everyone" });
    vi.mocked(fetchCaptionCues).mockResolvedValue([cue(1, 2, "Hello all")]);
    act(() => showEpisode(PATH));
    expect(
      screen.getByRole("img", { name: "Hello there everyone" }),
    ).toBeInTheDocument();
    await screen.findByRole("img", { name: "Hello all" });
    expect(fetchCaptionCues).toHaveBeenCalledTimes(2);
  });

  it("follows an edit of a name title, which only the history shows", async () => {
    render(<MonitorCaptions projectPath={PATH} aspect="16:9" />);
    await screen.findByRole("img", { name: "Hello there everyone" });
    vi.mocked(fetchCaptionCues).mockResolvedValue([
      { ...cue(1, 2, "Hello there", "everyone"), margin_v: 240 },
    ]);
    const project = useDawStore.getState().project ?? minimalProject();
    act(() =>
      useDawStore.setState({
        project: {
          ...project,
          history: {
            ...project.history,
            head_id: "h2" as HistoryEntryId,
            edit_head_id: "h2" as HistoryEntryId,
          },
        },
      }),
    );
    await waitFor(() =>
      expect(drawCaptionPicture).toHaveBeenLastCalledWith(
        PATH,
        "16:9",
        expect.objectContaining({ margin_v: 240 }),
        expect.anything(),
      ),
    );
  });

  it("asks once more when the host can't answer", async () => {
    vi.mocked(fetchCaptionCues).mockRejectedValueOnce(new Error("offline"));
    render(<MonitorCaptions projectPath={PATH} aspect="16:9" />);
    await screen.findByRole("img", undefined, { timeout: 4000 });
    expect(fetchCaptionCues).toHaveBeenCalledTimes(2);
  });

  it("drops the captions when the times after an edit can't be read", async () => {
    render(<MonitorCaptions projectPath={PATH} aspect="16:9" />);
    await screen.findByRole("img", { name: "Hello there everyone" });
    vi.mocked(fetchCaptionCues).mockRejectedValueOnce(new Error("offline"));
    act(() => showEpisode(PATH));
    await waitFor(() => expect(screen.queryByRole("img")).toBeNull());
    act(() => showEpisode(PATH));
    await screen.findByRole("img", { name: "Hello there everyone" });
  });

  it("stays at a fixed moment", async () => {
    render(
      <MonitorCaptions projectPath={PATH} aspect="16:9" playheadSec={4.2} />,
    );
    await screen.findByRole("img", { name: "Welcome" });
  });

  it("lets go of its pictures when it closes", async () => {
    const { unmount } = render(
      <MonitorCaptions projectPath={PATH} aspect="16:9" />,
    );
    await screen.findByRole("img");
    await waitFor(() => expect(URL.createObjectURL).toHaveBeenCalledTimes(2));
    unmount();
    expect(URL.revokeObjectURL).toHaveBeenCalledTimes(2);
  });

  it("draws a caption again when only the style changes", async () => {
    render(<MonitorCaptions projectPath={PATH} aspect="9:16" />);
    await screen.findByRole("img");
    vi.mocked(drawCaptionPicture).mockClear();
    act(() => {
      moveProgram({
        captions: { enabled: true, style_id: "clean", max_lines: 2 },
      });
    });
    await waitFor(() => expect(drawCaptionPicture).toHaveBeenCalled());
  });
});
