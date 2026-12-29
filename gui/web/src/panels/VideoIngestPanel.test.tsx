import {
  act,
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  type CamerasImportResult,
  cancelPipelineRun,
  discoverVideoCameraFolder,
  fetchVideoCameras,
  followJobToOk,
  JobCancelledError,
  pickVideoPaths,
  planVideoCollect,
  planVideoImport,
  removeVideoCamera,
  startCameraImport,
  startVideoImport,
  startVideoRelink,
  startVideoSync,
  syncVideoCameras,
  type VideoCamerasSnapshot,
} from "../api";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { first } from "../test/at";
import { expectTip } from "../test/expectTip";
import {
  minimalProject,
  pipelineJobSnapshot,
  sampleTrack,
} from "../test/fixtures";
import { programCamera } from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  cameraImportResult,
  videoCameraSyncResult,
  videoFolderDiscoveryResult,
  videoImportPlan,
} from "../test/videoIngestFixtures";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import { showEpisode } from "../test/videoReframeFixtures";
import type { PipelineJobSnapshot } from "../types/pipeline";
import { VideoIngestPanel } from "./VideoIngestPanel";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  discoverVideoCameraFolder: vi.fn(),
  fetchVideoCameras: vi.fn(),
  startCameraImport: vi.fn(),
  pickVideoPaths: vi.fn(),
  planVideoCollect: vi.fn(),
  planVideoImport: vi.fn(),
  removeVideoCamera: vi.fn(),
  syncVideoCameras: vi.fn(),
  startVideoImport: vi.fn(),
  startVideoRelink: vi.fn(),
  startVideoSync: vi.fn(),
  followJobToOk: vi.fn(),
  cancelPipelineRun: vi.fn(),
}));

const PROJECT_PATH = "/episodes/ep-12/episode.sharecut";

function deferredPromise<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function models(video: boolean): ModelsApi {
  return {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video,
  };
}

const RELINKED = pipelineJobSnapshot({
  id: "r1",
  kind: "video_relink",
  status: "ok",
  result: { path: "ann.mov" },
});

function relinksAtOnce() {
  vi.mocked(startVideoRelink).mockResolvedValue(RELINKED);
  vi.mocked(followJobToOk).mockResolvedValue(RELINKED);
}

const IMPORTED = pipelineJobSnapshot({
  id: "i1",
  kind: "video_import",
  status: "ok",
  result: cameraImportResult(),
});

function importsAtOnce() {
  vi.mocked(startCameraImport).mockResolvedValue(IMPORTED);
  vi.mocked(followJobToOk).mockResolvedValue(IMPORTED);
}

function setHostProject() {
  useDawStore.getState().hydrate(
    PROJECT_PATH,
    minimalProject({
      tracks: [sampleTrack({ id: "track-1", label: "Host" })],
    }),
  );
  useDawStore.setState({ guestMode: null });
}

function clearHostProject() {
  useDawStore.setState({ project: null, projectPath: "", guestMode: null });
}

function renderPanel(video = true) {
  return render(
    <ModelsContext.Provider value={models(video)}>
      <VideoIngestPanel />
    </ModelsContext.Provider>,
  );
}

beforeEach(() => {
  clearHostProject();
  vi.clearAllMocks();
});

afterEach(() => {
  vi.clearAllMocks();
});

