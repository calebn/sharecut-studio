import {
  act,
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import {
  cancelVideoPrepare,
  clearOtherPreviews,
  evictVideoStorage,
  fetchActiveVideoQuickFps,
  fetchOtherPreviews,
  fetchVideoStorage,
} from "../api";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { deferred } from "../test/deferred";
import { expectTip } from "../test/expectTip";
import { minimalProject } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  otherPreviews,
  videoEvictionResult,
  videoStorageStatus,
} from "../test/videoStorageFixtures";
import { ApiError } from "../utils/apiError";
import { FULL_HD_PREVIEW_STORAGE_KEY } from "../video/fullHdPreviewPref";
import { VideoStorageSection } from "./VideoStorageSection";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoStorage: vi.fn(),
  fetchActiveVideoQuickFps: vi.fn(),
  fetchOtherPreviews: vi.fn(),
  clearOtherPreviews: vi.fn(),
  evictVideoStorage: vi.fn(),
  cancelVideoPrepare: vi.fn(),
}));

const PROJECT_PATH = "/Users/ada/Episodes/ep-12/episode.sharecut";
const GB = 1024 * 1024 * 1024;
const MB = 1024 * 1024;

function models(video: boolean): ModelsApi {
  return {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video,
  };
}

function setHostProject() {
  useDawStore.getState().hydrate(PROJECT_PATH, minimalProject());
  useDawStore.setState({ guestMode: null });
}

function renderSection(video = true) {
  return render(
    <ModelsContext.Provider value={models(video)}>
      <VideoStorageSection />
    </ModelsContext.Provider>,
  );
}

beforeEach(() => {
  vi.resetAllMocks();
  vi.mocked(fetchOtherPreviews).mockResolvedValue(otherPreviews());
  localStorage.clear();
  useDawStore.setState({ project: null, projectPath: "", guestMode: null });
});

