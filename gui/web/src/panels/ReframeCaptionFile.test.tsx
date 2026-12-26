import { isTauri } from "@tauri-apps/api/core";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject } from "../test/fixtures";
import { renderedCaptions } from "../test/videoReframeFixtures";
import { shareOrSave } from "../utils/shareOrSave";
import { ReframeCaptionFile } from "./ReframeCaptionFile";

vi.mock("@tauri-apps/api/core", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@tauri-apps/api/core")>()),
  isTauri: vi.fn(() => false),
}));
vi.mock("../utils/shareOrSave", () => ({ shareOrSave: vi.fn() }));

beforeEach(() => {
  vi.mocked(isTauri).mockReturnValue(false);
  vi.mocked(shareOrSave).mockReset();
  const project = minimalProject();
  useDawStore.setState({
    project: { ...project, meta: { ...project.meta, name: "Tea: part 1/2" } },
  });
});

describe("ReframeCaptionFile", () => {
  it("says only that the file is ready, and saves it under the show's name", async () => {
    const file = renderedCaptions({ fmt: "srt", text: "1\n00:00 --> 00:01" });
    const { container, rerender } = render(<ReframeCaptionFile file={null} />);
    const status = screen.getByRole("status");
    expect(status).toBeEmptyDOMElement();
    rerender(<ReframeCaptionFile file={file} />);
    expect(status).toHaveTextContent(/^Caption file ready: 14 captions\.$/);
    expect(container).not.toHaveTextContent("00:00");
    expect(container).not.toHaveTextContent("deadbeef");
    await expectNoA11yViolations(container);

    await userEvent.click(screen.getByRole("button", { name: "Download" }));
    const handed = vi.mocked(shareOrSave).mock.lastCall?.[0];
    expect(handed?.filename).toBe("Tea- part 1-2 captions.srt");
    expect(await handed?.blob.text()).toBe(file.text);

    rerender(<ReframeCaptionFile file={renderedCaptions({ cue_count: 1 })} />);
    expect(status).toHaveTextContent("Caption file ready: 1 caption.");
  });

  it("offers no file without words, and says when one was not saved", async () => {
    const { rerender } = render(
      <ReframeCaptionFile file={renderedCaptions({ cue_count: 0 })} />,
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "There are no words to caption yet. Transcribe the episode first.",
    );
    expect(screen.queryByRole("button")).toBeNull();

    vi.mocked(shareOrSave).mockRejectedValue(new Error("disk"));
    rerender(<ReframeCaptionFile file={renderedCaptions()} />);
    await userEvent.click(screen.getByRole("button", { name: "Download" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Couldn't save the caption file. Try again.",
    );
  });

  it("copies the captions in the desktop window, which can't download", async () => {
    vi.mocked(isTauri).mockReturnValue(true);
    const user = userEvent.setup();
    const say = vi.fn();
    useDawStore.setState({ announceStatus: say });
    const file = renderedCaptions();
    render(<ReframeCaptionFile file={file} />);
    await user.click(screen.getByRole("button", { name: "Copy captions" }));
    expect(await navigator.clipboard.readText()).toBe(file.text);
    expect(shareOrSave).not.toHaveBeenCalled();
    expect(say).toHaveBeenCalledExactlyOnceWith(
      "Captions copied. Paste them into a text file.",
    );
  });
});
