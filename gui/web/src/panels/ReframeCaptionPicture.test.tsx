import { act, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { drawCaptionPicture, fetchCaptionCues } from "../api";
import { useDawStore } from "../state/dawStore";
import { moveProgram, showEpisode } from "../test/videoReframeFixtures";
import type { CaptionsDraft } from "../video/captionPreview";
import { ReframeCaptionPicture } from "./ReframeCaptionPicture";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  drawCaptionPicture: vi.fn(),
  fetchCaptionCues: vi.fn(),
}));

const PATH = "/episodes/ep/episode.sharecut";
const DRAFT: CaptionsDraft = {
  enabled: true,
  styleId: "default",
  maxLines: 2,
  fmt: "ass",
  highlightActiveWord: false,
};
const cue = (start_sec: number, line: string) => ({
  start_sec,
  end_sec: start_sec + 1,
  lines: [line],
  margin_v: 0,
});
const onMissed = vi.fn();
const picture = (fromSec: number, captions: CaptionsDraft = DRAFT) => (
  <ReframeCaptionPicture
    projectPath={PATH}
    aspect="9:16"
    fromSec={fromSec}
    captions={captions}
    onMissed={onMissed}
  />
);

describe("ReframeCaptionPicture", () => {
  beforeEach(() => {
    let made = 0;
    URL.createObjectURL = vi.fn(() => `blob:${++made}`);
    URL.revokeObjectURL = vi.fn();
    vi.mocked(fetchCaptionCues).mockResolvedValue([
      cue(1, "Hello"),
      cue(8, "Welcome"),
    ]);
    vi.mocked(drawCaptionPicture).mockResolvedValue(new Blob(["png"]));
    showEpisode(PATH);
  });
  afterEach(() => {
    vi.clearAllMocks();
    act(() => useDawStore.setState({ project: null, projectPath: "" }));
  });

  it("shows the shot's caption, and keeps the picture until another style is drawn", async () => {
    const { rerender } = render(picture(5));
    expect(await screen.findByRole("img", { name: "Welcome" })).toHaveAttribute(
      "src",
      "blob:1",
    );
    let done = (_: Blob) => {};
    vi.mocked(drawCaptionPicture).mockReturnValue(
      new Promise((resolve) => {
        done = resolve;
      }),
    );
    rerender(picture(5, { ...DRAFT, styleId: "clean" }));
    await waitFor(() =>
      expect(drawCaptionPicture).toHaveBeenLastCalledWith(
        PATH,
        "9:16",
        expect.objectContaining({ style_id: "clean" }),
        expect.anything(),
      ),
    );
    expect(screen.getByRole("img")).toHaveAttribute("src", "blob:1");
    await act(async () => done(new Blob(["png"])));
    expect(screen.getByRole("img")).toHaveAttribute("src", "blob:2");
  });

  it("is drawn again in new colors or a new font, and stays through any other change", async () => {
    const own = { text: "#112233", box: "#445566", highlight: "#778899" };
    await act(async () => moveProgram({ colors: own }));
    render(picture(5));
    expect(await screen.findByRole("img")).toHaveAttribute("src", "blob:1");
    await act(async () => moveProgram({ colors: { ...own } }));
    expect(screen.getByRole("img")).toHaveAttribute("src", "blob:1");
    await act(async () => moveProgram({ colors: { ...own, text: "#FF0000" } }));
    await waitFor(() =>
      expect(screen.getByRole("img")).toHaveAttribute("src", "blob:2"),
    );
    expect(drawCaptionPicture).toHaveBeenCalledTimes(2);
    await act(async () =>
      moveProgram({ colors: { ...own, text: "#FF0000" }, font: "nunito" }),
    );
    await waitFor(() =>
      expect(screen.getByRole("img")).toHaveAttribute("src", "blob:3"),
    );
  });

  it("draws a style only with the lines it has in that style", async () => {
    vi.mocked(fetchCaptionCues).mockImplementation(async (_, __, tried) => [
      cue(1, tried?.style_id === "bold" ? "HELLO" : "Hello there"),
    ]);
    const { rerender } = render(picture(0));
    await screen.findByRole("img", { name: "Hello there" });
    rerender(picture(0, { ...DRAFT, styleId: "bold" }));
    // The picture of before stands in under the new words until the next one is asked for.
    await screen.findByRole("img", { name: "HELLO" });
    await waitFor(() => expect(drawCaptionPicture).toHaveBeenCalledTimes(2));
    expect(
      vi
        .mocked(drawCaptionPicture)
        .mock.calls.map(([, , { lines, style_id }]) => [style_id, ...lines]),
    ).toEqual([
      ["default", "Hello there"],
      ["bold", "HELLO"],
    ]);
  });

  it("shows a sample where the show has no words", async () => {
    vi.mocked(fetchCaptionCues).mockResolvedValue([]);
    render(picture(0));
    expect(
      await screen.findByAltText("Captions look like this"),
    ).toBeInTheDocument();
    expect(onMissed).not.toHaveBeenCalledWith(true);
  });

  it("says when a style can't be drawn, and doesn't show the one before for it", async () => {
    const { rerender } = render(picture(0));
    await screen.findByRole("img", { name: "Hello" });
    vi.mocked(drawCaptionPicture).mockRejectedValue(new Error("no libass"));
    rerender(picture(0, { ...DRAFT, styleId: "clean" }));
    await waitFor(() => expect(onMissed).toHaveBeenLastCalledWith(true));
    expect(screen.queryByRole("img")).toBeNull();
    rerender(picture(0));
    await screen.findByRole("img", { name: "Hello" });
    // The report follows the picture in an effect, which a slow run lands later.
    await waitFor(() => expect(onMissed).toHaveBeenLastCalledWith(false));
  });

  it("says when the captions can't be read", async () => {
    vi.mocked(fetchCaptionCues).mockRejectedValue(new Error("offline"));
    const { unmount } = render(picture(0));
    await waitFor(() => expect(onMissed).toHaveBeenLastCalledWith(true));
    unmount();
    expect(onMissed).toHaveBeenLastCalledWith(false);
  });
});
