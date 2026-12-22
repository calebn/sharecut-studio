import { act, renderHook, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  fetchVideoCameras,
  fetchVideoManifest,
  type VideoCameraResponse,
} from "../api";
import { useDawStore } from "../state/dawStore";
import { videoCamera, videoManifest } from "../test/videoMonitorFixtures";
import type { ProjectView } from "../types/project";
import { usePhoneVideoControls } from "./usePhoneVideoControls";
import { useVideoIngest } from "./useVideoIngest";
import { useVideoMonitor } from "./useVideoMonitor";
import { useVideoReframe } from "./useVideoReframe";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoPrepare: vi.fn(async () => []),
  startVideoPrepare: vi.fn(async () => []),
  fetchVideoCameras: vi.fn(),
  fetchVideoManifest: vi.fn(),
  fetchCameraTimelines: vi.fn(async () => ({
    cameras: {},
    picture: [[0, 60, "cam-a", []]],
  })),
}));

const PATH = "/episodes/two-tabs.sharecut";
const FIRST = videoCamera();
const ADDED = videoCamera({ camera_id: "cam-added", label: "Added" });

/** What the host holds, and what every tab hears of it. */
function hostHas(...cameras: VideoCameraResponse[]) {
  vi.mocked(fetchVideoCameras).mockResolvedValue({ visible: true, cameras });
  const rows = cameras.map(({ camera_id: id, media: _media, ...rest }) => ({
    id,
    synced: true,
    framing_default: null,
    ...rest,
  }));
  act(() =>
    useDawStore.setState({
      projectPath: PATH,
      project: {
        video: { cameras: rows, shots: [], outputs: [] },
      } as unknown as ProjectView,
    }),
  );
}

type Surface = {
  readonly cameras: readonly unknown[];
  readonly reloadEpoch?: number;
  readonly activeManifest?: unknown;
};

const OPTIONS = { enabled: true, projectPath: PATH } as const;
const SURFACES: readonly (readonly [string, () => Surface])[] = [
  ["the monitor", () => useVideoMonitor(OPTIONS)],
  ["the phone controls", () => usePhoneVideoControls(OPTIONS)],
  ["the Reframe tab", () => useVideoReframe(OPTIONS)],
  ["the Cameras tab", () => useVideoIngest(OPTIONS)],
];

describe("a camera added in another tab", () => {
  beforeEach(() => {
    vi.mocked(fetchVideoManifest).mockImplementation(async (_path, quickFp) =>
      videoManifest({ quick_fp: quickFp }),
    );
    hostHas(FIRST);
  });
  afterEach(() => {
    vi.clearAllMocks();
    useDawStore.setState({ project: null, projectPath: "" });
  });

  it.each(SURFACES)("shows up in %s", async (_name, useSurface) => {
    const seen: Surface[] = [];
    const { result } = renderHook(() => {
      const surface = useSurface();
      seen.push(surface);
      return surface;
    });
    await waitFor(() => expect(result.current.cameras).toHaveLength(1));
    if ("activeManifest" in result.current) {
      await waitFor(() => expect(result.current.activeManifest).toBeTruthy());
    }
    const before = result.current;
    seen.length = 0;

    hostHas(FIRST, ADDED);
    await waitFor(() => expect(result.current.cameras).toHaveLength(2));
    // What is on screen plays on: no element is made anew, no manifest dropped.
    for (const { reloadEpoch, activeManifest } of seen) {
      expect(reloadEpoch).toBe(before.reloadEpoch);
      expect(activeManifest).toBe(before.activeManifest);
    }
  });

  it("keeps the monitor's picture where its list can't be read just then", async () => {
    const { result } = renderHook(() => useVideoMonitor(OPTIONS));
    await waitFor(() =>
      expect(result.current.cameras[0]?.manifest).toBeTruthy(),
    );
    vi.mocked(fetchVideoManifest).mockRejectedValue(new Error("busy"));
    hostHas(FIRST, ADDED);
    await waitFor(() => expect(result.current.cameras).toHaveLength(2));
    expect(result.current.cameras[0]?.manifest).toBeTruthy();
  });
});
