import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { VideoExportReadinessResponse } from "../../api";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { minimalProject } from "../../test/fixtures";
import { programCamera, programView } from "../../test/programFixtures";
import {
  DESKTOP_HOST,
  modelStatus,
  modelsApi,
  modelsWrapper,
  registryRows,
} from "../../test/renderWithModels";
import { HISTORY_ROOT_ID, parseHistoryEntryId } from "../../types/project";
import { DeliverStage, type DeliverStageProps } from "./DeliverStage";
import {
  CHAPTERS,
  CLEAR_FACTS,
  CLIPS,
  DONE,
  NEVER,
  SETTINGS,
  TOTAL,
} from "./deliverFixture";
import { seedDeliverView, TRANSCRIPT_OPEN } from "./deliverWideFixture";
import { listenOf } from "./listenFixture";

const mocks = vi.hoisted(() => ({
  fetchVideoExportReadiness:
    vi.fn<
      (opts: {
        projectPath: string;
        presetId?: string;
        signal?: AbortSignal;
      }) => Promise<VideoExportReadinessResponse>
    >(),
}));

vi.mock("../../api", async (importOriginal) => {
  const actual = await importOriginal<typeof import("../../api")>();
  return {
    ...actual,
    fetchVideoExportReadiness: mocks.fetchVideoExportReadiness,
  };
});

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason?: unknown) => void;
  const promise = new Promise<T>((res, rej) => {
    resolve = res;
    reject = rej;
  });
  return { promise, resolve, reject };
}

function makeWrapper(video: boolean) {
  return modelsWrapper(
    modelsApi({
      status: modelStatus(registryRows(), {
        host: { ...DESKTOP_HOST, video },
      }),
    }),
  );
}

function setStoreProject(
  cameras: number,
  guestMode: "review" | "record" | null = null,
  historyHeadId?: string,
) {
  const project = minimalProject();
  if (historyHeadId) {
    const parsed = parseHistoryEntryId(historyHeadId);
    if (parsed) {
      project.history = {
        ...project.history,
        head_id: parsed,
        edit_head_id: parsed,
      };
    }
  }
  if (cameras > 0) {
    const camList = Array.from({ length: cameras }, (_, i) =>
      programCamera(`cam-${String(i + 1)}`),
    );
    project.video = programView({ cameras: camList });
  }
  useDawStore.setState({ project, guestMode });
}

function makeProps(
  overrides: Partial<DeliverStageProps> = {},
): DeliverStageProps {
  return {
    projectPath: "/tmp/episodes/ep-1.json",
    facts: CLEAR_FACTS,
    total: TOTAL,
    initialSettings: SETTINGS,
    initialChapters: CHAPTERS,
    initialClips: CLIPS,
    saveTo: "Field Notes/export",
    exportState: NEVER,
    clock: { time: "0:00", total: "52:00" },
    getPlayheadSec: () => 120,
    listenFacts: { kind: "none" },
    listen: listenOf({ url: null }),
    onFix: vi.fn(),
    onExport: vi.fn(),
    onCancel: vi.fn(),
    onChangeFolder: vi.fn(),
    onPlayFrom: vi.fn(),
    onPlayClip: vi.fn(),
    onFindClips: vi.fn(),
    onOpenClipInEdit: vi.fn(),
    ...overrides,
  };
}

