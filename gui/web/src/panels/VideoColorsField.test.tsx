import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { submitDocumentCommand } from "../api";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import {
  moveProgram,
  pictureHost,
  showEpisode,
} from "../test/videoReframeFixtures";
import { USUAL_VIDEO_COLORS } from "../video/videoColors";
import { VideoColorsField } from "./VideoColorsField";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  submitDocumentCommand: vi.fn(),
}));

const PATH = "/episodes/ep/episode.sharecut";
const OWN = { text: "#112233", box: "#445566", highlight: "#778899" };
const host = vi.mocked(submitDocumentCommand);
const sent = () => host.mock.calls.map(([path, , payload]) => [path, payload]);
const input = (name: string) => screen.getByLabelText<HTMLInputElement>(name);
const text = () => input("Text");
const shade = (at: HTMLInputElement, value: string) =>
  fireEvent.input(at, { target: { value } });
/** A drag in the picker: many shades, then the one it ends on. */
function drag(at: HTMLInputElement, ...shades: string[]) {
  for (const value of shades) shade(at, value);
  at.dispatchEvent(new Event("change", { bubbles: true }));
}
/** Saves wait until `answer` is called. */
function slowHost() {
  const waiting: (() => void)[] = [];
  host.mockImplementation(async (path, type, payload) => {
    await new Promise<void>((resolve) => waiting.push(resolve));
    return pictureHost(path, type, payload);
  });
  return async () => {
    await waitFor(() => expect(waiting).not.toHaveLength(0));
    await act(async () => waiting.shift()?.());
  };
}

