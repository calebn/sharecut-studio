import { isTauri } from "@tauri-apps/api/core";
import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { listExportedFiles, revealExportedFile } from "../api";
import { expectNoA11yViolations } from "../test/a11y";
import { captionFile } from "../test/videoReframeFixtures";
import { ReframeCaptionFile } from "./ReframeCaptionFile";

vi.mock("@tauri-apps/api/core", async (importOriginal) => ({
  ...(await importOriginal<typeof import("@tauri-apps/api/core")>()),
  isTauri: vi.fn(() => false),
}));
vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  listExportedFiles: vi.fn(),
  revealExportedFile: vi.fn(async () => undefined),
}));

const PATH = "/show/episode.sharecut";
const FILE = captionFile({
  fmt: "srt",
  output_relpath: "export/Tea captions.srt",
});

beforeEach(() => {
  vi.clearAllMocks();
  vi.mocked(isTauri).mockReturnValue(false);
});

describe("ReframeCaptionFile", () => {
  it("says only that the file is ready, and downloads it in a browser", async () => {
    const { container, rerender } = render(
      <ReframeCaptionFile projectPath={PATH} file={null} />,
    );
    const status = screen.getByRole("status");
    expect(status).toBeEmptyDOMElement();
    expect(screen.queryByRole("button")).toBeNull();
    rerender(<ReframeCaptionFile projectPath={PATH} file={FILE} />);
    expect(status).toHaveTextContent(/^Caption file ready: 14 captions\.$/);
    await expectNoA11yViolations(container);

    vi.mocked(listExportedFiles).mockResolvedValue({
      files: [
        {
          id: "Tea captions.srt",
          name: "Tea captions.srt",
          kind: "video",
          label: "Captions, SRT",
          bytes: 120,
          current: true,
          ticket: "t1",
        },
      ],
      archive: null,
      folder: null,
      lastExportedAt: null,
    });
    const taken: string[] = [];
    vi.spyOn(HTMLAnchorElement.prototype, "click").mockImplementation(function (
      this: HTMLAnchorElement,
    ) {
      taken.push(`${this.download} ${new URL(this.href).pathname}`);
    });
    const download = screen.getByRole("button", {
      name: "Download: Tea captions.srt",
    });
    expect(download).toHaveTextContent(/^Download$/);
    await userEvent.click(download);
    expect(taken).toEqual([
      "Tea captions.srt /api/export/files/Tea%20captions.srt",
    ]);
    expect(revealExportedFile).not.toHaveBeenCalled();

    rerender(
      <ReframeCaptionFile
        projectPath={PATH}
        file={captionFile({ cue_count: 1 })}
      />,
    );
    expect(status).toHaveTextContent("Caption file ready: 1 caption.");
  });

  it("shows the file in its folder in the desktop window", async () => {
    vi.mocked(isTauri).mockReturnValue(true);
    render(<ReframeCaptionFile projectPath={PATH} file={FILE} />);
    const show = screen.getByRole("button", {
      name: "Show in folder: Tea captions.srt",
    });
    expect(show).toHaveTextContent(/^Show in folder$/);
    await userEvent.click(show);
    expect(revealExportedFile).toHaveBeenCalledExactlyOnceWith(
      PATH,
      "Tea captions.srt",
    );
    expect(listExportedFiles).not.toHaveBeenCalled();
  });
});
