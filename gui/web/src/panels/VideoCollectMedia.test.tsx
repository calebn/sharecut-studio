import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { collectVideoMedia, type VideoCollectResponse } from "../api";
import { expectNoA11yViolations } from "../test/a11y";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import { VideoCollectMedia } from "./VideoCollectMedia";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  collectVideoMedia: vi.fn(),
}));

const PROJECT_PATH = "/episodes/ep-12/episode.sharecut";

function collectResult(
  overrides: Partial<VideoCollectResponse> = {},
): VideoCollectResponse {
  return {
    apply: false,
    would_collect: 0,
    collected: 0,
    inside: 0,
    offline: 0,
    failures: 0,
    bytes_to_copy: 0,
    bytes_copied: 0,
    free_bytes: 10_000_000_000,
    items: [],
    ...overrides,
  };
}

const referenced = [
  videoCamera({
    media: [
      videoCameraMedia({ media_id: "m1", storage_mode: "reference" }),
      videoCameraMedia({ media_id: "m2", storage_mode: "copy" }),
    ],
  }),
];

function renderCollect(onCollected = vi.fn(async () => {})) {
  render(
    <VideoCollectMedia
      projectPath={PROJECT_PATH}
      cameras={referenced}
      busy={false}
      onCollected={onCollected}
    />,
  );
  return onCollected;
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("VideoCollectMedia", () => {
  it("shows nothing when every camera file is inside the project", () => {
    const { container } = render(
      <VideoCollectMedia
        projectPath={PROJECT_PATH}
        cameras={[
          videoCamera({ media: [videoCameraMedia({ storage_mode: "copy" })] }),
        ]}
        busy={false}
        onCollected={vi.fn(async () => {})}
      />,
    );
    expect(container).toBeEmptyDOMElement();
  });

  it("plans first, and copies only after the host confirms", async () => {
    const user = userEvent.setup();
    vi.mocked(collectVideoMedia)
      .mockResolvedValueOnce(
        collectResult({ would_collect: 1, bytes_to_copy: 2_097_152 }),
      )
      .mockResolvedValueOnce(
        collectResult({ apply: true, collected: 1, bytes_copied: 2_097_152 }),
      );
    const onCollected = renderCollect();

    expect(
      screen.getByText("1 file kept outside the project folder."),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Collect media" }));
    expect(collectVideoMedia).toHaveBeenLastCalledWith(
      expect.objectContaining({ projectPath: PROJECT_PATH, apply: false }),
    );
    expect(
      await screen.findByText(/Copy 1 file \(.+\) into the project\?/),
    ).toBeInTheDocument();
    expect(onCollected).not.toHaveBeenCalled();

    await user.click(screen.getByRole("button", { name: "Copy into project" }));
    expect(collectVideoMedia).toHaveBeenLastCalledWith(
      expect.objectContaining({ apply: true }),
    );
    expect(await screen.findByRole("status")).toHaveTextContent(
      /Copied 1 file \(.+\) into the project\./,
    );
    expect(onCollected).toHaveBeenCalledTimes(1);
  });

  it("cancel drops the plan without copying", async () => {
    const user = userEvent.setup();
    vi.mocked(collectVideoMedia).mockResolvedValueOnce(
      collectResult({ would_collect: 1, bytes_to_copy: 10 }),
    );
    renderCollect();
    await user.click(screen.getByRole("button", { name: "Collect media" }));
    await user.click(await screen.findByRole("button", { name: "Cancel" }));
    expect(
      screen.getByRole("button", { name: "Collect media" }),
    ).toBeInTheDocument();
    expect(collectVideoMedia).toHaveBeenCalledTimes(1);
  });

  it("explains an offline original instead of offering a copy", async () => {
    const user = userEvent.setup();
    vi.mocked(collectVideoMedia).mockResolvedValueOnce(
      collectResult({ offline: 1, failures: 1 }),
    );
    renderCollect();
    await user.click(screen.getByRole("button", { name: "Collect media" }));
    expect(await screen.findByRole("status")).toHaveTextContent(
      "1 file offline: relink, then collect again.",
    );
    expect(
      screen.queryByRole("button", { name: "Copy into project" }),
    ).toBeNull();
  });

  it("shows a readable error when the request fails", async () => {
    const user = userEvent.setup();
    vi.mocked(collectVideoMedia).mockRejectedValueOnce(new Error("boom"));
    renderCollect();
    await user.click(screen.getByRole("button", { name: "Collect media" }));
    await waitFor(() =>
      expect(
        screen.getByText(/boom|Couldn't collect media/),
      ).toBeInTheDocument(),
    );
  });

  it("has no accessibility violations inside the panel's section", async () => {
    render(
      <section aria-label="Video cameras">
        <VideoCollectMedia
          projectPath={PROJECT_PATH}
          cameras={referenced}
          busy={false}
          onCollected={vi.fn(async () => {})}
        />
      </section>,
    );
    await expectNoA11yViolations(document.body);
  });
});
