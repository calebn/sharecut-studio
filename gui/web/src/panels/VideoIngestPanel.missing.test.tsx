import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  fetchVideoCameras,
  followJobToOk,
  JobCancelledError,
  startFindMissing,
  type VideoCamerasSnapshot,
} from "../api";
import { ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import {
  minimalProject,
  pipelineJobSnapshot,
  sampleTrack,
} from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { videoCamera, videoCameraMedia } from "../test/videoMonitorFixtures";
import { VideoIngestPanel } from "./VideoIngestPanel";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoCameras: vi.fn(),
  startFindMissing: vi.fn(),
  followJobToOk: vi.fn(),
}));

const PROJECT_PATH = "/episodes/ep-12/episode.sharecut";
const FIND_ALL = { name: "Find all missing files" };

/** Two files of Ann and one of Ben, the first *gone* of them missing. */
function shows(gone: number): VideoCamerasSnapshot {
  const file = (place: number) =>
    videoCameraMedia({
      media_id: `m${place}`,
      label: `C000${place}.MP4`,
      file_state: place <= gone ? "missing" : "present",
    });
  return {
    visible: true,
    cameras: [
      videoCamera({
        camera_id: "cam-a",
        label: "Ann",
        media: [file(1), file(2)],
      }),
      videoCamera({ camera_id: "cam-b", label: "Ben", media: [file(3)] }),
    ],
  };
}

function renderPanel() {
  const models = modelsApi({ status: modelStatus(registryRows()) });
  return render(
    <ModelsContext.Provider value={{ ...models, video: true }}>
      <VideoIngestPanel />
    </ModelsContext.Provider>,
  );
}

function answers(lines: readonly string[]) {
  const done = pipelineJobSnapshot({
    id: "r1",
    kind: "video_relink",
    status: "ok",
    result: { found: 2, lines: [...lines] },
  });
  vi.mocked(startFindMissing).mockResolvedValue(done);
  vi.mocked(followJobToOk).mockResolvedValue(done);
}

describe("VideoIngestPanel with missing files", () => {
  beforeEach(() => {
    vi.clearAllMocks();
    useDawStore
      .getState()
      .hydrate(
        PROJECT_PATH,
        minimalProject({ tracks: [sampleTrack({ id: "a", label: "Ann" })] }),
      );
  });
  afterEach(() => {
    useDawStore.setState({ project: null, projectPath: "" });
  });

  it("finds them all with one press, and says which are still missing", async () => {
    // The panel can ask again at any time, so the answer goes by whether they were looked for.
    vi.mocked(fetchVideoCameras).mockImplementation(async () =>
      shows(vi.mocked(startFindMissing).mock.calls.length === 0 ? 3 : 1),
    );
    const lines = [
      "Found 2 of 3 camera files. Still missing: C0001.MP4.",
      "C0001.MP4: Search a folder that holds only the right file.",
    ];
    answers(lines);
    const { container } = renderPanel();

    const all = await screen.findByRole("button", FIND_ALL);
    expect(
      screen.getByText("3 camera files aren't where they were."),
    ).toBeVisible();
    expect(all).toBeGated();
    expectTip(all, "Choose the folder or drive that has the files.");
    await expectNoA11yViolations(container);

    await userEvent.type(
      screen.getByLabelText(/^Folders to search/),
      "/Volumes/New drive",
    );
    await userEvent.click(all);

    await vi.waitFor(() => expect(startFindMissing).toHaveBeenCalled());
    expect(startFindMissing).toHaveBeenCalledExactlyOnceWith(
      expect.objectContaining({
        projectPath: PROJECT_PATH,
        searchRoots: ["/Volumes/New drive"],
      }),
    );
    for (const line of lines) {
      expect((await screen.findByText(line)).closest("[role=status]")).not.toBe(
        null,
      );
    }
    // The one that is left has a button of its own.
    expect(screen.queryByRole("button", FIND_ALL)).toBeNull();
    expect(
      screen.getByRole("button", { name: "Find C0001.MP4 of Ann" }),
    ).toBeEnabled();
  });

  it("says that a cancel changed nothing", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue(shows(2));
    answers([]);
    vi.mocked(followJobToOk).mockRejectedValue(
      new JobCancelledError(
        pipelineJobSnapshot({ id: "r1", kind: "video_relink" }),
        "Camera file check cancelled",
      ),
    );
    renderPanel();
    await screen.findByRole("button", FIND_ALL);
    await userEvent.type(screen.getByLabelText(/^Folders to search/), "/new");
    await userEvent.click(screen.getByRole("button", FIND_ALL));
    expect(
      await screen.findByText("Cancelled. The cameras stay as they were."),
    ).toBeVisible();
    expect(screen.getByRole("button", FIND_ALL)).toBeEnabled();
  });

  it("leaves one missing file to its own button", async () => {
    vi.mocked(fetchVideoCameras).mockResolvedValue(shows(1));
    renderPanel();
    await screen.findByText("Can't find this file");
    expect(screen.queryByRole("button", FIND_ALL)).toBeNull();
  });
});
