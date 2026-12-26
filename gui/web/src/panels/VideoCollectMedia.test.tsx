import { act, render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  cancelPipelineRun,
  followJobToOk,
  JobCancelledError,
  planVideoCollect,
  startVideoCollect,
  type VideoCameraResponse,
  type VideoCollectCountsResponse,
} from "../api";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { pipelineJobSnapshot } from "../test/fixtures";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import { VideoCollectMedia } from "./VideoCollectMedia";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  planVideoCollect: vi.fn(),
  startVideoCollect: vi.fn(),
  followJobToOk: vi.fn(),
  cancelPipelineRun: vi.fn(),
}));

const PROJECT_PATH = "/episodes/ep-12/episode.sharecut";

function collectResult(
  overrides: Partial<VideoCollectCountsResponse> = {},
): VideoCollectCountsResponse {
  return {
    apply: false,
    would_collect: 0,
    collected: 0,
    inside: 0,
    offline: 0,
    changed: 0,
    not_file: 0,
    no_space: 0,
    failed: 0,
    failures: 0,
    bytes_to_copy: 0,
    bytes_copied: 0,
    free_bytes: 10_000_000_000,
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

const job = pipelineJobSnapshot({
  id: "c1",
  kind: "video_collect",
  project_path: PROJECT_PATH,
  status: "running",
  message: "Copying file 1 of 2",
  current: 1200,
  total: 4000,
});

/** The copy runs until the test ends it, as the job's own stream does in the app. */
function holdCopy() {
  let settle: {
    readonly resolve: (done: typeof job) => void;
    readonly reject: (error: unknown) => void;
  };
  vi.mocked(startVideoCollect).mockResolvedValue(job);
  vi.mocked(followJobToOk).mockImplementation(
    () =>
      new Promise((resolve, reject) => {
        settle = { resolve, reject };
      }),
  );
  return {
    end: async (last: Partial<typeof job>) => {
      const done = { ...job, ...last };
      await act(async () => {
        useDawStore.setState({ videoJob: done });
        if (done.status === "ok") settle.resolve(done);
        else settle.reject(new JobCancelledError(done, "Cancelled"));
      });
    },
  };
}

async function confirmCopy(user: ReturnType<typeof userEvent.setup>) {
  vi.mocked(planVideoCollect).mockResolvedValueOnce(
    collectResult({ would_collect: 2, bytes_to_copy: 4_000_000_000 }),
  );
  await user.click(screen.getByRole("button", { name: "Collect media" }));
  await user.click(
    await screen.findByRole("button", { name: "Copy into project" }),
  );
  await screen.findByText("Copying media into the project");
}

beforeEach(() => {
  vi.clearAllMocks();
  useDawStore.setState({ projectPath: PROJECT_PATH, videoJob: null });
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

  it("plans first, and copies the confirmed plan with its progress", async () => {
    const user = userEvent.setup();
    const copy = holdCopy();
    const { onCollected, onWorkingChange } = renderCollect();
    await confirmCopy(user);
    expect(planVideoCollect).toHaveBeenCalledTimes(1);
    expect(startVideoCollect).toHaveBeenCalledWith(
      expect.objectContaining({
        projectPath: PROJECT_PATH,
        expectFiles: 2,
        expectBytes: 4_000_000_000,
      }),
    );
    expect(
      screen.getByText(/Copying file 1 of 2 · 1200\/4000 MB/),
    ).toBeVisible();
    expect(
      screen.queryByRole("button", { name: "Copy into project" }),
    ).toBeNull();
    expect(onWorkingChange).toHaveBeenLastCalledWith(true);
    expect(onCollected).not.toHaveBeenCalled();
    await expectNoA11yViolations(document.body);

    await copy.end({
      status: "ok",
      result: {
        ...collectResult({
          apply: true,
          collected: 2,
          bytes_copied: 4_000_000_000,
        }),
      },
    });
    expect(screen.getByRole("status")).toHaveTextContent(
      "Copied 2 files (4.0 GB) into the project.",
    );
    expect(onCollected).toHaveBeenCalled();
    expect(onWorkingChange).toHaveBeenLastCalledWith(false);
  });

  it("cancels the copy and says that nothing changed", async () => {
    const user = userEvent.setup();
    const copy = holdCopy();
    renderCollect();
    await confirmCopy(user);
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(cancelPipelineRun).toHaveBeenCalledWith("c1");
    await copy.end({ status: "cancelled" });
    expect(screen.getByRole("status")).toHaveTextContent(
      "Cancelled. Nothing was copied into the project.",
    );
    expect(screen.getByRole("button", { name: "Collect media" })).toBeEnabled();
  });

  it("shows a copy that an earlier visit started, and reloads when it ends", () => {
    useDawStore.setState({ videoJob: job });
    const { onCollected, onWorkingChange } = renderCollect();
    expect(screen.getByText("Copying media into the project")).toBeVisible();
    expect(onWorkingChange).toHaveBeenLastCalledWith(true);
    act(() => useDawStore.setState({ videoJob: { ...job, status: "ok" } }));
    expect(onCollected).toHaveBeenCalledTimes(1);
    expect(onWorkingChange).toHaveBeenLastCalledWith(false);
  });

  it("drops a shown plan when the camera files change", async () => {
    const user = userEvent.setup();
    vi.mocked(planVideoCollect).mockResolvedValueOnce(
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
    vi.mocked(planVideoCollect).mockImplementationOnce(
      (_path, signal) =>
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
    vi.mocked(planVideoCollect).mockResolvedValueOnce(
      collectResult({ would_collect: 1, bytes_to_copy: 10 }),
    );
    renderCollect();
    await user.click(screen.getByRole("button", { name: "Collect media" }));
    // The question takes the place of the button, and has the keyboard.
    const question = await screen.findByRole("group", {
      name: "Check before copying",
    });
    expect(question).toHaveFocus();
    expect(question).toHaveAccessibleDescription(/^Copy 1 file \(10 B\)/);
    await user.click(screen.getByRole("button", { name: "Cancel" }));
    expect(screen.getByRole("button", { name: "Collect media" })).toHaveFocus();
    expect(planVideoCollect).toHaveBeenCalledTimes(1);
  });

  it("names why files would be skipped, in the plan", async () => {
    const user = userEvent.setup();
    vi.mocked(planVideoCollect).mockResolvedValueOnce(
      collectResult({
        would_collect: 1,
        bytes_to_copy: 10,
        offline: 1,
        changed: 1,
        failures: 2,
      }),
    );
    renderCollect();
    await user.click(screen.getByRole("button", { name: "Collect media" }));
    expect(
      await screen.findByText(
        /Skipped: 1 file missing \(find it first\), 1 file changed since import\.$/,
      ),
    ).toBeInTheDocument();
  });

  it("explains a plan that cannot fit on disk, with nothing to confirm", async () => {
    const user = userEvent.setup();
    vi.mocked(planVideoCollect).mockResolvedValueOnce(
      collectResult({
        failures: 1,
        no_space: 1,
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
    vi.mocked(planVideoCollect).mockRejectedValueOnce(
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

  it("drops what a copy said once another camera action runs", async () => {
    const user = userEvent.setup();
    const copy = holdCopy();
    const view = renderCollect();
    await confirmCopy(user);
    await copy.end({ status: "cancelled" });
    expect(screen.getByRole("status")).toHaveTextContent(/^Cancelled\./);
    view.rerender({ busy: true });
    expect(screen.getByRole("status")).toBeEmptyDOMElement();
  });

  it("has no accessibility violations inside the panel's section", async () => {
    renderCollect();
    await expectNoA11yViolations(document.body);
  });
});