describe("VideoStorageSection", () => {
  it("renders nothing and issues zero requests while video is off", async () => {
    setHostProject();
    const { container } = renderSection(false);
    await Promise.resolve();
    expect(container).toBeEmptyDOMElement();
    expect(fetchVideoStorage).not.toHaveBeenCalled();
    expect(fetchActiveVideoQuickFps).not.toHaveBeenCalled();
  });

  it("renders nothing and issues zero requests on Home (no open project)", async () => {
    const { container } = renderSection(true);
    await Promise.resolve();
    expect(container).toBeEmptyDOMElement();
    expect(fetchVideoStorage).not.toHaveBeenCalled();
  });

  it("renders nothing and issues zero requests for a review guest or record/share-scoped path", async () => {
    setHostProject();
    useDawStore.setState({
      projectPath: "share:ep-token",
      guestMode: "viewer",
    });
    const { container } = renderSection(true);
    await Promise.resolve();
    expect(container).toBeEmptyDOMElement();

    useDawStore.setState({
      projectPath: "record:rec-token",
      guestMode: null,
    });
    const recordRender = renderSection(true);
    await Promise.resolve();
    expect(recordRender.container).toBeEmptyDOMElement();
    expect(fetchVideoStorage).not.toHaveBeenCalled();
  });

  it("renders nothing in an audio-only episode while no other one has previews to clear", async () => {
    setHostProject();
    vi.mocked(fetchVideoStorage).mockResolvedValue({ visible: false });
    const counting = deferred<ReturnType<typeof otherPreviews>>();
    vi.mocked(fetchOtherPreviews).mockReturnValue(counting.promise);
    const { container } = renderSection(true);
    await waitFor(() => expect(fetchOtherPreviews).toHaveBeenCalledTimes(1));
    expect(container).toBeEmptyDOMElement();
    counting.resolve(otherPreviews({ episodes: 2, bytes: 3 * MB }));
    await act(() => counting.promise);
    expect(container).toBeEmptyDOMElement();
    expect(fetchActiveVideoQuickFps).not.toHaveBeenCalled();
  });

  it("shows usage bar, per-kind breakdown, and passes axe checks", async () => {
    setHostProject();
    vi.mocked(fetchVideoStorage).mockResolvedValue(videoStorageStatus());
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue(["active-cam-fp"]);

    renderSection(true);
    const section = await screen.findByRole("region", { name: "Video cache" });

    expect(within(section).getByText("2.0 GB of 20.0 GB")).toBeInTheDocument();
    expect(within(section).getByText("Within budget")).toBeInTheDocument();

    const bar = within(section).getByRole("progressbar", {
      name: "Video cache usage",
    });
    expect(bar).toHaveAttribute("aria-valuenow", "10");

    expect(within(section).getByText("Previews (540p)")).toBeInTheDocument();
    expect(within(section).getByText("900.0 MB")).toBeInTheDocument();
    expect(within(section).getByText("Previews (360p)")).toBeInTheDocument();
    expect(within(section).getByText("300.0 MB")).toBeInTheDocument();
    expect(within(section).getByText("Previews (1080p)")).toBeInTheDocument();
    expect(within(section).getByText("600.0 MB")).toBeInTheDocument();
    expect(within(section).getByText("Filmstrip pictures")).toBeInTheDocument();
    expect(within(section).getByText("120.0 MB")).toBeInTheDocument();
    expect(within(section).getByText("Still pictures")).toBeInTheDocument();
    expect(within(section).getByText("128.0 MB")).toBeInTheDocument();
    expect(within(section).getByText("In use")).toBeInTheDocument();
    expect(within(section).getByText("548.0 MB")).toBeInTheDocument();
    expect(within(section).getByText("Can be cleared")).toBeInTheDocument();
    expect(within(section).getByText("1.5 GB")).toBeInTheDocument();
    expect(
      within(section).queryByText(/Kept on this computer/),
    ).not.toBeInTheDocument();

    const clear = within(section).getByRole("button", {
      name: "Clear unused cache",
    });
    expect(clear).toBeEnabled();
    expect(clear).toHaveAccessibleDescription(
      /^Your camera files, exports and the previews in use stay\./,
    );
    expect(section).not.toHaveTextContent(/prox|sprite|reclaim|pinned/i);

    await expectNoA11yViolations(section);
  });

  it("turns 1080p playback on and off, and remembers it on this computer", async () => {
    setHostProject();
    vi.mocked(fetchVideoStorage).mockResolvedValue(videoStorageStatus());
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue([]);
    vi.mocked(cancelVideoPrepare).mockRejectedValue(new Error("offline"));
    renderSection(true);
    const toggle = await screen.findByRole("switch", {
      name: "Play cameras at 1080p",
    });
    expect(toggle).not.toBeChecked();
    expect(toggle).toHaveAccessibleDescription(
      /2\.7 GB for each hour.*stay until you clear unused cache/,
    );
    const user = userEvent.setup();
    await user.click(toggle);
    expect(toggle).toBeChecked();
    expect(localStorage.getItem(FULL_HD_PREVIEW_STORAGE_KEY)).toBe("on");
    expect(toggle).not.toHaveAccessibleDescription(/clear unused cache/);
    expect(cancelVideoPrepare).not.toHaveBeenCalled();
    expect(fetchVideoStorage).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      expect.any(AbortSignal),
      true,
    );
    await user.click(toggle);
    expect(toggle).not.toBeChecked();
    expect(localStorage.getItem(FULL_HD_PREVIEW_STORAGE_KEY)).toBe("off");
    // The host stops making them, and they count as unused.
    expect(cancelVideoPrepare).toHaveBeenCalledExactlyOnceWith(
      PROJECT_PATH,
      undefined,
      { onlyFullHd: true },
    );
    expect(fetchVideoStorage).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      expect.any(AbortSignal),
      false,
    );
  });

  it("explains cloud-sync local cache redirection when redirected_for_cloud_sync is true", async () => {
    setHostProject();
    vi.mocked(fetchVideoStorage).mockResolvedValue(
      videoStorageStatus({
        redirected_for_cloud_sync: true,
        cloud_sync_provider: "dropbox",
      }),
    );
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue(["active-cam-fp"]);

    renderSection(true);
    const section = await screen.findByRole("region", { name: "Video cache" });

    expect(
      within(section).getByText(/Kept on this computer\./),
    ).toBeInTheDocument();
    expect(
      within(section).getByText(/Your project is in Dropbox/),
    ).toBeInTheDocument();
    await expectNoA11yViolations(section);
  });

  it("shows over-budget and low-disk-space states", async () => {
    setHostProject();
    vi.mocked(fetchVideoStorage).mockResolvedValue(
      videoStorageStatus({
        total_used_bytes: 21 * GB,
        over_budget: true,
        volume_free_bytes: 1 * GB,
      }),
    );
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue([]);

    renderSection(true);
    const section = await screen.findByRole("region", { name: "Video cache" });

    expect(within(section).getByText("Low disk space")).toBeInTheDocument();
    expect(
      within(section).getByRole("progressbar", { name: "Video cache usage" }),
    ).toHaveAttribute("data-status", "disk_critical");
  });

  it.each([
    { inUse: false, clearable: true },
    { inUse: true, clearable: false },
  ])(
    "counts export parts, clearable: $clearable",
    async ({ inUse, clearable }) => {
      setHostProject();
      vi.mocked(fetchVideoStorage).mockResolvedValue(
        videoStorageStatus({
          reclaimable_bytes: 0,
          export_pieces_bytes: 700 * MB,
          export_pieces_in_use: inUse,
        }),
      );
      vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue([]);
      vi.mocked(evictVideoStorage).mockResolvedValue(
        videoEvictionResult({
          bytes_freed: 0,
          export_pieces_bytes_freed: 700 * MB,
        }),
      );

      renderSection(true);
      const section = await screen.findByRole("region", {
        name: "Video cache",
      });
      expect(
        within(section).getByText("Export parts").nextSibling,
      ).toHaveTextContent("700.0 MB");
      expect(section).toHaveTextContent("have a limit of their own");
      const clear = within(section).getByRole("button", {
        name: "Clear unused cache",
      });
      if (!clearable) {
        expect(clear).toBeGated();
        expect(clear).toHaveAttribute(
          "data-tip",
          "A video export is using these parts. Refresh when it ends.",
        );
        return;
      }
      await userEvent.setup().click(clear);
      expect(
        await within(section).findByText(
          "Cleared 700.0 MB of unused video cache.",
        ),
      ).toBeInTheDocument();
    },
  );
  it("says what it cleared after a project without cameras has nothing left", async () => {
    setHostProject();
    vi.mocked(fetchVideoStorage)
      .mockResolvedValueOnce(
        videoStorageStatus({ reclaimable_bytes: 700 * MB, pinned_bytes: 0 }),
      )
      .mockResolvedValue({ visible: false });
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue([]);
    vi.mocked(evictVideoStorage).mockResolvedValue(
      videoEvictionResult({ bytes_freed: 700 * MB }),
    );

    renderSection(true);
    const section = await screen.findByRole("region", { name: "Video cache" });
    await userEvent
      .setup()
      .click(
        within(section).getByRole("button", { name: "Clear unused cache" }),
      );
    const notice = await screen.findByText(
      "Cleared 700.0 MB of unused video cache.",
    );
    expect(notice).toHaveFocus();
    expect(screen.queryByRole("button")).not.toBeInTheDocument();
  });

  it("disables Clear unused cache when reclaimable_bytes is 0", async () => {
    setHostProject();
    vi.mocked(fetchVideoStorage).mockResolvedValue(
      videoStorageStatus({
        total_used_bytes: 548 * MB,
        reclaimable_bytes: 0,
      }),
    );
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue(["active-cam-fp"]);

    renderSection(true);
    const section = await screen.findByRole("region", { name: "Video cache" });
    const button = within(section).getByRole("button", {
      name: "Clear unused cache",
    });

    expect(button).toBeGated();
    expect(button).toHaveAttribute(
      "data-tip",
      "No unused video cache to clear.",
    );
  });

  it("clears unused cache with active_quick_fps pinned, refreshes usage, and announces result", async () => {
    const user = userEvent.setup();
    setHostProject();
    const after = videoStorageStatus({
      total_used_bytes: 548 * MB,
      reclaimable_bytes: 0,
    });
    const pendingEvict = deferred<ReturnType<typeof videoEvictionResult>>();

    vi.mocked(fetchVideoStorage)
      .mockResolvedValueOnce(videoStorageStatus())
      .mockResolvedValueOnce(after);
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue(["active-cam-fp"]);
    vi.mocked(evictVideoStorage).mockReturnValueOnce(pendingEvict.promise);

    renderSection(true);
    const section = await screen.findByRole("region", { name: "Video cache" });
    await waitFor(() =>
      expect(fetchActiveVideoQuickFps).toHaveBeenCalledTimes(1),
    );

    const button = within(section).getByRole("button", {
      name: "Clear unused cache",
    });
    await user.click(button);

    await waitFor(() =>
      expect(evictVideoStorage).toHaveBeenCalledWith({
        projectPath: PROJECT_PATH,
        targetBytes: 0,
        activeQuickFps: ["active-cam-fp"],
        keepFullHd: false,
      }),
    );
    expect(section).toHaveAttribute("aria-busy", "true");
    expect(
      within(section).getByRole("button", { name: "Clearing unused cache…" }),
    ).toBeGated();
    expect(
      within(section).getByRole("button", { name: "Refresh" }),
    ).toBeGated();

    pendingEvict.resolve(videoEvictionResult());

    await waitFor(() =>
      expect(within(section).getByRole("status")).toHaveTextContent(
        "Cleared 1.5 GB of unused video cache.",
      ),
    );
    expect(section).not.toHaveAttribute("aria-busy");
    expect(
      within(section).getByRole("button", { name: "Clear unused cache" }),
    ).toBeGated();
  });

  it("shows an inline error when clearing fails and keeps previous state", async () => {
    const user = userEvent.setup();
    setHostProject();
    vi.mocked(fetchVideoStorage).mockResolvedValue(videoStorageStatus());
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue(["active-cam-fp"]);
    vi.mocked(evictVideoStorage).mockRejectedValue(
      new ApiError("Video editing is disabled", "video_disabled", 403),
    );

    renderSection(true);
    const section = await screen.findByRole("region", { name: "Video cache" });
    await waitFor(() =>
      expect(fetchActiveVideoQuickFps).toHaveBeenCalledTimes(1),
    );

    const button = within(section).getByRole("button", {
      name: "Clear unused cache",
    });
    await user.click(button);

    expect(await within(section).findByRole("alert")).toHaveTextContent(
      "Video editing is disabled",
    );
    expect(button).toBeEnabled();
    expect(within(section).getByText("2.0 GB of 20.0 GB")).toBeInTheDocument();
  });

  it("shows an inline error when initial status load fails", async () => {
    setHostProject();
    vi.mocked(fetchVideoStorage).mockRejectedValue(
      new ApiError("Could not read cache stats", "storage_error", 500),
    );

    renderSection(true);
    const section = await screen.findByRole("region", { name: "Video cache" });
    expect(await within(section).findByRole("alert")).toHaveTextContent(
      "Could not read cache stats",
    );
    expect(
      within(section).queryByRole("button", { name: "Clear unused cache" }),
    ).not.toBeInTheDocument();
  });

  it("refuses eviction and shows inline error if camera lookup fails during cleanup", async () => {
    const user = userEvent.setup();
    setHostProject();
    vi.mocked(fetchVideoStorage).mockResolvedValue(videoStorageStatus());
    vi.mocked(fetchActiveVideoQuickFps)
      .mockResolvedValueOnce(["active-cam-fp"])
      .mockRejectedValueOnce(new Error("Camera check failed."));

    renderSection(true);
    const section = await screen.findByRole("region", { name: "Video cache" });
    await waitFor(() =>
      expect(fetchActiveVideoQuickFps).toHaveBeenCalledTimes(1),
    );

    const button = within(section).getByRole("button", {
      name: "Clear unused cache",
    });
    await user.click(button);

    expect(await within(section).findByRole("alert")).toHaveTextContent(
      "Camera check failed.",
    );
    expect(evictVideoStorage).not.toHaveBeenCalled();
  });

  it("renders Retry on initial error, disables while loading, recovers on success, and passes axe", async () => {
    const user = userEvent.setup();
    setHostProject();
    const retryPending = deferred<ReturnType<typeof videoStorageStatus>>();
    vi.mocked(fetchVideoStorage)
      .mockRejectedValueOnce(
        new ApiError("Could not read cache stats", "storage_error", 500),
      )
      .mockReturnValueOnce(retryPending.promise);
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue(["active-cam-fp"]);

    renderSection(true);
    const section = await screen.findByRole("region", { name: "Video cache" });
    const retryBtn = within(section).getByRole("button", { name: "Retry" });
    expect(retryBtn).toBeEnabled();
    await expectNoA11yViolations(section);

    await user.click(retryBtn);
    expect(section).toHaveAttribute("aria-busy", "true");
    expect(retryBtn).toBeGated();
    expectTip(retryBtn, "Refreshing video cache status.");

    retryPending.resolve(videoStorageStatus());
    const refreshBtn = await within(section).findByRole("button", {
      name: "Refresh",
    });
    expect(refreshBtn).toBeEnabled();
    expect(section).not.toHaveAttribute("aria-busy");
    expect(within(section).queryByRole("alert")).not.toBeInTheDocument();
    expect(refreshBtn).toHaveFocus();
    await expectNoA11yViolations(section);
  });

  it("gives Refresh its focus back as soon as it works again", async () => {
    const user = userEvent.setup();
    setHostProject();
    const pendingRefresh = deferred<ReturnType<typeof videoStorageStatus>>();
    vi.mocked(fetchVideoStorage)
      .mockResolvedValueOnce(videoStorageStatus())
      .mockReturnValueOnce(pendingRefresh.promise);
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue([]);
    renderSection(true);
    const refresh = await screen.findByRole("button", { name: "Refresh" });
    await user.click(refresh);
    refresh.blur(); // a browser does this when the button is disabled; jsdom does not

    // An observer runs right after the DOM changes, before anything React leaves for later.
    const focused = new Promise<Element | null>((resolve) => {
      new MutationObserver((_changes, observer) => {
        if (refresh.hasAttribute("disabled")) return;
        observer.disconnect();
        resolve(document.activeElement);
      }).observe(refresh, { attributes: true });
    });
    pendingRefresh.resolve(videoStorageStatus());
    expect(await focused).toBe(refresh);
  });

  it("refreshes loaded cache status, disables actions while loading, and updates usage cleanly", async () => {
    const user = userEvent.setup();
    setHostProject();
    const refreshedStatus = videoStorageStatus({
      total_used_bytes: 4 * GB,
      reclaimable_bytes: 2 * GB,
    });
    const pendingRefresh = deferred<ReturnType<typeof videoStorageStatus>>();
    vi.mocked(fetchVideoStorage)
      .mockResolvedValueOnce(videoStorageStatus())
      .mockReturnValueOnce(pendingRefresh.promise);
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue(["active-cam-fp"]);

    renderSection(true);
    const section = await screen.findByRole("region", { name: "Video cache" });
    const refreshBtn = within(section).getByRole("button", { name: "Refresh" });
    const clearBtn = within(section).getByRole("button", {
      name: "Clear unused cache",
    });

    await user.click(refreshBtn);
    expect(section).toHaveAttribute("aria-busy", "true");
    expect(refreshBtn).toBeGated();
    expectTip(refreshBtn, "Refreshing video cache status.");
    expect(clearBtn).toBeGated();
    expect(clearBtn).toHaveAttribute(
      "data-tip",
      "Refreshing video cache status.",
    );

    pendingRefresh.resolve(refreshedStatus);
    await waitFor(() =>
      expect(
        within(section).getByText("4.0 GB of 20.0 GB"),
      ).toBeInTheDocument(),
    );
    expect(section).not.toHaveAttribute("aria-busy");
    expect(refreshBtn).toBeEnabled();
    expect(clearBtn).toBeEnabled();
    expect(refreshBtn).toHaveFocus();
    await expectNoA11yViolations(section);
  });
});