describe("DeliverStage video readiness row", () => {
  beforeEach(() => {
    localStorage.clear();
    mocks.fetchVideoExportReadiness.mockReset();
    seedDeliverView("episode", { ...TRANSCRIPT_OPEN, readinessOpen: true });
    useDawStore.setState({ project: null, guestMode: null });
  });

  afterEach(() => {
    useDawStore.setState({ project: null, guestMode: null });
  });

  it("makes zero requests and renders no Video row when PODCAST_VIDEO is off", () => {
    setStoreProject(2);

    render(<DeliverStage {...makeProps()} />, {
      wrapper: makeWrapper(false),
    });

    expect(mocks.fetchVideoExportReadiness).not.toHaveBeenCalled();
    expect(screen.queryByText("Video")).toBeNull();
  });

  it("makes zero requests and renders no Video row for audio-only episodes", () => {
    setStoreProject(0);

    render(<DeliverStage {...makeProps()} />, {
      wrapper: makeWrapper(true),
    });

    expect(mocks.fetchVideoExportReadiness).not.toHaveBeenCalled();
    expect(screen.queryByText("Video")).toBeNull();
  });

  it("makes zero requests for guest, editorReadiness, or share paths", () => {
    setStoreProject(2);

    render(<DeliverStage {...makeProps({ guest: true })} />, {
      wrapper: makeWrapper(true),
    });
    render(<DeliverStage {...makeProps({ editorReadiness: true })} />, {
      wrapper: makeWrapper(true),
    });
    render(
      <DeliverStage {...makeProps({ projectPath: "share:token-abc" })} />,
      { wrapper: makeWrapper(true) },
    );

    expect(mocks.fetchVideoExportReadiness).not.toHaveBeenCalled();
    expect(screen.queryByText("Video")).toBeNull();
  });

  it("shows loading then done state when readiness returns ready, with zero axe violations", async () => {
    setStoreProject(2);
    const gate = deferred<VideoExportReadinessResponse>();
    mocks.fetchVideoExportReadiness.mockReturnValue(gate.promise);

    const { container } = render(<DeliverStage {...makeProps()} />, {
      wrapper: makeWrapper(true),
    });

    expect(mocks.fetchVideoExportReadiness).toHaveBeenCalledTimes(1);
    expect(mocks.fetchVideoExportReadiness.mock.calls[0]?.[0].projectPath).toBe(
      "/tmp/episodes/ep-1.json",
    );
    expect(screen.getByText("Video")).toBeTruthy();
    expect(screen.getByText("Checking video export…")).toBeTruthy();

    gate.resolve({
      visible: true,
      status: "ready",
      encoder_tier: "hw",
      encoder_name: "h264_videotoolbox",
    });

    await waitFor(() => {
      expect(screen.getByText("Ready (h264_videotoolbox)")).toBeTruthy();
    });
    await expectNoA11yViolations(container);
  });

  it("shows blocked detail and routes Fix button to edit stage video target", async () => {
    setStoreProject(2);
    mocks.fetchVideoExportReadiness.mockResolvedValue({
      visible: true,
      status: "blocked",
      unsynced_cameras: 1,
      master_audio_present: true,
      encoder_tier: "hw",
    });
    const onFix = vi.fn();

    render(<DeliverStage {...makeProps({ onFix })} />, {
      wrapper: makeWrapper(true),
    });

    await waitFor(() => {
      expect(screen.getByText("1 unsynced camera")).toBeTruthy();
    });
    const fixButton = screen.getByRole("button", { name: "Fix video export" });
    fireEvent.click(fixButton);
    expect(onFix).toHaveBeenCalledWith("edit", "video");
  });

  it("shows error fallback when readiness fetch rejects", async () => {
    setStoreProject(2);
    mocks.fetchVideoExportReadiness.mockRejectedValue(
      new Error("network down"),
    );

    render(<DeliverStage {...makeProps()} />, {
      wrapper: makeWrapper(true),
    });

    await waitFor(() => {
      expect(screen.getByText("Could not check video export")).toBeTruthy();
    });
  });

  it("re-fetches readiness when Deliver audio export completes or project history advances", async () => {
    setStoreProject(2, null, "head-1");
    mocks.fetchVideoExportReadiness
      .mockResolvedValueOnce({
        visible: true,
        status: "blocked",
        master_audio_present: false,
      })
      .mockResolvedValueOnce({
        visible: true,
        status: "ready",
        encoder_tier: "hw",
        encoder_name: "h264_videotoolbox",
      })
      .mockResolvedValueOnce({
        visible: true,
        status: "blocked",
        unsynced_cameras: 1,
      });

    const wrapper = makeWrapper(true);
    const { rerender } = render(
      <DeliverStage {...makeProps({ exportState: NEVER })} />,
      { wrapper },
    );

    await waitFor(() => {
      expect(screen.getByText("No audible track")).toBeTruthy();
    });
    expect(mocks.fetchVideoExportReadiness).toHaveBeenCalledTimes(1);

    rerender(<DeliverStage {...makeProps({ exportState: DONE })} />);

    await waitFor(() => {
      expect(screen.getByText("Ready (h264_videotoolbox)")).toBeTruthy();
    });
    expect(mocks.fetchVideoExportReadiness).toHaveBeenCalledTimes(2);

    const currentProject = useDawStore.getState().project;
    act(() => {
      useDawStore.setState({
        project: currentProject
          ? {
              ...currentProject,
              history: {
                ...currentProject.history,
                head_id: parseHistoryEntryId("head-2") ?? HISTORY_ROOT_ID,
              },
            }
          : null,
      });
    });

    await waitFor(() => {
      expect(screen.getByText("1 unsynced camera")).toBeTruthy();
    });
    expect(mocks.fetchVideoExportReadiness).toHaveBeenCalledTimes(3);
  });

  it("aborts and ignores stale responses when projectPath changes", async () => {
    setStoreProject(2);
    const firstGate = deferred<VideoExportReadinessResponse>();
    const secondGate = deferred<VideoExportReadinessResponse>();
    const signals: AbortSignal[] = [];

    mocks.fetchVideoExportReadiness.mockImplementation(
      ({ projectPath, signal }) => {
        if (signal) signals.push(signal);
        return projectPath.endsWith("ep-1.json")
          ? firstGate.promise
          : secondGate.promise;
      },
    );

    const wrapper = makeWrapper(true);
    const { rerender } = render(
      <DeliverStage
        {...makeProps({ projectPath: "/tmp/episodes/ep-1.json" })}
      />,
      { wrapper },
    );

    rerender(
      <DeliverStage
        {...makeProps({ projectPath: "/tmp/episodes/ep-2.json" })}
      />,
    );

    expect(mocks.fetchVideoExportReadiness).toHaveBeenCalledTimes(2);
    expect(signals[0]?.aborted).toBe(true);
    expect(signals[1]?.aborted).toBe(false);

    firstGate.resolve({
      visible: true,
      status: "blocked",
      missing_media_count: 1,
    });
    secondGate.resolve({
      visible: true,
      status: "ready",
      encoder_tier: "openh264",
    });

    await waitFor(() => {
      expect(screen.getByText("Ready (software H.264)")).toBeTruthy();
    });
    expect(screen.queryByText("1 missing camera file")).toBeNull();
  });
});