describe("VideoColorsField", () => {
  beforeEach(() => {
    host.mockImplementation(pictureHost);
    showEpisode(PATH);
  });
  afterEach(() => {
    vi.clearAllMocks();
    useDawStore.setState({ project: null, projectPath: "" });
  });

  it("shows every shade of a drag and saves the last one", async () => {
    const { container } = render(<VideoColorsField />);
    expect(text()).toHaveValue("#ffffff");
    shade(text(), "#ffee00");
    expect(text()).toHaveValue("#ffee00");
    // A color panel may call each shade a change.
    drag(text(), "#ffcc00");
    drag(text(), "#ffbb00", "#ffaa00");
    await waitFor(() => expect(sent()).toEqual([[PATH, { text: "#FFAA00" }]]));
    expect(text()).toHaveValue("#ffaa00");
    await expectNoA11yViolations(container);
  });

  it("follows Undo after a save", async () => {
    render(<VideoColorsField />);
    drag(text(), "#ff0000");
    await waitFor(() =>
      expect(useDawStore.getState().project?.video?.colors.text).toBe(
        "#FF0000",
      ),
    );
    await act(async () => moveProgram({ colors: USUAL_VIDEO_COLORS }));
    expect(text()).toHaveValue("#ffffff");
  });

  it("goes back to the usual colors, and Undo brings the own ones back", async () => {
    render(<VideoColorsField />);
    const usual = screen.getByRole("button", { name: "Use the usual colors" });
    expect(usual).toBeDisabled();
    await act(async () => moveProgram({ colors: OWN }));
    expect(text()).toHaveValue("#112233");
    await userEvent.click(usual);
    await waitFor(() => expect(sent()).toEqual([[PATH, { clear: true }]]));
    await waitFor(() => expect(usual).toBeDisabled());
    await act(async () => moveProgram({ colors: OWN }));
    expect(text()).toHaveValue("#112233");
    expect(usual).toBeEnabled();
  });

  it("saves a color put back while its change is still being saved", async () => {
    const answer = slowHost();
    render(<VideoColorsField />);
    drag(text(), "#ff0000");
    await waitFor(() => expect(sent()).toHaveLength(1));
    drag(text(), "#ffffff");
    await answer();
    expect(text()).toHaveValue("#ffffff");
    await waitFor(() => expect(sent()).toHaveLength(2));
    await answer();
    expect(useDawStore.getState().project?.video?.colors).toEqual(
      USUAL_VIDEO_COLORS,
    );
    expect(text()).toHaveValue("#ffffff");
  });

  it("leaves a drag alone when an earlier change lands", async () => {
    const answer = slowHost();
    render(<VideoColorsField />);
    drag(text(), "#ff0000");
    shade(input("Box behind it"), "#00ff00");
    await answer();
    expect(input("Box behind it")).toHaveValue("#00ff00");
    expect(text()).toHaveValue("#ff0000");
    drag(input("Box behind it"), "#00ee00");
    await answer();
    expect(sent()).toEqual([
      [PATH, { text: "#FF0000" }],
      [PATH, { box: "#00EE00" }],
    ]);
  });

  it("doesn't save the shades of a drag that goes on during a save", async () => {
    vi.useFakeTimers();
    try {
      render(<VideoColorsField />);
      host.mockImplementation(async (path, type, payload) => {
        await new Promise((resolve) => setTimeout(resolve, 100));
        return pictureHost(path, type, payload);
      });
      drag(text(), "#ff0000");
      await act(() => vi.advanceTimersByTimeAsync(310));
      for (let at = 10; at < 40; at += 1) {
        drag(text(), `#ff00${at}`);
        await act(() => vi.advanceTimersByTimeAsync(30));
      }
      await act(() => vi.advanceTimersByTimeAsync(1000));
      expect(sent()).toEqual([
        [PATH, { text: "#FF0000" }],
        [PATH, { text: "#FF0039" }],
      ]);
    } finally {
      vi.useRealTimers();
    }
  });

  it("puts a refused color back and says why, also with a newer change waiting", async () => {
    let refuse = (_: Error) => {};
    host.mockImplementationOnce(
      () =>
        new Promise((_, reject) => {
          refuse = reject;
        }),
    );
    render(<VideoColorsField />);
    drag(text(), "#112233");
    await waitFor(() => expect(sent()).toHaveLength(1));
    drag(input("Box behind it"), "#00ff00");
    refuse(new Error("Disk full"));
    expect(await screen.findByRole("alert")).toHaveTextContent("Disk full");
    expect(text()).toHaveValue("#ffffff");
    await waitFor(() =>
      expect(sent().at(-1)).toEqual([PATH, { box: "#00FF00" }]),
    );
    await waitFor(() =>
      expect(useDawStore.getState().project?.video?.colors.box).toBe("#00FF00"),
    );
    expect(screen.getByRole("alert")).toHaveTextContent("Disk full");
  });

  it("saves a pick in its own show when another one is opened right after", async () => {
    render(<VideoColorsField />);
    drag(text(), "#ff0000");
    await act(async () => showEpisode("/episodes/other/episode.sharecut"));
    drag(text(), "#00ff00");
    await waitFor(() =>
      expect(sent()).toEqual([
        [PATH, { text: "#FF0000" }],
        ["/episodes/other/episode.sharecut", { text: "#00FF00" }],
      ]),
    );
    await act(async () => showEpisode(PATH));
    expect(text()).toHaveValue("#ffffff");
  });

  it("keeps a color waiting offline in its own show", async () => {
    host.mockResolvedValue({ queued: true });
    render(<VideoColorsField />);
    drag(text(), "#ff0000");
    await waitFor(() => expect(sent()).toHaveLength(1));
    await waitFor(() => expect(text()).toHaveValue("#ff0000"));
    await act(async () => showEpisode("/episodes/other/episode.sharecut"));
    expect(text()).toHaveValue("#ffffff");
  });

  it("saves a pick when its tab closes right after", async () => {
    const { unmount } = render(<VideoColorsField />);
    drag(text(), "#ff0000");
    unmount();
    await waitFor(() => expect(sent()).toEqual([[PATH, { text: "#FF0000" }]]));
  });

  it("says when the text can't be read on the box", () => {
    render(<VideoColorsField />);
    expect(screen.queryByText(/hard to read/)).toBeNull();
    shade(text(), "#0f172a");
    expect(screen.getByRole("status")).toHaveTextContent(/hard to read/);
  });
});