describe("Previews of other episodes", () => {
  const sizeOf = (section: HTMLElement) =>
    within(section).getByText("Previews of other episodes").nextSibling;
  const others = otherPreviews({
    episodes: 6,
    bytes: 14.2 * GB,
    freeable_bytes: 12 * GB,
    counted_bytes: 14.2 * GB,
  });

  async function open(
    status: ReturnType<typeof videoStorageStatus> = videoStorageStatus({
      total_used_bytes: 4 * GB,
    }),
  ) {
    setHostProject();
    vi.mocked(fetchVideoStorage).mockResolvedValue(status);
    vi.mocked(fetchActiveVideoQuickFps).mockResolvedValue([]);
    renderSection(true);
    return screen.findByRole("region", { name: "Video cache" });
  }

  it("shows the rest while it counts, then their size against the one limit", async () => {
    const counting = deferred<typeof others>();
    vi.mocked(fetchOtherPreviews).mockReturnValue(counting.promise);
    const section = await open();
    expect(
      within(section).getByText("This episode").nextSibling,
    ).toHaveTextContent("4.0 GB");
    expect(section).toHaveTextContent("4.0 GB of 20.0 GB");
    expect(sizeOf(section)).toHaveTextContent("Counting…");
    expect(
      within(section).getByRole("button", { name: "Clear unused cache" }),
    ).toBeEnabled();

    counting.resolve(others);
    await waitFor(() =>
      expect(sizeOf(section)).toHaveTextContent("14.2 GB in 6 episodes"),
    );
    expect(section).toHaveTextContent("18.2 GB of 20.0 GB");
    expect(section).toHaveTextContent("Near budget");
    expect(
      within(section).getByRole("button", {
        name: "Clear previews of other episodes",
      }),
    ).toHaveAccessibleDescription(
      /^Frees 12\.0 GB\. Previews are made again when you open their episode\./,
    );
    await expectNoA11yViolations(section);
  });

  it("offers nothing to clear when there are none, and counts again on Refresh", async () => {
    const section = await open();
    await waitFor(() => expect(sizeOf(section)).toHaveTextContent("None"));
    expect(
      within(section).queryByRole("button", { name: /other episodes/ }),
    ).not.toBeInTheDocument();
    vi.mocked(fetchOtherPreviews).mockResolvedValue(
      otherPreviews({ episodes: 1, bytes: 3 * MB, counted_bytes: 3 * MB }),
    );
    await userEvent
      .setup()
      .click(within(section).getByRole("button", { name: "Refresh" }));
    await waitFor(() =>
      expect(sizeOf(section)).toHaveTextContent("3.0 MB in 1 episode"),
    );
    expect(
      vi.mocked(fetchOtherPreviews).mock.calls.map(([, , again]) => again),
    ).toEqual([false, true]);
    const clear = within(section).getByRole("button", {
      name: "Clear previews of other episodes",
    });
    expect(clear).toBeGated();
    expectTip(
      clear,
      "Review links or open episodes use these previews, or their camera files are missing.",
    );
  });

  it("says in the row that they couldn't be counted, and keeps the rest", async () => {
    vi.mocked(fetchOtherPreviews).mockRejectedValue(new Error("offline"));
    const section = await open();
    await waitFor(() =>
      expect(sizeOf(section)).toHaveTextContent("Couldn't count them"),
    );
    expect(within(section).queryByRole("alert")).not.toBeInTheDocument();
    expect(section).toHaveTextContent("4.0 GB of 20.0 GB");
  });

  it.each([
    {
      episodes: 6,
      silent: 2,
      size: "14.2 GB in 6 episodes",
      said: "2 episodes",
    },
    { episodes: 0, silent: 1, size: "Couldn't count them", said: "1 episode" },
  ])(
    "says how many it couldn't count: $silent",
    async ({ episodes, silent, size, said }) => {
      vi.mocked(fetchOtherPreviews).mockResolvedValue(
        otherPreviews({
          ...(episodes > 0 ? others : {}),
          episodes_not_counted: silent,
        }),
      );
      const section = await open();
      expect(
        await within(section).findByText(
          `Couldn't count ${said}. Check that the drive is connected, then open Settings again.`,
        ),
      ).toBeInTheDocument();
      expect(sizeOf(section)).toHaveTextContent(size);
    },
  );

  it("says how many episodes a clearing didn't reach, once", async () => {
    vi.mocked(fetchOtherPreviews).mockResolvedValue({
      ...others,
      episodes_not_counted: 2,
    });
    vi.mocked(clearOtherPreviews).mockResolvedValue({
      bytes_freed: 12 * GB,
      episodes_not_reached: 2,
    });
    const section = await open();
    await userEvent.setup().click(
      await within(section).findByRole("button", {
        name: "Clear previews of other episodes",
      }),
    );
    expect(await within(section).findByRole("status")).toHaveTextContent(
      "Cleared 12.0 GB of previews of other episodes. Couldn't reach 2 episodes. Check that the drive is connected, then open Settings again.",
    );
    expect(section).not.toHaveTextContent("Couldn't count");
  });

  it("clears them from an audio-only episode, which has no cache of its own", async () => {
    vi.mocked(fetchOtherPreviews)
      .mockResolvedValueOnce(others)
      .mockResolvedValue(otherPreviews());
    vi.mocked(clearOtherPreviews).mockResolvedValue({
      bytes_freed: 12 * GB,
      episodes_not_reached: 0,
    });
    const section = await open({ visible: false });
    expect(sizeOf(section)).toHaveTextContent("14.2 GB in 6 episodes");
    expect(section).not.toHaveTextContent("This episode");
    expect(within(section).queryByRole("switch")).not.toBeInTheDocument();
    await expectNoA11yViolations(section);
    const [clear, ...more] = within(section).getAllByRole("button");
    expect(more).toEqual([]);
    expect(clear).toHaveAccessibleName("Clear previews of other episodes");
    await userEvent.setup().click(clear!);
    expect(await within(section).findByRole("status")).toHaveTextContent(
      "Cleared 12.0 GB of previews of other episodes.",
    );
    await waitFor(() => expect(sizeOf(section)).toHaveTextContent("None"));
    expect(section).toBeInTheDocument();
  });

  it("clears them, says what it freed, and moves the focus there when the button goes", async () => {
    vi.mocked(fetchOtherPreviews)
      .mockResolvedValueOnce(others)
      .mockResolvedValue(otherPreviews());
    const clearing = deferred<Awaited<ReturnType<typeof clearOtherPreviews>>>();
    vi.mocked(clearOtherPreviews).mockReturnValue(clearing.promise);
    const section = await open();
    const clear = await within(section).findByRole("button", {
      name: "Clear previews of other episodes",
    });
    await userEvent.setup().click(clear);
    expect(clearOtherPreviews).toHaveBeenCalledExactlyOnceWith(PROJECT_PATH);
    expect(
      within(section).getByRole("button", {
        name: "Clearing previews of other episodes…",
      }),
    ).toBeGated();
    clearing.resolve({ bytes_freed: 12 * GB, episodes_not_reached: 0 });
    expect(await within(section).findByRole("status")).toHaveTextContent(
      "Cleared 12.0 GB of previews of other episodes.",
    );
    await waitFor(() => expect(sizeOf(section)).toHaveTextContent("None"));
    expect(within(section).getByRole("status")).toHaveFocus();
    expect(evictVideoStorage).not.toHaveBeenCalled();
  });

  it("reads the whole section again after clearing, so the disk is no longer low", async () => {
    vi.mocked(fetchOtherPreviews)
      .mockResolvedValueOnce(others)
      .mockResolvedValue(otherPreviews());
    vi.mocked(clearOtherPreviews).mockResolvedValue({
      bytes_freed: 12 * GB,
      episodes_not_reached: 0,
    });
    const section = await open(
      videoStorageStatus({ volume_free_bytes: 1 * GB }),
    );
    expect(section).toHaveTextContent("Low disk space");
    vi.mocked(fetchVideoStorage).mockResolvedValue(videoStorageStatus());
    await userEvent.setup().click(
      await within(section).findByRole("button", {
        name: "Clear previews of other episodes",
      }),
    );
    await waitFor(() => expect(section).toHaveTextContent("Within budget"));
    expect(section).not.toHaveTextContent("Low disk space");
  });

  it("tells the host to stop counting when Settings closes", async () => {
    vi.mocked(fetchOtherPreviews).mockReturnValue(
      deferred<typeof others>().promise,
    );
    await open();
    await waitFor(() => expect(fetchOtherPreviews).toHaveBeenCalled());
    const signal = vi.mocked(fetchOtherPreviews).mock.lastCall![1]!;
    expect(signal.aborted).toBe(false);
    cleanup();
    expect(signal.aborted).toBe(true);
  });

  it("says so when nothing could go, and shows an error in words", async () => {
    vi.mocked(fetchOtherPreviews).mockResolvedValue(others);
    vi.mocked(clearOtherPreviews)
      .mockResolvedValueOnce({ bytes_freed: 0, episodes_not_reached: 0 })
      .mockRejectedValueOnce(
        new ApiError("Video editing is disabled", "video_disabled", 403),
      );
    const section = await open();
    const user = userEvent.setup();
    const name = "Clear previews of other episodes";
    await user.click(await within(section).findByRole("button", { name }));
    expect(await within(section).findByRole("status")).toHaveTextContent(
      "No previews of other episodes were cleared.",
    );
    await user.click(within(section).getByRole("button", { name }));
    expect(await within(section).findByRole("alert")).toHaveTextContent(
      "Video editing is disabled",
    );
    expect(within(section).queryByRole("status")).not.toBeInTheDocument();
  });
});