describe("VideoIngestPanel", () => {
  it("renders nothing and makes zero network requests when video is disabled, on Home, or for guests", () => {
    setHostProject();
    const off = renderPanel(false);
    expect(off.container).toBeEmptyDOMElement();
    expect(fetchVideoCameras).not.toHaveBeenCalled();

    useDawStore.setState({ guestMode: "view" });
    const guest = renderPanel(true);
    expect(guest.container).toBeEmptyDOMElement();
    expect(fetchVideoCameras).not.toHaveBeenCalled();

    clearHostProject();
    const home = renderPanel(true);
    expect(home.container).toBeEmptyDOMElement();
    expect(fetchVideoCameras).not.toHaveBeenCalled();
  });

  it("imports a camera into an initially empty host project and supports relink + sync", async () => {
    setHostProject();
    const importedCam = videoCamera({
      camera_id: "cam-a",
      label: "   ",
      follows_track_id: "track-1",
      media: [
        videoCameraMedia({
          media_id: "media-a",
          display_path: "cameras/cam-a.mp4",
          width: 3840,
          height: 2160,
          codec: "hevc",
          storage_mode: "copy",
          synced: true,
        }),
      ],
    });
    vi.mocked(fetchVideoCameras)
      .mockResolvedValueOnce({ visible: false, cameras: [] })
      .mockResolvedValue({ visible: true, cameras: [importedCam] });
    vi.mocked(planVideoImport).mockResolvedValue(videoImportPlan());
    importsAtOnce();
    vi.mocked(syncVideoCameras).mockResolvedValue(videoCameraSyncResult());

    const user = userEvent.setup();
    const { container } = renderPanel(true);

    const panel = await screen.findByRole("region", { name: "Video cameras" });
    expect(
      await within(panel).findByText("No cameras imported yet."),
    ).toBeInTheDocument();
    expect(
      within(panel).getByRole("button", { name: "Sync all cameras" }),
    ).toBeGated();

    await user.type(
      within(panel).getByLabelText("Camera files (one per line)"),
      "cameras/cam-a.mp4",
    );
    await user.click(
      within(panel).getByRole("button", { name: "Copy into the project" }),
    );
    await user.click(
      within(panel).getByRole("button", { name: "Import camera" }),
    );
    const card = await within(panel).findByRole("group", {
      name: "Check before import",
    });
    expect(planVideoImport).toHaveBeenCalledWith(
      expect.objectContaining({
        sourcePaths: ["cameras/cam-a.mp4"],
        storageMode: "clone",
      }),
    );
    expect(startCameraImport).not.toHaveBeenCalled();
    // Cancel hands the keyboard back to the button that opened the card.
    await user.click(within(card).getByRole("button", { name: "Cancel" }));
    const importButton = within(panel).getByRole("button", {
      name: "Import camera",
    });
    expect(importButton).toHaveFocus();
    await user.click(importButton);
    await user.click(
      await within(panel).findByRole("button", { name: "Import 1 file" }),
    );

    await waitFor(() =>
      expect(startCameraImport).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          sourcePaths: ["cameras/cam-a.mp4"],
          followsTrackId: "track-1",
          storageMode: "clone",
        }),
      ),
    );

    await waitFor(() =>
      expect(
        within(panel).getByLabelText("Camera files (one per line)"),
      ).toHaveFocus(),
    );

    // A camera without a label goes by its number.
    expect(
      await within(panel).findByPlaceholderText("Camera 1"),
    ).toBeInTheDocument();
    expect(
      within(panel).getByText("cameras/cam-a.mp4 · 3840x2160"),
    ).toBeInTheDocument();

    const relinkBtn = within(panel).getByRole("button", {
      name: "Find Camera A of Camera 1",
    });
    expect(relinkBtn).toBeGated();
    await user.type(
      within(panel).getByLabelText(
        "Folders to search for moved files (one per line)",
      ),
      "/media/roots",
    );
    expect(relinkBtn).toBeEnabled();
    relinksAtOnce();
    await user.click(relinkBtn);

    await waitFor(() =>
      expect(startVideoRelink).toHaveBeenCalledWith(
        expect.objectContaining({
          cameraId: "cam-a",
          mediaId: "media-a",
          searchRoots: ["/media/roots"],
        }),
      ),
    );

    await user.type(within(panel).getByLabelText("Manual offset (sec)"), "1.5");
    expect(
      within(panel).getByRole("button", { name: "Camera 1 shows everyone" }),
    ).toBeEnabled();
    await user.click(
      within(panel).getByRole("button", { name: "Sync Camera 1" }),
    );
    await waitFor(() =>
      expect(syncVideoCameras).toHaveBeenCalledWith(
        expect.objectContaining({ cameraId: "cam-a", manualOffsetSec: 1.5 }),
      ),
    );
    expect(
      await within(panel).findByText("Moved Camera 1 to the offset you typed."),
    ).toBeInTheDocument();

    await expectNoA11yViolations(container);
  });

  it("shows the search for where a camera fits, with Cancel, and what came of it", async () => {
    setHostProject();
    const camera = (synced: boolean) =>
      videoCamera({
        camera_id: "cam-a",
        label: "Wide",
        media: [
          videoCameraMedia({
            media_id: "m1",
            label: "GX01.MP4",
            synced,
            sync: [
              {
                id: "m1_sync",
                lead_source_id: "lead",
                offset_sec: 0,
                drift_ppm: 0,
                lip_offset_ms: 0,
                method: "audio",
                confidence: synced ? 9 : 0,
                confirmed: false,
                synced,
              },
            ],
          }),
        ],
      });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [camera(false)],
    });
    const job = pipelineJobSnapshot({
      id: "s1",
      kind: "video_sync",
      project_path: PROJECT_PATH,
      status: "running",
      message: "Listening to Wide",
      current: 40,
      total: 100,
    });
    const { promise, resolve } = deferredPromise<typeof job>();
    vi.mocked(startVideoSync).mockResolvedValue(job);
    vi.mocked(followJobToOk).mockReturnValue(promise);
    vi.mocked(cancelPipelineRun).mockRejectedValue(new Error("Too late"));

    const user = userEvent.setup();
    const { container } = renderPanel(true);
    const panel = await screen.findByRole("region", { name: "Video cameras" });
    expect(await within(panel).findByText("Needs sync")).toBeInTheDocument();
    await user.click(
      within(panel).getByRole("button", { name: "Sync all cameras" }),
    );
    expect(startVideoSync).toHaveBeenCalledWith(
      expect.objectContaining({ cameraId: null, lipOffsetMs: 0 }),
    );
    expect(
      await within(panel).findByText("Finding where the cameras fit"),
    ).toBeInTheDocument();
    expect(
      within(panel).getByText(/Listening to Wide · 40%/),
    ).toBeInTheDocument();
    expect(
      within(panel).getByRole("button", { name: "Sync Wide" }),
    ).toBeGated();
    await expectNoA11yViolations(container);
    await user.click(within(panel).getByRole("button", { name: "Cancel" }));
    expect(cancelPipelineRun).toHaveBeenCalledWith("s1");
    expect(await within(panel).findByText(/Too late/)).toBeInTheDocument();

    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [camera(true)],
    });
    const done = {
      ...job,
      status: "ok" as const,
      result: {
        synced: ["Wide"],
        not_heard: [],
        missing: [],
        changed: [],
        by_timecode: [],
        to_check: [],
      },
    };
    await act(async () => {
      useDawStore.setState({ videoJob: done });
      resolve(done);
    });
    expect(
      await within(panel).findByText("Wide is in sync."),
    ).toBeInTheDocument();
    expect(
      await within(panel).findByText("Synced by sound"),
    ).toBeInTheDocument();
    expect(
      within(panel).queryByText("Finding where the cameras fit"),
    ).not.toBeInTheDocument();

    // The next search doesn't start with the last one's failed Cancel.
    act(() => useDawStore.setState({ videoJob: { ...job, id: "s2" } }));
    expect(
      within(panel).getByText("Finding where the cameras fit"),
    ).toBeInTheDocument();
    expect(within(panel).queryByText(/Too late/)).not.toBeInTheDocument();
    act(() => useDawStore.setState({ videoJob: null }));
  });

  it("adds files to a camera that is there, without asking for its track again", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a", label: "Wide" })],
    });
    vi.mocked(planVideoImport).mockResolvedValue(videoImportPlan());
    importsAtOnce();
    const user = userEvent.setup();
    const { container } = renderPanel(true);
    const panel = await screen.findByRole("region", { name: "Video cameras" });
    const pick = within(panel);
    const addTo = await pick.findByRole("button", { name: "Add to Wide" });
    expect(pick.getByRole("button", { name: "New camera" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(pick.getByRole("group", { name: "Follows" })).toBeInTheDocument();
    await user.click(addTo);
    expect(addTo).toHaveAttribute("aria-pressed", "true");
    expect(
      pick.queryByRole("group", { name: "Follows" }),
    ).not.toBeInTheDocument();
    expect(
      pick.queryByLabelText("Camera name (optional)"),
    ).not.toBeInTheDocument();
    await expectNoA11yViolations(container);

    await user.type(
      pick.getByLabelText("Camera files (one per line)"),
      "/cards/C0002.MP4",
    );
    await user.click(pick.getByRole("button", { name: "Add files" }));
    expect(
      await pick.findByRole("group", { name: "Check before import" }),
    ).toHaveAccessibleDescription(/Added to Wide\.$/);
    await user.click(pick.getByRole("button", { name: "Import 1 file" }));
    await waitFor(() => expect(startCameraImport).toHaveBeenCalled());
    const sent = first(vi.mocked(startCameraImport).mock.calls)[0];
    expect(sent).toMatchObject({
      cameraId: "cam-a",
      sourcePaths: ["/cards/C0002.MP4"],
    });
    expect(sent).not.toHaveProperty("followsTrackId");
    expect(sent).not.toHaveProperty("label");
    // The next import is a new camera again.
    await waitFor(() =>
      expect(pick.getByRole("button", { name: "New camera" })).toHaveAttribute(
        "aria-pressed",
        "true",
      ),
    );
  });

  it("removes one file of a camera, then the camera, and keeps the keyboard", async () => {
    setHostProject();
    const files = ["C0001.MP4", "C0002.MP4"].map((label, index) =>
      videoCameraMedia({ media_id: `m${index}`, label }),
    );
    const wide = videoCamera({ camera_id: "cam-a", label: "Wide" });
    vi.mocked(fetchVideoCameras)
      .mockResolvedValueOnce({
        visible: true,
        cameras: [{ ...wide, media: files }],
      })
      .mockResolvedValueOnce({
        visible: true,
        cameras: [{ ...wide, media: files.slice(0, 1) }],
      })
      .mockResolvedValue({ visible: false, cameras: [] });
    const removed = { camera_id: "cam-a", label: "Wide", media_ids: ["m1"] };
    vi.mocked(removeVideoCamera)
      .mockResolvedValueOnce({ ...removed, camera_removed: false })
      .mockResolvedValueOnce({ ...removed, camera_removed: true });
    const user = userEvent.setup();
    renderPanel(true);
    const panel = await screen.findByRole("region", { name: "Video cameras" });
    const pick = within(panel);
    await user.click(
      await pick.findByRole("button", { name: "Remove C0002.MP4 from Wide" }),
    );
    expect(removeVideoCamera).toHaveBeenLastCalledWith(
      expect.objectContaining({ cameraId: "cam-a", mediaId: "m1" }),
    );
    expect(
      await pick.findByText(/^Removed 1 file from Wide\. Undo brings it back/),
    ).toBeInTheDocument();
    await waitFor(() => expect(panel).toHaveFocus());
    // The last file goes with its camera, so it has no button of its own.
    expect(pick.queryByRole("button", { name: /^Remove C0001/ })).toBeNull();
    await user.click(pick.getByRole("button", { name: "Remove Wide" }));
    expect(removeVideoCamera).toHaveBeenLastCalledWith(
      expect.objectContaining({ cameraId: "cam-a", mediaId: undefined }),
    );
    expect(await pick.findByText(/^Removed Wide\. Undo/)).toBeInTheDocument();
  });

  it("syncs one file of a camera with several", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-a",
          label: "Wide",
          media: [
            videoCameraMedia({ media_id: "m1", label: "GX01.MP4" }),
            videoCameraMedia({ media_id: "m2", label: "GX02.MP4" }),
          ],
        }),
      ],
    });
    vi.mocked(syncVideoCameras).mockResolvedValue(videoCameraSyncResult());
    const user = userEvent.setup();
    renderPanel(true);
    const panel = await screen.findByRole("region", { name: "Video cameras" });
    await user.type(
      await within(panel).findByLabelText("Manual offset (sec)"),
      "12",
    );
    await user.click(
      await within(panel).findByRole("button", {
        name: "Sync GX02.MP4 of Wide",
      }),
    );
    expect(syncVideoCameras).toHaveBeenCalledWith(
      expect.objectContaining({
        cameraId: "cam-a",
        mediaId: "m2",
        manualOffsetSec: 12,
      }),
    );
  });

  it("displays an accessible error when camera loading or mutation fails", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockRejectedValue(
      new Error("Video editing is disabled"),
    );

    renderPanel(true);
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Video editing is disabled");
  });

  it("marks an offline camera file, one that changed and one freed to the bucket, and offers Collect media for files kept in place", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-a",
          label: "Host Cam",
          media: [
            videoCameraMedia({
              media_id: "m-gone",
              file_state: "missing",
              storage_mode: "reference",
              outside_project: true,
            }),
            videoCameraMedia({ media_id: "m-other", file_state: "changed" }),
            videoCameraMedia({ media_id: "m-bucket", file_state: "released" }),
            videoCameraMedia({ media_id: "m-here", file_state: "present" }),
          ],
        }),
      ],
    });
    renderPanel();
    const panel = await screen.findByRole("region", { name: "Video cameras" });
    expect(within(panel).getAllByText("Can't find this file")).toHaveLength(1);
    expect(within(panel).getAllByText("Changed on disk")).toHaveLength(1);
    expect(within(panel).getAllByText("In your bucket")).toHaveLength(1);
    expect(
      within(panel).getByRole("group", { name: "Collect media" }),
    ).toHaveTextContent("1 file kept outside the project folder.");
  });

  it("goes on with a camera file that a tool changed", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-a",
          label: "Ann",
          media: [
            videoCameraMedia({
              media_id: "m-other",
              label: "ann.mov",
              file_state: "changed",
            }),
          ],
        }),
      ],
    });
    relinksAtOnce();
    renderPanel();
    await userEvent.click(
      await screen.findByRole("button", {
        name: "Use changed file ann.mov of Ann",
      }),
    );
    const sent = vi.mocked(startVideoRelink).mock.lastCall?.[0];
    expect(sent).toMatchObject({ cameraId: "cam-a", mediaId: "m-other" });
    expect(sent?.searchRoots).toBeUndefined();
  });

  function changedFile(files = 1) {
    setHostProject();
    const camera = videoCamera({
      camera_id: "cam-a",
      label: "Ann",
      media: ["ann.mov", "ann2.mov"].slice(0, files).map((label, index) =>
        videoCameraMedia({
          media_id: `cam-a_m${index + 1}`,
          label,
          file_state: "changed",
          outside_project: true,
        }),
      ),
    });
    const media_ids = camera.media.map((media) => media.media_id);
    // The show has the same camera, so the list isn't read again meanwhile.
    showEpisode(PROJECT_PATH, {
      cameras: [
        programCamera("cam-a", {
          label: camera.label,
          follows_track_id: camera.follows_track_id,
          wide: camera.wide,
          media_ids,
          synced_media_ids: media_ids,
        }),
      ],
    });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [camera],
    });
  }

  /** Answers the request of the pressed button, once the panel's buttons wait for it. */
  async function answerWhileWaiting(answer: () => void) {
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Scan folder" })).toBeGated(),
    );
    await act(async () => answer());
  }

  it("drops what came of the last action as soon as another one starts", async () => {
    changedFile();
    relinksAtOnce();
    vi.mocked(removeVideoCamera).mockRejectedValue(new Error("Disk gone"));
    const user = userEvent.setup();
    renderPanel();
    await user.type(
      await screen.findByLabelText(
        "Folders to search for moved files (one per line)",
      ),
      "/cards",
    );
    await user.click(
      screen.getByRole("button", { name: "Find ann.mov of Ann" }),
    );
    const line = await screen.findByText(
      "Found ann.mov of Ann again. The show uses it.",
    );
    expect(line.closest('[role="status"]')).toHaveAttribute(
      "aria-atomic",
      "false",
    );
    await user.click(
      screen.getByRole("button", { name: "Use changed file ann.mov of Ann" }),
    );
    expect(
      await screen.findByText(
        /^The show uses the changed file ann\.mov of Ann now\./,
      ),
    ).toBeInTheDocument();
    expect(screen.queryByText(/^Found ann\.mov/)).toBeNull();
    // Collect media is one too.
    vi.mocked(planVideoCollect).mockRejectedValue(new Error("Disk full"));
    await user.click(screen.getByRole("button", { name: "Collect media" }));
    expect(await screen.findByText("Disk full")).toBeInTheDocument();
    expect(screen.queryByText(/^The show uses the changed file/)).toBeNull();
    await user.click(
      screen.getByRole("button", { name: "Use changed file ann.mov of Ann" }),
    );
    await screen.findByText(
      /^The show uses the changed file ann\.mov of Ann now\./,
    );
    expect(screen.queryByText("Disk full")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Remove Ann" }));
    expect(await screen.findByText("Disk gone")).toBeInTheDocument();
    expect(screen.queryByText(/^The show uses the changed file/)).toBeNull();
  });

  it("shows how far a file is read, with a Cancel, and nothing for one that is read at once", async () => {
    changedFile();
    const running = pipelineJobSnapshot({
      id: "r1",
      kind: "video_relink",
      status: "running",
      project_path: PROJECT_PATH,
      message: "Reading ann.mov, 12 of 40 GB",
      current: 30,
      total: 100,
    });
    const ended = deferredPromise<PipelineJobSnapshot>();
    const following: { signal?: AbortSignal } = {};
    vi.mocked(startVideoRelink).mockResolvedValue(running);
    vi.mocked(followJobToOk).mockImplementation((_job, _label, options) => {
      following.signal = options?.signal;
      return ended.promise;
    });
    const { container } = renderPanel();
    const use = await screen.findByRole("button", {
      name: "Use changed file ann.mov of Ann",
    });
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      await user.click(use);
      expect(use).toBeGated();
      expect(screen.queryByText("Checking camera files")).toBeNull();
      act(() => {
        vi.advanceTimersByTime(500);
      });
      expect(screen.getByText("Checking camera files")).toBeInTheDocument();
      expect(
        screen.getByText(/^Reading ann\.mov, 12 of 40 GB · 30% · Elapsed/),
      ).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Cancel" }));
      expect(cancelPipelineRun).toHaveBeenCalledWith("r1");
    } finally {
      vi.useRealTimers();
    }
    await expectNoA11yViolations(container);

    // The job goes on without the tab, and shows in one that is opened later.
    cleanup();
    expect(following.signal?.aborted).toBe(false);
    renderPanel();
    expect(
      await screen.findByText("Checking camera files"),
    ).toBeInTheDocument();
    const reads = vi.mocked(fetchVideoCameras).mock.calls.length;
    act(() => useDawStore.setState({ videoJob: null }));
    expect(fetchVideoCameras).toHaveBeenCalledTimes(reads + 1);
    expect(screen.queryByText("Checking camera files")).toBeNull();
    await act(async () => ended.resolve({ ...running, status: "ok" }));
  });

  it("shows how far the import of one camera is, with a Cancel, and nothing for a small file", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });
    vi.mocked(planVideoImport).mockResolvedValue(videoImportPlan());
    const running = pipelineJobSnapshot({
      id: "i1",
      kind: "video_import",
      status: "running",
      project_path: PROJECT_PATH,
      message: "Copying ann.mov, 12 of 40 GB",
      current: 30,
      total: 100,
    });
    const ended = deferredPromise<PipelineJobSnapshot>();
    const following: { signal?: AbortSignal } = {};
    vi.mocked(startCameraImport).mockResolvedValue(running);
    vi.mocked(followJobToOk).mockImplementation((_job, _label, options) => {
      following.signal = options?.signal;
      return ended.promise;
    });
    const { container } = renderPanel();
    const box = await screen.findByLabelText("Camera files (one per line)");
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
      await user.type(box, "/cards/ann.mov");
      await user.click(screen.getByRole("button", { name: "Import camera" }));
      await user.click(
        await screen.findByRole("button", { name: "Import 1 file" }),
      );
      expect(screen.getByRole("button", { name: "Working…" })).toBeGated();
      expect(screen.queryByText("Adding camera files")).toBeNull();
      act(() => {
        vi.advanceTimersByTime(500);
      });
      expect(screen.getByText("Adding camera files")).toBeInTheDocument();
      expect(
        screen.getByText(/^Copying ann\.mov, 12 of 40 GB · 30% · Elapsed/),
      ).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Cancel" }));
      expect(cancelPipelineRun).toHaveBeenCalledWith("i1");
      // It is followed on until the job says what came of the cancel.
      expect(following.signal?.aborted).toBe(false);
      // Someone who types elsewhere meanwhile stays there.
      await user.click(box);
      box.blur();
      const folder = screen.getByLabelText("Recording folder");
      await user.click(folder);
      act(() => useDawStore.setState({ videoJob: null }));
      await act(async () =>
        ended.reject(new JobCancelledError(running, "Cancelled")),
      );
      expect(
        await screen.findByText("Cancelled. The cameras stay as they were."),
      ).toBeInTheDocument();
      expect(folder).toHaveFocus();
      expect(box).toHaveValue("/cards/ann.mov");
      expect(
        screen.getByRole("button", { name: "Import camera" }),
      ).toBeEnabled();
    } finally {
      vi.useRealTimers();
    }
    await expectNoA11yViolations(container);
  });

  it("keeps the check away once its import ran, until it is known to have failed", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });
    vi.mocked(planVideoImport).mockResolvedValue(videoImportPlan());
    vi.mocked(startCameraImport).mockResolvedValue(
      pipelineJobSnapshot({
        id: "i1",
        kind: "video_import",
        status: "running",
        project_path: PROJECT_PATH,
      }),
    );
    const user = userEvent.setup();
    renderPanel();
    await user.type(
      await screen.findByLabelText("Camera files (one per line)"),
      "/cards/ann.mov",
    );
    const check = () =>
      screen.queryByRole("group", { name: "Check before import" });
    const runIt = async () => {
      const ended = deferredPromise<PipelineJobSnapshot>();
      vi.mocked(followJobToOk).mockReturnValue(ended.promise);
      await user.click(
        await screen.findByRole("button", { name: "Import 1 file" }),
      );
      await waitFor(() =>
        expect(useDawStore.getState().videoJob?.id).toBe("i1"),
      );
      expect(check()).toBeNull();
      // The job leaves the list of jobs before the import hears of its end.
      act(() => useDawStore.setState({ videoJob: null }));
      expect(check()).toBeNull();
      return ended;
    };
    await user.click(screen.getByRole("button", { name: "Import camera" }));
    const failing = await runIt();
    await act(async () => failing.reject(new Error("The disk is full.")));
    expect(await screen.findByText("The disk is full.")).toBeInTheDocument();
    expect(check()).toBeInTheDocument();

    const working = await runIt();
    await act(async () => working.resolve(IMPORTED));
    await screen.findByText(/^Imported 1 file/);
    expect(check()).toBeNull();
  });

  it("goes on with the import of one camera after the tab was closed", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });
    vi.mocked(planVideoImport).mockResolvedValue(videoImportPlan());
    const running = pipelineJobSnapshot({
      id: "i1",
      kind: "video_import",
      status: "running",
      project_path: PROJECT_PATH,
    });
    const following: { signal?: AbortSignal } = {};
    vi.mocked(startCameraImport).mockResolvedValue(running);
    const ended = deferredPromise<PipelineJobSnapshot>();
    vi.mocked(followJobToOk).mockImplementation((_job, _label, options) => {
      following.signal = options?.signal;
      return ended.promise;
    });
    const user = userEvent.setup();
    renderPanel();
    await user.type(
      await screen.findByLabelText("Camera files (one per line)"),
      "/cards/ann.mov",
    );
    await user.click(screen.getByRole("button", { name: "Import camera" }));
    await user.click(
      await screen.findByRole("button", { name: "Import 1 file" }),
    );
    await waitFor(() => expect(followJobToOk).toHaveBeenCalled());
    cleanup();
    expect(following.signal?.aborted).toBe(false);

    // It shows in one that is opened later, which reads the cameras once it is over.
    renderPanel();
    expect(await screen.findByText("Adding camera files")).toBeInTheDocument();
    const reads = vi.mocked(fetchVideoCameras).mock.calls.length;
    act(() => useDawStore.setState({ videoJob: null }));
    expect(fetchVideoCameras).toHaveBeenCalledTimes(reads + 1);
    expect(screen.queryByText("Adding camera files")).toBeNull();
    await act(async () => ended.resolve(IMPORTED));
  });

  it("gives the pressed button its focus back once it works again", async () => {
    changedFile();
    const relink = deferredPromise<PipelineJobSnapshot>();
    vi.mocked(startVideoRelink).mockResolvedValue(RELINKED);
    vi.mocked(followJobToOk).mockReturnValue(relink.promise);
    const user = userEvent.setup();
    renderPanel();
    await user.type(
      await screen.findByLabelText(
        "Folders to search for moved files (one per line)",
      ),
      "/cards",
    );
    const find = screen.getByRole("button", { name: "Find ann.mov of Ann" });
    await user.click(find);
    const focus = vi.spyOn(HTMLElement.prototype, "focus");
    await answerWhileWaiting(() => relink.resolve(RELINKED));
    await waitFor(() => expect(find).toBeEnabled());
    expect(find).toHaveFocus();
    // Someone who scrolled on to read meanwhile stays there.
    expect(focus).not.toHaveBeenCalled();
    focus.mockRestore();

    const reading = deferredPromise<VideoCamerasSnapshot>();
    vi.mocked(fetchVideoCameras).mockReturnValue(reading.promise);
    const refresh = screen.getByRole("button", { name: "Refresh cameras" });
    await user.click(refresh);
    await answerWhileWaiting(() => reading.reject(new Error("Host is gone")));
    expect(refresh).toHaveFocus();
  });

  it("leaves the keyboard alone for someone who went elsewhere meanwhile", async () => {
    changedFile();
    const relink = deferredPromise<PipelineJobSnapshot>();
    vi.mocked(startVideoRelink).mockResolvedValue(RELINKED);
    vi.mocked(followJobToOk).mockReturnValue(relink.promise);
    const user = userEvent.setup();
    renderPanel();
    await user.click(
      await screen.findByRole("button", {
        name: "Use changed file ann.mov of Ann",
      }),
    );
    await user.click(document.body);
    await answerWhileWaiting(() => relink.resolve(RELINKED));
    expect(document.body).toHaveFocus();
  });

  it.each([
    ["its Find button", "/cards", 2, "Find ann.mov of Ann"],
    ["the row's next button where Find is off", "", 2, "Sync ann.mov of Ann"],
    ["the camera's Sync where the row has none", "", 1, "Sync Ann"],
  ])(
    "goes from Use changed file, which goes, to %s",
    async (_where, folder, files, next) => {
      changedFile(files);
      const { cameras } = await fetchVideoCameras(PROJECT_PATH);
      const relink = deferredPromise<PipelineJobSnapshot>();
      vi.mocked(startVideoRelink).mockResolvedValue(RELINKED);
      vi.mocked(followJobToOk).mockReturnValue(relink.promise);
      const user = userEvent.setup();
      renderPanel();
      const folders = await screen.findByLabelText(
        "Folders to search for moved files (one per line)",
      );
      if (folder) await user.type(folders, folder);
      await user.click(
        screen.getByRole("button", { name: "Use changed file ann.mov of Ann" }),
      );
      vi.mocked(fetchVideoCameras).mockResolvedValue({
        visible: true,
        cameras: cameras.map((camera) => ({
          ...camera,
          media: camera.media.map((media) => ({
            ...media,
            file_state: "present",
          })),
        })),
      });
      const focus = vi.spyOn(HTMLElement.prototype, "focus");
      await answerWhileWaiting(() => relink.resolve(RELINKED));
      await waitFor(() =>
        expect(screen.getByRole("button", { name: next })).toHaveFocus(),
      );
      expect(focus).toHaveBeenLastCalledWith({ preventScroll: true });
      focus.mockRestore();
    },
  );

  it("renders a Reframe button per camera when onOpenReframe is provided and omits it standalone", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({ camera_id: "cam-a", label: "Host Cam" }),
        videoCamera({ camera_id: "cam-b", label: "Guest Cam" }),
      ],
    });
    const onOpenReframe = vi.fn();
    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={models(true)}>
        <VideoIngestPanel onOpenReframe={onOpenReframe} />
      </ModelsContext.Provider>,
    );

    const panel = await screen.findByRole("region", { name: "Video cameras" });
    expect(
      within(panel).queryByRole("button", {
        name: "Open Guest Cam in Monitor",
      }),
    ).toBeNull();
    await user.click(
      await within(panel).findByRole("button", { name: "Reframe Guest Cam" }),
    );
    expect(onOpenReframe).toHaveBeenCalledWith("cam-b");
  });

  it("renders a Monitor button per camera when onOpenMonitor is provided and omits it standalone", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({ camera_id: "cam-a", label: "Host Cam" }),
        videoCamera({ camera_id: "cam-b", label: "Guest Cam" }),
      ],
    });
    const onOpenMonitor = vi.fn();
    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={models(true)}>
        <VideoIngestPanel onOpenMonitor={onOpenMonitor} />
      </ModelsContext.Provider>,
    );

    const panel = await screen.findByRole("region", { name: "Video cameras" });
    await user.click(
      await within(panel).findByRole("button", {
        name: "Open Guest Cam in Monitor",
      }),
    );
    expect(onOpenMonitor).toHaveBeenCalledWith("cam-b");
  });

  it("displays effective display_width x display_height for rotated smartphone cameras", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-phone-a",
          label: "Phone A",
          media: [
            videoCameraMedia({
              media_id: "m-phone-a",
              display_path: "cameras/phone-a.mov",
              width: 1920,
              height: 1080,
              rotation: 90,
              display_width: 1080,
              display_height: 1920,
              codec: "h264",
              storage_mode: "copy",
            }),
          ],
        }),
        videoCamera({
          camera_id: "cam-phone-b",
          label: "Phone B",
          media: [
            videoCameraMedia({
              media_id: "m-phone-b",
              display_path: "cameras/phone-b.mov",
              width: 1920,
              height: 1080,
              rotation: 270,
              display_width: null,
              display_height: null,
              codec: "hevc",
              storage_mode: "linked",
            }),
          ],
        }),
      ],
    });

    renderPanel(true);
    const panel = await screen.findByRole("region", { name: "Video cameras" });
    expect(
      within(panel).getByText("cameras/phone-a.mov · 1080x1920"),
    ).toBeInTheDocument();
    expect(
      within(panel).getByText("cameras/phone-b.mov · 1080x1920"),
    ).toBeInTheDocument();
  });

  it("filters out non-dialogue tracks when seeding default track, resolves human camera labels, and offers the people to follow", async () => {
    useDawStore.getState().hydrate(
      PROJECT_PATH,
      minimalProject({
        tracks: [
          sampleTrack({
            id: "trk-intro",
            label: "Intro Sting",
            role: "intro",
            speaker: "Intro",
          }),
          sampleTrack({
            id: "trk-music",
            label: "Background Music",
            role: "music",
            speaker: null,
          }),
          sampleTrack({
            id: "trk-host",
            label: "Host Mic",
            role: "dialogue",
            speaker: "Ada Lovelace",
          }),
          sampleTrack({
            id: "trk-guest",
            label: "Guest Mic",
            role: "dialogue",
            speaker: null,
          }),
        ],
      }),
    );
    useDawStore.setState({ guestMode: null });

    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-a",
          label: "Main Cam",
          follows_track_id: "trk-host",
        }),
        videoCamera({
          camera_id: "cam-b",
          label: "Alt Cam",
          follows_track_id: "trk-legacy",
        }),
      ],
    });

    const user = userEvent.setup();
    const { container } = renderPanel(true);

    const panel = await screen.findByRole("region", { name: "Video cameras" });
    // Each camera names its person, and one whose track is gone follows no one.
    expect(
      within(panel).getByRole("combobox", { name: "Main Cam follows" }),
    ).toHaveDisplayValue("Ada Lovelace");
    expect(
      within(panel).getByRole("combobox", { name: "Alt Cam follows" }),
    ).toHaveDisplayValue("No one");

    // Only people to follow, no intro or music, and the first one is picked.
    const quickPick = within(panel).getByRole("group", { name: "Follows" });
    const buttons = within(quickPick).getAllByRole("button");
    expect(buttons).toHaveLength(3);
    expect(buttons[2]).toHaveAccessibleName("New person");
    expect(buttons[0]).toHaveTextContent("Ada Lovelace");
    expect(buttons[0]).toHaveAttribute("aria-pressed", "true");
    expect(buttons[1]).toHaveTextContent("Guest Mic");
    expect(buttons[1]).toHaveAttribute("aria-pressed", "false");

    await user.click(buttons[1]!);
    expect(buttons[1]).toHaveAttribute("aria-pressed", "true");

    await expectNoA11yViolations(container);
  });

  it("renders the saved framing and non-zero rotation pills, omits 0° rotation, gates share/record paths, and passes axe", async () => {
    setHostProject();
    useDawStore.setState({ projectPath: "share:tok-1" });
    const shareRender = renderPanel(true);
    expect(shareRender.container).toBeEmptyDOMElement();
    shareRender.unmount();
    useDawStore.setState({ projectPath: "record:tok-2" });
    const recordRender = renderPanel(true);
    expect(recordRender.container).toBeEmptyDOMElement();
    recordRender.unmount();
    expect(fetchVideoCameras).not.toHaveBeenCalled();

    showEpisode(PROJECT_PATH, {
      cameras: [
        programCamera("cam-a", {
          framing: [
            { aspect: "9:16", cx: 0.5, cy: 0.5, zoom: 1.25 },
            { aspect: "1:1", cx: 0.5, cy: 0.5, zoom: 1 },
          ],
        }),
        programCamera("cam-b", {
          framing: [{ aspect: "16:9", cx: 0.5, cy: 0.5, zoom: 1 }],
        }),
      ],
    });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam-a",
          label: "Phone Portrait",
          media: [
            videoCameraMedia({
              media_id: "m-a",
              rotation: 90,
              synced: true,
            }),
          ],
        }),
        videoCamera({
          camera_id: "cam-b",
          label: "Wide Static",
          media: [
            videoCameraMedia({
              media_id: "m-b",
              rotation: 270,
              synced: true,
            }),
            videoCameraMedia({
              media_id: "m-c",
              rotation: 0,
              synced: true,
            }),
          ],
        }),
      ],
    });

    const { container } = renderPanel(true);
    const panel = await screen.findByRole("region", { name: "Video cameras" });

    expect(within(panel).getByText("9:16 1.25x, 1:1")).toBeInTheDocument();
    expect(within(panel).getByText("16:9")).toBeInTheDocument();
    expect(within(panel).getByText("Rotated 90°")).toBeInTheDocument();
    expect(within(panel).getByText("Rotated 270°")).toBeInTheDocument();
    expect(within(panel).queryByText("Rotated 0°")).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("scans vendor folders, says what came of it, prefills import on click, and handles empty results", async () => {
    useDawStore.getState().hydrate(
      PROJECT_PATH,
      minimalProject({
        tracks: [
          sampleTrack({ id: "track-1", label: "Host Mic" }),
          sampleTrack({
            id: "track-alice",
            label: "Alice Mic",
          }),
        ],
      }),
    );
    useDawStore.setState({ guestMode: null });

    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });
    vi.mocked(discoverVideoCameraFolder)
      .mockResolvedValueOnce(
        videoFolderDiscoveryResult({
          vendor: "riverside",
          scanned_files: 5,
          truncated: true,
          unmatched_paths: ["imports/riverside/notes.txt"],
          people: [
            {
              speaker_label: "Alice",
              audio_paths: ["imports/riverside/Alice.wav"],
              video_paths: [
                "imports/riverside/GH01.MP4",
                "imports/riverside/GH02.MP4",
              ],
              chapter_groups: [
                {
                  group_key: "gopro:alice",
                  camera_family: "gopro",
                  file_paths: [
                    "imports/riverside/GH01.MP4",
                    "imports/riverside/GH02.MP4",
                  ],
                  file_sizes: [1, 2],
                },
                {
                  group_key: "gopro:alice",
                  camera_family: "gopro",
                  file_paths: ["imports/riverside/take2/GH01.MP4"],
                  file_sizes: [3],
                },
              ],
              suggested_track_id: "track-alice",
            },
            {
              speaker_label: "Host Audio",
              audio_paths: ["imports/riverside/Host.wav"],
              video_paths: [],
              chapter_groups: [],
              suggested_track_id: "track-1",
            },
          ],
        }),
      )
      .mockResolvedValueOnce(
        videoFolderDiscoveryResult({
          vendor: "unknown",
          scanned_files: 1,
          truncated: false,
          unmatched_paths: [],
          people: [
            {
              speaker_label: "Only Audio",
              audio_paths: ["imports/audio/Only.wav"],
              video_paths: [],
              chapter_groups: [],
              suggested_track_id: null,
            },
          ],
        }),
      );
    vi.mocked(planVideoImport).mockResolvedValue(videoImportPlan());
    importsAtOnce();

    const user = userEvent.setup();
    const { container } = renderPanel(true);

    const discoverGroup = await screen.findByRole("group", {
      name: "Scan a recording folder",
    });
    const scanBtn = within(discoverGroup).getByRole("button", {
      name: "Scan folder",
    });
    expect(scanBtn).toBeGated();
    expectTip(scanBtn, "Enter or choose a folder to scan.");

    const folderInput =
      within(discoverGroup).getByLabelText("Recording folder");
    await user.type(folderInput, "imports/riverside");
    expect(scanBtn).toBeEnabled();
    await user.click(scanBtn);

    await waitFor(() =>
      expect(discoverVideoCameraFolder).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          folderPath: "imports/riverside",
        }),
      ),
    );
    const status = within(discoverGroup).getByRole("status");
    expect(within(status).getByText("Riverside")).toBeInTheDocument();
    expect(status).toHaveTextContent(
      "Scanned 5 files (2 speakers). 1 file doesn't match anyone. Only part of this folder was read. Choose a smaller one.",
    );

    expect(
      within(discoverGroup).getByText("Suggested track: Alice Mic"),
    ).toBeInTheDocument();
    expect(
      within(discoverGroup).getByText("Audio only — no video files."),
    ).toBeInTheDocument();
    expect(
      within(discoverGroup).getByRole("button", {
        name: "Use for import: Alice, recording 2",
      }),
    ).toBeInTheDocument();

    await user.click(
      within(discoverGroup).getByRole("button", {
        name: "Use for import: all of Alice",
      }),
    );
    expect(screen.getByLabelText("Camera files (one per line)")).toHaveValue(
      "imports/riverside/GH01.MP4\nimports/riverside/GH02.MP4\nimports/riverside/take2/GH01.MP4",
    );

    await user.click(
      within(discoverGroup).getByRole("button", {
        name: "Use for import: Alice, recording 1",
      }),
    );
    expect(screen.getByLabelText("Camera files (one per line)")).toHaveValue(
      "imports/riverside/GH01.MP4\nimports/riverside/GH02.MP4",
    );
    expect(screen.getByLabelText("Camera name (optional)")).toHaveValue(
      "Alice",
    );
    expect(
      within(screen.getByRole("group", { name: "Follows" })).getByRole(
        "button",
        { name: "Alice Mic" },
      ),
    ).toHaveAttribute("aria-pressed", "true");

    await expectNoA11yViolations(container);

    // Clicking Import camera submits the multi-chapter files & matched track.
    await user.click(screen.getByRole("button", { name: "Import camera" }));
    await user.click(
      await screen.findByRole("button", { name: "Import 1 file" }),
    );
    await waitFor(() =>
      expect(startCameraImport).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          sourcePaths: [
            "imports/riverside/GH01.MP4",
            "imports/riverside/GH02.MP4",
          ],
          label: "Alice",
          followsTrackId: "track-alice",
        }),
      ),
    );

    // A folder of sound alone, from no app that is known, says so.
    await user.clear(folderInput);
    await user.type(folderInput, "imports/audio");
    await user.click(scanBtn);
    await waitFor(() =>
      expect(
        within(discoverGroup).getByText("Scanned 1 file (1 speaker)."),
      ).toBeInTheDocument(),
    );
    expect(within(discoverGroup).queryByText("Generic")).toBeNull();
    expect(
      within(discoverGroup).getByText("No camera files in this folder."),
    ).toBeInTheDocument();
    expect(
      within(discoverGroup).queryByRole("button", {
        name: /^Use for import/,
      }),
    ).toBeNull();
  });

  it("fills the fields from the computer's own file window", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a", label: "Wide" })],
    });
    vi.mocked(discoverVideoCameraFolder).mockResolvedValue(
      videoFolderDiscoveryResult(),
    );
    const user = userEvent.setup();
    renderPanel();
    const files = await screen.findByLabelText("Camera files (one per line)");
    await user.type(files, "/shoot/A.MOV");
    vi.mocked(pickVideoPaths).mockResolvedValueOnce({
      paths: ["/shoot/A.MOV", "/shoot/B, take 2.MOV"],
    });
    await user.click(screen.getByRole("button", { name: "Choose files" }));
    expect(pickVideoPaths).toHaveBeenLastCalledWith("files");
    await waitFor(() =>
      expect(files).toHaveValue("/shoot/A.MOV\n/shoot/B, take 2.MOV"),
    );

    vi.mocked(pickVideoPaths).mockResolvedValueOnce({
      paths: ["/exports/zoom"],
    });
    await user.click(screen.getByRole("button", { name: "Choose folder" }));
    expect(pickVideoPaths).toHaveBeenLastCalledWith("folder");
    await waitFor(() =>
      expect(discoverVideoCameraFolder).toHaveBeenCalledWith(
        expect.objectContaining({ folderPath: "/exports/zoom" }),
      ),
    );
    expect(screen.getByLabelText("Recording folder")).toHaveValue(
      "/exports/zoom",
    );

    vi.mocked(pickVideoPaths).mockResolvedValueOnce({
      paths: ["/moved, old"],
    });
    await user.click(
      await screen.findByRole("button", { name: "Choose search folder" }),
    );
    await waitFor(() =>
      expect(
        screen.getByLabelText(
          "Folders to search for moved files (one per line)",
        ),
      ).toHaveValue("/moved, old"),
    );
  });

  it("scans a folder that was chosen while something else ran, and keeps files added during an import", async () => {
    setHostProject();
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });
    vi.mocked(discoverVideoCameraFolder).mockResolvedValue(
      videoFolderDiscoveryResult(),
    );
    vi.mocked(planVideoImport).mockResolvedValue(videoImportPlan());
    const importing = deferredPromise<PipelineJobSnapshot>();
    vi.mocked(startCameraImport).mockResolvedValue(IMPORTED);
    vi.mocked(followJobToOk).mockReturnValue(importing.promise);
    const files = deferredPromise<{ paths: string[] }>();
    const folder = deferredPromise<{ paths: string[] }>();
    vi.mocked(pickVideoPaths).mockImplementation((what) =>
      what === "files" ? files.promise : folder.promise,
    );
    const user = userEvent.setup();
    renderPanel();
    const box = await screen.findByLabelText("Camera files (one per line)");
    await user.type(box, "/shoot/A.MOV");
    await user.click(screen.getByRole("button", { name: "Import camera" }));
    const confirm = await screen.findByRole("button", {
      name: "Import 1 file",
    });
    await user.click(screen.getByRole("button", { name: "Choose files" }));
    await user.click(screen.getByRole("button", { name: "Choose folder" }));
    await user.click(confirm);
    await act(async () => {
      files.resolve({ paths: ["/shoot/B.MOV"] });
      folder.resolve({ paths: ["/exports/zoom"] });
    });
    expect(box).toHaveValue("/shoot/A.MOV\n/shoot/B.MOV");
    expect(discoverVideoCameraFolder).not.toHaveBeenCalled();
    await act(async () => importing.resolve(IMPORTED));
    await waitFor(() =>
      expect(discoverVideoCameraFolder).toHaveBeenCalledTimes(1),
    );
    expect(box).toHaveValue("/shoot/B.MOV");
  });

  it("follows the first person once a show has sound, whatever was filled in before", async () => {
    useDawStore
      .getState()
      .hydrate(PROJECT_PATH, minimalProject({ tracks: [] }));
    useDawStore.setState({ guestMode: null });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });
    const user = userEvent.setup();
    renderPanel();
    await user.type(
      await screen.findByLabelText("Camera files (one per line)"),
      "/shoot/A.MOV",
    );
    act(() => setHostProject());
    expect(await screen.findByRole("button", { name: "Host" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(screen.getByRole("button", { name: "Import camera" })).toBeEnabled();
  });

  function scannedPeople() {
    const person = (name: string, track: string | null, files = 1) => {
      const paths = Array.from(
        { length: files },
        (_, take) => `zoom/${name}-${take}.mp4`,
      );
      return {
        speaker_label: name,
        audio_paths: [`zoom/${name}.wav`],
        video_paths: paths,
        chapter_groups: paths.map((path) => ({
          group_key: path,
          camera_family: "single" as const,
          file_paths: [path],
          file_sizes: [1000],
        })),
        suggested_track_id: track,
        new_person_refusal: track
          ? null
          : `Add ${name}.wav to the show first. It has their sound.`,
      };
    };
    return videoFolderDiscoveryResult({
      people: [
        person("Ann", "t-ann"),
        person("Bob", "t-bob"),
        person("Cy", "t-cy", 2),
        person("Dee", null),
      ],
    });
  }

  async function checkEveryone(plan = videoImportPlan({ same_time: true })) {
    useDawStore.getState().hydrate(
      PROJECT_PATH,
      minimalProject({
        tracks: ["ann", "bob", "cy"].map((id) =>
          sampleTrack({ id: `t-${id}`, label: id }),
        ),
      }),
    );
    useDawStore.setState({ guestMode: null });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });
    vi.mocked(discoverVideoCameraFolder).mockResolvedValue(scannedPeople());
    vi.mocked(planVideoImport).mockResolvedValue(plan);
    const user = userEvent.setup();
    renderPanel();
    await user.type(await screen.findByLabelText("Recording folder"), "zoom");
    await user.click(screen.getByRole("button", { name: "Scan folder" }));
    // Cy has two recordings and nobody knows whose Dee is, so those two are the host's to place.
    expect(
      await screen.findByText(
        "Ann, Bob: one camera each, following their own track.",
      ),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Import 2 cameras" }));
    const card = await screen.findByRole("group", {
      name: "Check before import",
    });
    expect(planVideoImport).toHaveBeenCalledWith(
      expect.objectContaining({
        sourcePaths: ["zoom/Ann-0.mp4", "zoom/Bob-0.mp4"],
        cameraId: "",
      }),
    );
    expect(card).toHaveTextContent("Each person gets a camera of their own.");
    expect(card).not.toHaveTextContent("recorded at the same time");
    return { user, card };
  }

  it("imports the cameras of everyone in a scanned folder at once, as a job", async () => {
    const { user, card } = await checkEveryone();
    vi.mocked(startVideoImport).mockResolvedValue(
      pipelineJobSnapshot({ id: "i1", kind: "video_import" }),
    );
    vi.mocked(followJobToOk).mockResolvedValue(
      pipelineJobSnapshot({
        id: "i1",
        kind: "video_import",
        status: "ok",
        result: {
          imported: ["Ann"],
          new_people: [],
          sound_notes: [],
          present: [],
          refused: [{ label: "Bob", reason: "The disk is full." }],
          synced: ["Ann"],
          not_heard: [],
          missing: [],
          changed: [],
          by_timecode: [],
          to_check: [],
          sync_failed: false,
        },
      }),
    );
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: true,
      cameras: [
        videoCamera({
          camera_id: "cam1",
          label: "Ann",
          media: [videoCameraMedia({ label: "Ann-0.mp4", size_bytes: 1000 })],
        }),
      ],
    });
    // One button at a time starts it.
    await user.click(screen.getByRole("button", { name: "Import 2 cameras" }));
    expect(
      await screen.findByText(
        "Imported Ann. Bob wasn't imported: The disk is full. Ann is in sync.",
      ),
    ).toBeInTheDocument();
    expect(vi.mocked(startVideoImport).mock.calls[0]![0]).toMatchObject({
      cameras: [
        {
          label: "Ann",
          followsTrackId: "t-ann",
          sourcePaths: ["zoom/Ann-0.mp4"],
        },
        {
          label: "Bob",
          followsTrackId: "t-bob",
          sourcePaths: ["zoom/Bob-0.mp4"],
        },
      ],
      storageMode: "auto",
      lipOffsetMs: 0,
    });
    expect(card).not.toBeInTheDocument();
    // Ann is done, and Bob alone is left to use for an import.
    expect(screen.getByText("In the show")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", {
        name: "Use for import: Ann, recording 1",
      }),
    ).toBeNull();
    expect(
      screen.getByRole("button", { name: "Use for import: Bob, recording 1" }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Import 2 cameras" }),
    ).toBeNull();
  });

  async function runEveryone() {
    const { user } = await checkEveryone();
    vi.mocked(startVideoImport).mockResolvedValue(
      pipelineJobSnapshot({ id: "i1", kind: "video_import" }),
    );
    const job: { signal?: AbortSignal } = {};
    const ended = deferredPromise<PipelineJobSnapshot>();
    vi.mocked(followJobToOk).mockImplementation((_job, _label, options) => {
      job.signal = options?.signal;
      return ended.promise;
    });
    await user.click(screen.getByRole("button", { name: "Import 2 cameras" }));
    await waitFor(() => expect(followJobToOk).toHaveBeenCalled());
    return { job, ended };
  }

  it("goes on with an import after the tab was left", async () => {
    const { job } = await runEveryone();
    cleanup();
    expect(job.signal?.aborted).toBe(false);
  });

  it("says that a cancel keeps the cameras that are in", async () => {
    const { ended } = await runEveryone();
    act(() =>
      ended.reject(new JobCancelledError(pipelineJobSnapshot(), "Cancelled")),
    );
    expect(
      await screen.findByText(
        "Cancelled. The cameras that were imported stay in the show.",
      ),
    ).toBeInTheDocument();
  });

  it("offers the others when one person's file is bad", async () => {
    const { user } = await checkEveryone(
      videoImportPlan({
        ready: false,
        files: [
          videoImportPlan().files[0]!,
          { ...videoImportPlan().files[0]!, refusal: "It is damaged." },
        ],
      }),
    );
    vi.mocked(startVideoImport).mockRejectedValue(new Error("Busy"));
    await user.click(screen.getByRole("button", { name: "Import the others" }));
    expect(await screen.findByText("Busy")).toBeInTheDocument();
    // It never started, so the check stays for another try.
    expect(
      screen.getByRole("button", { name: "Import the others" }),
    ).toBeInTheDocument();
  });

  it("shows the import that runs, and leaves out a person whose track is gone", async () => {
    await checkEveryone();
    act(() =>
      useDawStore.setState({
        videoJob: pipelineJobSnapshot({
          id: "i1",
          kind: "video_import",
          status: "running",
          project_path: PROJECT_PATH,
          message: "Ann, 1 of 2: Copying ann.mov, 12 of 40 GB",
        }),
      }),
    );
    expect(await screen.findByText("Adding camera files")).toBeInTheDocument();
    expect(
      screen.getByText(/^Ann, 1 of 2: Copying ann\.mov, 12 of 40 GB/),
    ).toBeInTheDocument();
    act(() => {
      useDawStore.setState({ videoJob: null });
      useDawStore.getState().hydrate(
        PROJECT_PATH,
        minimalProject({
          tracks: [sampleTrack({ id: "t-ann", label: "ann" })],
        }),
      );
    });
    expect(screen.queryByText(/one camera each/)).toBeNull();
  });

  async function emptyShow() {
    useDawStore
      .getState()
      .hydrate(PROJECT_PATH, minimalProject({ tracks: [] }));
    useDawStore.setState({ guestMode: null });
    vi.mocked(fetchVideoCameras).mockResolvedValue({
      visible: false,
      cameras: [],
    });
    const user = userEvent.setup();
    const { container } = renderPanel();
    await screen.findByLabelText("Camera files (one per line)");
    return { user, container };
  }

  function importOfPeople(result: Partial<CamerasImportResult>) {
    const job = pipelineJobSnapshot({ id: "i1", kind: "video_import" });
    vi.mocked(startVideoImport).mockResolvedValue(job);
    vi.mocked(followJobToOk).mockResolvedValue({
      ...job,
      status: "ok",
      result: {
        imported: [],
        new_people: [],
        sound_notes: [],
        present: [],
        refused: [],
        synced: [],
        not_heard: [],
        missing: [],
        changed: [],
        by_timecode: [],
        to_check: [],
        sync_failed: false,
        ...result,
      },
    });
  }

  it("starts a show from camera files, one new person each", async () => {
    const { user, container } = await emptyShow();
    const file = first(videoImportPlan().files);
    vi.mocked(planVideoImport).mockResolvedValue(
      videoImportPlan({
        ready: false,
        files: [
          file,
          file,
          file,
          { ...file, refusal: "wide.mp4 has no sound." },
        ],
        people: [
          { label: "Ben", files: [2] },
          { label: "Ava", files: [0] },
          { label: "Cy", files: [1] },
        ],
      }),
    );
    expect(screen.getByRole("button", { name: "New person" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    // Their sound is the track, so there is no offset to type.
    expect(screen.queryByLabelText("Manual offset (sec)")).toBeNull();
    expect(screen.getByLabelText("Their name (optional)")).toBeInTheDocument();
    await expectNoA11yViolations(container);
    await user.type(
      screen.getByLabelText("Camera files (one per line)"),
      "/shoot/Ava.mp4\n/shoot/Cy.mp4\n/shoot/Ben.mp4\n/shoot/wide.mp4",
    );
    await user.click(screen.getByRole("button", { name: "Import camera" }));
    const files = [
      "/shoot/Ava.mp4",
      "/shoot/Cy.mp4",
      "/shoot/Ben.mp4",
      "/shoot/wide.mp4",
    ];
    expect(planVideoImport).toHaveBeenCalledWith(
      expect.objectContaining({
        sourcePaths: files,
        newPeoplePaths: files,
        newPersonLabel: "",
      }),
    );
    importOfPeople({
      imported: ["Ben", "Ava"],
      new_people: ["Ben", "Ava"],
      refused: [{ label: "Cy", reason: "The disk is full." }],
    });
    await user.click(
      await screen.findByRole("button", { name: "Import the others" }),
    );
    expect(
      await screen.findByText(
        "Added Ben and Ava, each with their sound and camera. Cy wasn't imported: The disk is full.",
      ),
    ).toBeInTheDocument();
    expect(startCameraImport).not.toHaveBeenCalled();
    expect(first(vi.mocked(startVideoImport).mock.calls)[0].cameras).toEqual([
      { label: "Ben", sourcePaths: ["/shoot/Ben.mp4"], followsTrackId: null },
      { label: "Ava", sourcePaths: ["/shoot/Ava.mp4"], followsTrackId: null },
      { label: "Cy", sourcePaths: ["/shoot/Cy.mp4"], followsTrackId: null },
    ]);
    // What didn't come in stays to try again.
    expect(screen.getByLabelText("Camera files (one per line)")).toHaveValue(
      "/shoot/Cy.mp4\n/shoot/wide.mp4",
    );
    // The show has people now, and the next file is of someone new too.
    act(() =>
      useDawStore.getState().hydrate(
        PROJECT_PATH,
        minimalProject({
          tracks: [sampleTrack({ id: "ava", label: "Ava" })],
        }),
      ),
    );
    expect(screen.getByRole("button", { name: "New person" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await user.click(screen.getByRole("button", { name: "Ava" }));
    expect(screen.getByLabelText("Manual offset (sec)")).toBeInTheDocument();
  });

  it("says that nothing changed when the import of one new person is cancelled", async () => {
    const { user } = await emptyShow();
    vi.mocked(planVideoImport).mockResolvedValue(
      videoImportPlan({ people: [{ label: "Ava", files: [0] }] }),
    );
    await user.type(
      screen.getByLabelText("Camera files (one per line)"),
      "/shoot/Ava.mp4",
    );
    await user.click(screen.getByRole("button", { name: "Import camera" }));
    const job = pipelineJobSnapshot({ id: "i1", kind: "video_import" });
    vi.mocked(startVideoImport).mockResolvedValue(job);
    vi.mocked(followJobToOk).mockRejectedValue(
      new JobCancelledError(job, "Cancelled"),
    );
    await user.click(await screen.findByRole("button", { name: "Add Ava" }));
    expect(
      await screen.findByText("Cancelled. The cameras stay as they were."),
    ).toBeInTheDocument();
  });

  it("says why someone of a folder is not to become a new person", async () => {
    const { user } = await emptyShow();
    const { people, ...found } = scannedPeople();
    vi.mocked(discoverVideoCameraFolder).mockResolvedValue({
      ...found,
      people: people.slice(3),
    });
    await user.type(screen.getByLabelText("Recording folder"), "zoom");
    await user.click(screen.getByRole("button", { name: "Scan folder" }));
    expect(
      await screen.findByText(
        "Add Dee.wav to the show first. It has their sound.",
      ),
    ).toBeInTheDocument();
  });

  it("adds everyone of a folder of videos without audio files", async () => {
    const { user } = await emptyShow();
    const { people, ...found } = scannedPeople();
    vi.mocked(discoverVideoCameraFolder).mockResolvedValue({
      ...found,
      people: people.slice(0, 2).map((person) => ({
        ...person,
        audio_paths: [],
        suggested_track_id: null,
      })),
    });
    await user.type(screen.getByLabelText("Recording folder"), "zoom");
    await user.click(screen.getByRole("button", { name: "Scan folder" }));
    expect(
      await screen.findByText(
        "New in the show, with the sound of their files: Ann, Bob.",
      ),
    ).toBeInTheDocument();
    vi.mocked(planVideoImport).mockResolvedValue(
      videoImportPlan({ people: [{ label: "Bob take", files: [1] }] }),
    );
    await user.click(screen.getByRole("button", { name: "Add 2 people" }));
    // Ann's file is bad, and the folder says what Bob is called.
    importOfPeople({ imported: ["Bob"], new_people: ["Bob"] });
    await user.click(await screen.findByRole("button", { name: "Add Bob" }));
    expect(
      await screen.findByText("Added Bob with their sound and camera."),
    ).toBeInTheDocument();
    expect(first(vi.mocked(startVideoImport).mock.calls)[0].cameras).toEqual([
      { label: "Bob", sourcePaths: ["zoom/Bob-0.mp4"], followsTrackId: null },
    ]);

    // One of them alone fills the form in as a new person.
    await user.click(
      screen.getByRole("button", { name: "Use for import: Ann, recording 1" }),
    );
    expect(screen.getByLabelText("Their name (optional)")).toHaveValue("Ann");
  });

  it("shows Checking cameras status while loading, supports Refresh cameras recovery and reload, and sets aria-busy", async () => {
    setHostProject();
    const initialLoad = deferredPromise<VideoCamerasSnapshot>();
    const retryLoad = deferredPromise<VideoCamerasSnapshot>();
    const reload = deferredPromise<VideoCamerasSnapshot>();

    vi.mocked(fetchVideoCameras)
      .mockReturnValueOnce(initialLoad.promise)
      .mockReturnValueOnce(retryLoad.promise)
      .mockReturnValueOnce(reload.promise);

    const user = userEvent.setup();
    const { container } = renderPanel(true);

    const panel = screen.getByRole("region", { name: "Video cameras" });
    expect(panel).toHaveAttribute("aria-busy", "true");
    expect(within(panel).getByText("Checking cameras…")).toHaveAttribute(
      "role",
      "status",
    );
    expect(within(panel).queryByText("No cameras imported yet.")).toBeNull();
    expect(
      within(panel).getByRole("group", { name: "Scan a recording folder" }),
    ).toBeInTheDocument();

    const refreshBtn = within(panel).getByRole("button", {
      name: "Refresh cameras",
    });
    expect(refreshBtn).toBeGated();
    expectTip(refreshBtn, "Refreshing cameras.");
    expect(refreshBtn).toHaveAttribute("aria-busy", "true");

    initialLoad.reject(new Error("Cameras offline"));
    expect(
      await within(panel).findByText("Cameras offline"),
    ).toBeInTheDocument();
    expect(panel).not.toHaveAttribute("aria-busy");
    expect(
      within(panel).getByRole("button", { name: "Refresh cameras" }),
    ).toBeEnabled();
    await expectNoA11yViolations(container);

    // Clicking Refresh cameras after initial error recovers to loaded camera list.
    await user.click(
      within(panel).getByRole("button", { name: "Refresh cameras" }),
    );
    expect(panel).toHaveAttribute("aria-busy", "true");
    expect(
      within(panel).getByRole("button", { name: "Refresh cameras" }),
    ).toBeGated();
    expectTip(
      within(panel).getByRole("button", { name: "Refresh cameras" }),
      "Refreshing cameras.",
    );

    retryLoad.resolve({
      visible: true,
      cameras: [videoCamera({ camera_id: "cam-a", label: "Host Cam" })],
    });
    expect(await within(panel).findByDisplayValue("Host Cam")).toBeVisible();
    expect(panel).not.toHaveAttribute("aria-busy");

    // Clicking Refresh cameras while cameras are loaded refreshes cleanly.
    await user.click(
      within(panel).getByRole("button", { name: "Refresh cameras" }),
    );
    expect(panel).toHaveAttribute("aria-busy", "true");
    expect(
      within(panel).getByRole("button", { name: "Refresh cameras" }),
    ).toBeGated();

    reload.resolve({
      visible: true,
      cameras: [
        videoCamera({ camera_id: "cam-a", label: "Host Cam" }),
        videoCamera({ camera_id: "cam-b", label: "Guest Cam" }),
      ],
    });
    expect(
      await within(panel).findByDisplayValue("Guest Cam"),
    ).toBeInTheDocument();
    expect(panel).not.toHaveAttribute("aria-busy");
    await expectNoA11yViolations(container);
  });
});
