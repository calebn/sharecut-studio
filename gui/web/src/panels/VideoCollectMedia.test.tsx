import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  collectVideoMedia,
  type VideoCameraResponse,
  type VideoCollectResponse,
} from "../api";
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

function cameras(outsideSources: readonly string[]): VideoCameraResponse[] {
  return [
    videoCamera({
      media: [
        ...outsideSources.map((source, i) =>
          videoCameraMedia({
            media_id: `m${i}`,
            source_id: source,
            storage_mode: "reference",
            outside_project: true,
          }),
        ),
        videoCameraMedia({
          media_id: "m-in",
          source_id: "in",
          storage_mode: "copy",
          outside_project: false,
        }),
      ],
    }),
  ];
}

type Props = Parameters<typeof VideoCollectMedia>[0];

function renderCollect(overrides: Partial<Props> = {}) {
  const props: Props = {
    projectPath: PROJECT_PATH,
    cameras: cameras(["src-a"]),
    busy: false,
    onWorkingChange: vi.fn(),
    onCollected: vi.fn(async () => {}),
    ...overrides,
  };
  const tree = (next: Partial<Props>) => (
    <section aria-label="Video cameras">
      <VideoCollectMedia {...props} {...next} />
    </section>
  );
  const view = render(tree({}));
  return {
    ...props,
    rerender: (next: Partial<Props>) => view.rerender(tree(next)),
    unmount: view.unmount,
  };
}

beforeEach(() => {
  vi.clearAllMocks();
});

describe("VideoCollectMedia", () => {
  it("shows nothing when every camera file is inside the project", () => {
    renderCollect({ cameras: cameras([]) });
    expect(screen.queryByRole("group", { name: "Collect media" })).toBeNull();
  });

  it("counts each source file once", () => {
    renderCollect({ cameras: cameras(["src-a", "src-a", "src-b"]) });
    expect(
      screen.getByText("2 files kept outside the project folder."),
    ).toBeInTheDocument();
  });

  it("plans first, and copies only the confirmed plan", async () => {
    const user = userEvent.setup();
    vi.mocked(collectVideoMedia)
      .mockResolvedValueOnce(
        collectResult({ would_collect: 1, bytes_to_copy: 2_097_152 }),
      )
      .mockResolvedValueOnce(
        collectResult({ apply: true, collected: 1, bytes_copied: 2_097_152 }),
      );
    const { onCollected, onWorkingChange } = renderCollect();

    await user.click(screen.getByRole("button", { name: "Collect media" }));
    expect(collectVideoMedia).toHaveBeenLastCalledWith(
      expect.objectContaining({ projectPath: PROJECT_PATH, apply: false }),
    );
    expect(
      await screen.findByText(/^Copy 1 file \(.+\) into the project\?/),
    ).toBeInTheDocument();
    expect(onCollected).not.toHaveBeenCalled();
    expect(onWorkingChange).toHaveBeenNthCalledWith(1, true);
    expect(onWorkingChange).toHaveBeenNthCalledWith(2, false);

    await user.click(screen.getByRole("button", { name: "Copy into project" }));
    expect(collectVideoMedia).toHaveBeenLastCalledWith(
      expect.objectContaining({
        apply: true,
        expectFiles: 1,
        expectBytes: 2_097_152,
      }),
    );
    expect(await screen.findByRole("status")).toHaveTextContent(
      /^Copied 1 file \(.+\) into the project\.$/,
    );
    expect(onCollected).toHaveBeenCalledTimes(1);
  });

  it("drops a shown plan when the camera files change", async () => {
    const user = userEvent.setup();
    vi.mocked(collectVideoMedia).mockResolvedValueOnce(
      collectResult({ would_collect: 1, bytes_to_copy: 10 }),
    );
    const view = renderCollect();
    await user.click(screen.getByRole("button", { name: "Collect media" }));
    expect(
      await screen.findByRole("button", { name: "Copy into project" }),
    ).toBeInTheDocument();
    view.rerender({ cameras: cameras(["src-a", "src-b"]) });
    expect(
      screen.queryByRole("button", { name: "Copy into project" }),
    ).toBeNull();
    expect(
      screen.getByText("2 files kept outside the project folder."),
    ).toBeInTheDocument();
  });

  it("frees the panel when it unmounts mid-request", async () => {
    const user = userEvent.setup();
    vi.mocked(collectVideoMedia).mockImplementationOnce(
      ({ signal }) =>
        new Promise((_resolve, reject) => {
          signal?.addEventListener("abort", () =>
            reject(new DOMException("aborted", "AbortError")),
          );
        }),
    );
    const view = renderCollect();
    await user.click(screen.getByRole("button", { name: "Collect media" }));
    expect(view.onWorkingChange).toHaveBeenLastCalledWith(true);
    view.unmount();
    await waitFor(() =>
      expect(view.onWorkingChange).toHaveBeenLastCalledWith(false),
    );
  });

  it("waits while another camera action runs", () => {
    renderCollect({ busy: true });
    expect(
      screen.getByRole("button", { name: "Collect media" }),
    ).toBeDisabled();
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

  it("names why files would be skipped, in the plan", async () => {
    const user = userEvent.setup();
    vi.mocked(collectVideoMedia).mockResolvedValueOnce(
      collectResult({
        would_collect: 1,
        bytes_to_copy: 10,
        offline: 1,
        failures: 2,
        items: [
          { path: "a.mov", status: "would_collect", bytes: 10 },
          { path: "b.mov", status: "offline", bytes: 0 },
          { path: "c.mov", status: "changed", bytes: 5 },
        ],
      }),
    );
    renderCollect();
    await user.click(screen.getByRole("button", { name: "Collect media" }));
    expect(
      await screen.findByText(
        /Skipped: 1 file offline \(relink first\), 1 file changed since import\.$/,
      ),
    ).toBeInTheDocument();
  });

  it("explains a plan that cannot fit on disk, with nothing to confirm", async () => {
    const user = userEvent.setup();
    vi.mocked(collectVideoMedia).mockResolvedValueOnce(
      collectResult({
        failures: 1,
        items: [{ path: "a.mov", status: "no_space", bytes: 10 }],
      }),
    );
    renderCollect();
    await user.click(screen.getByRole("button", { name: "Collect media" }));
    expect(
      await screen.findByText(
        "Skipped: 1 file too big for the free disk space.",
      ),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Copy into project" }),
    ).toBeNull();
  });

  it("shows the server's message when the request fails", async () => {
    const user = userEvent.setup();
    vi.mocked(collectVideoMedia).mockRejectedValueOnce(
      new Error("The files to collect changed since the plan was shown."),
    );
    renderCollect();
    await user.click(screen.getByRole("button", { name: "Collect media" }));
    expect(
      await screen.findByText(
        "The files to collect changed since the plan was shown.",
      ),
    ).toBeInTheDocument();
  });

  it("has no accessibility violations inside the panel's section", async () => {
    renderCollect();
    await expectNoA11yViolations(document.body);
  });
});
