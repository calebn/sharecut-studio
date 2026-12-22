import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { seekTransport } from "../commands/seek";
import type { VideoWorkspaceTabId } from "../hooks/useVideoWorkspace";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import {
  programCamera,
  programShot,
  programView,
} from "../test/programFixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  overlayEntry,
  overlayListResponse,
} from "../test/videoOverlaysFixtures";
import { VideoWorkspacePanel } from "./VideoWorkspacePanel";

vi.mock("../commands/seek", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../commands/seek")>()),
  seekTransport: vi.fn().mockResolvedValue({ status: "ok" }),
}));

const PROJECT_PATH = "/episodes/ep-18/episode.sharecut";
const DIRECTED = programView({
  mode: "auto",
  cameras: [
    programCamera("cam-a", { label: "Host Camera" }),
    programCamera("cam-b", { label: "Guest Camera" }),
  ],
  shots: [
    programShot("shot-auto-1", 0, 8, "cam-a"),
    programShot("shot-auto-2", 8, 16, "cam-b"),
  ],
});

function models(video: boolean): ModelsApi {
  return {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video,
  };
}

function setHostProject(path = PROJECT_PATH) {
  useDawStore.getState().hydrate(
    path,
    minimalProject({
      tracks: [sampleTrack({ id: "track-1", label: "Host" })],
    }),
  );
  useDawStore.setState({ guestMode: null });
}

function clearHostProject() {
  useDawStore.setState({ guestMode: null, project: null, projectPath: "" });
}

function renderWorkspace(
  video: boolean,
  options?: {
    readonly initialTab?: VideoWorkspaceTabId;
    readonly renderPanel?: (tab: VideoWorkspaceTabId) => React.ReactNode;
  },
) {
  return render(
    <ModelsContext.Provider value={models(video)}>
      <main>
        <VideoWorkspacePanel
          initialTab={options?.initialTab}
          renderPanel={options?.renderPanel}
        />
      </main>
    </ModelsContext.Provider>,
  );
}

beforeEach(() => {
  localStorage.clear();
  clearHostProject();
});

afterEach(() => {
  localStorage.clear();
  clearHostProject();
  vi.restoreAllMocks();
});

describe("VideoWorkspacePanel", () => {
  it("renders nothing and makes zero network calls when video disabled, guest, blank, or Home", () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");
    const renderSpy = vi.fn((tab: VideoWorkspaceTabId) => <div>{tab}</div>);

    setHostProject();
    const r1 = renderWorkspace(false, { renderPanel: renderSpy });
    expect(r1.container.querySelector("section")).toBeNull();
    r1.unmount();

    useDawStore.setState({ guestMode: "tok" });
    const r2 = renderWorkspace(true, { renderPanel: renderSpy });
    expect(r2.container.querySelector("section")).toBeNull();
    r2.unmount();

    setHostProject("share:tok-1");
    const rShare = renderWorkspace(true, { renderPanel: renderSpy });
    expect(rShare.container.querySelector("section")).toBeNull();
    rShare.unmount();

    setHostProject("   ");
    const rBlank = renderWorkspace(true, { renderPanel: renderSpy });
    expect(rBlank.container.querySelector("section")).toBeNull();
    rBlank.unmount();

    clearHostProject();
    const r3 = renderWorkspace(true, { renderPanel: renderSpy });
    expect(r3.container.querySelector("section")).toBeNull();
    r3.unmount();

    expect(renderSpy).not.toHaveBeenCalled();
    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("lazily mounts only the active tab panel and switches via click and WAI-ARIA keyboard navigation", async () => {
    const mountedTabs: VideoWorkspaceTabId[] = [];
    const renderStub = (tab: VideoWorkspaceTabId) => {
      mountedTabs.push(tab);
      return <div data-testid={`panel-${tab}`}>Active view: {tab}</div>;
    };

    setHostProject();
    const { container } = renderWorkspace(true, {
      initialTab: "monitor",
      renderPanel: renderStub,
    });

    expect(mountedTabs).toEqual(["monitor"]);
    expect(screen.getByTestId("panel-monitor")).toBeInTheDocument();
    expect(screen.queryByTestId("panel-cameras")).toBeNull();

    const monitorTab = screen.getByRole("tab", { name: "Monitor" });
    const camerasTab = screen.getByRole("tab", { name: "Cameras" });
    const captureTab = screen.getByRole("tab", { name: "Capture" });

    expect(monitorTab).toHaveAttribute("aria-selected", "true");
    expect(monitorTab).toHaveAttribute("tabindex", "0");
    expect(camerasTab).toHaveAttribute("tabindex", "-1");

    monitorTab.focus();
    await userEvent.keyboard("{ArrowRight}");
    expect(camerasTab).toHaveFocus();
    expect(camerasTab).toHaveAttribute("aria-selected", "true");
    expect(screen.getByTestId("panel-cameras")).toBeInTheDocument();
    expect(screen.queryByTestId("panel-monitor")).toBeNull();
    expect(mountedTabs).toEqual(["monitor", "cameras"]);

    await userEvent.keyboard("{End}");
    expect(captureTab).toHaveFocus();
    expect(screen.getByTestId("panel-capture")).toBeInTheDocument();

    await userEvent.keyboard("{Home}");
    expect(monitorTab).toHaveFocus();
    expect(screen.getByTestId("panel-monitor")).toBeInTheDocument();

    await userEvent.keyboard("{ArrowLeft}");
    expect(captureTab).toHaveFocus();
    expect(screen.getByTestId("panel-capture")).toBeInTheDocument();

    await userEvent.click(screen.getByRole("tab", { name: "Reframe" }));
    expect(screen.getByTestId("panel-reframe")).toBeInTheDocument();
    expect(
      screen.getByRole("tabpanel", { name: "Reframe" }),
    ).toBeInTheDocument();

    await userEvent.click(screen.getByRole("tab", { name: "Program" }));
    expect(screen.getByTestId("panel-program")).toBeInTheDocument();
    expect(
      screen.getByRole("tabpanel", { name: "Program" }),
    ).toBeInTheDocument();

    await expectNoA11yViolations(container);
  });

  it("shows empty state on Monitor when 0 cameras exist and jumps to Cameras on click", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(
      async () =>
        new Response(JSON.stringify({ visible: false, cameras: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );

    setHostProject();
    renderWorkspace(true, { initialTab: "monitor" });

    await waitFor(() => {
      expect(screen.getByText("No video cameras yet")).toBeInTheDocument();
    });

    await userEvent.click(screen.getByRole("button", { name: "Open Cameras" }));
    expect(screen.getByRole("tab", { name: "Cameras" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });

  it("mounts the real default panel cleanly without firing other tabs' network requests", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify({ visible: false }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    setHostProject();
    renderWorkspace(true, { initialTab: "capture" });

    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledTimes(1);
    });
    const calledUrl = fetchSpy.mock.calls[0]?.[0];
    expect(typeof calledUrl === "string" ? calledUrl : "").toContain(
      "/api/video/native-capture/backend",
    );
  });

  it("jumps from Cameras to Reframe with the clicked camera pre-selected", async () => {
    const camerasPayload = {
      visible: true,
      cameras: [
        {
          camera_id: "cam-a",
          label: "Host Camera",
          follows_track_id: "track-1",
          wide: false,
          media: [],
        },
        {
          camera_id: "cam-b",
          label: "Guest Camera",
          follows_track_id: "track-2",
          wide: false,
          media: [],
        },
      ],
    };
    let resolveReframeFetch!: (res: Response) => void;
    let fetchCount = 0;
    vi.spyOn(globalThis, "fetch").mockImplementation(async () => {
      fetchCount += 1;
      if (fetchCount === 1) {
        return new Response(JSON.stringify(camerasPayload), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Promise<Response>((resolve) => {
        resolveReframeFetch = resolve;
      });
    });

    setHostProject();
    const user = userEvent.setup();
    renderWorkspace(true, { initialTab: "cameras" });

    await user.click(
      await screen.findByRole("button", { name: "Reframe Guest Camera" }),
    );
    expect(screen.getByRole("tab", { name: "Reframe" })).toHaveAttribute(
      "aria-selected",
      "true",
    );

    resolveReframeFetch(
      new Response(JSON.stringify(camerasPayload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    const reframePanel = await screen.findByRole("region", {
      name: "Video reframe and captions",
    });
    const guestBtn = reframePanel.querySelector(
      'button[aria-pressed="true"]',
    ) as HTMLElement | null;
    expect(guestBtn).toHaveTextContent("Guest Camera");
  });

  it("jumps from Program to Reframe with the active shot and its camera pre-selected", async () => {
    const syncedMedia = {
      media_id: "m-1",
      source_id: "src-1",
      kind: "video",
      label: "clip.mp4",
      display_path: "cameras/clip.mp4",
      storage_mode: "reference",
      quick_fp: "fp-1",
      size_bytes: 1024,
      duration_sec: 16,
      width: 1920,
      height: 1080,
      codec: "h264",
      synced: true,
      sync: [],
    };
    const camerasPayload = {
      visible: true,
      cameras: [
        {
          camera_id: "cam-a",
          label: "Host Camera",
          follows_track_id: "track-1",
          wide: false,
          media: [syncedMedia],
        },
        {
          camera_id: "cam-b",
          label: "Guest Camera",
          follows_track_id: "track-2",
          wide: false,
          media: [{ ...syncedMedia, media_id: "m-2", quick_fp: "fp-2" }],
        },
      ],
    };
    vi.spyOn(globalThis, "fetch").mockImplementation(
      async () =>
        new Response(JSON.stringify(camerasPayload), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );

    useDawStore.getState().hydrate(PROJECT_PATH, {
      ...minimalProject({
        tracks: [
          sampleTrack({ id: "track-1", label: "Host" }),
          sampleTrack({ id: "track-2", label: "Guest" }),
        ],
      }),
      video: DIRECTED,
    });
    useDawStore.setState({ guestMode: null });

    const user = userEvent.setup();
    renderWorkspace(true, { initialTab: "program" });

    const shotsGroup = await screen.findByRole("group", {
      name: "Program shots",
    });
    const shotButtons = shotsGroup.querySelectorAll("button");
    await user.click(shotButtons[1]!);

    await user.click(screen.getByRole("button", { name: "Reframe…" }));
    expect(screen.getByRole("tab", { name: "Reframe" })).toHaveAttribute(
      "aria-selected",
      "true",
    );

    const reframePanel = await screen.findByRole("region", {
      name: "Video reframe and captions",
    });
    expect(screen.getByLabelText("Shot ID")).toHaveValue("shot-auto-2");
    const pressedCam = reframePanel.querySelector(
      'button[aria-pressed="true"]',
    );
    expect(pressedCam).toHaveTextContent("Guest Camera");

    // Clearing and typing a custom Shot ID in Reframe must persist cleanly even with non-empty project shots.
    const shotInput = screen.getByLabelText("Shot ID");
    await user.clear(shotInput);
    expect(shotInput).toHaveValue("");
    await user.type(shotInput, "custom-shot-7");
    expect(shotInput).toHaveValue("custom-shot-7");
  });

  it("preserves cleared and typed Shot ID in Reframe when project.video.program.shots is populated", async () => {
    const camerasPayload = {
      visible: true,
      cameras: [
        {
          camera_id: "cam-a",
          label: "Host Camera",
          follows_track_id: "track-1",
          wide: false,
          media: [],
        },
      ],
    };
    vi.spyOn(globalThis, "fetch").mockResolvedValue(
      new Response(JSON.stringify(camerasPayload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
    );

    const projectWithShots = {
      ...minimalProject({
        tracks: [sampleTrack({ id: "track-1", label: "Host" })],
      }),
      video: programView({
        shots: [
          programShot("shot-prog-1", 0, 4, "cam-a"),
          programShot("shot-prog-2", 4, 8, "cam-a"),
        ],
      }),
    };
    useDawStore.getState().hydrate(PROJECT_PATH, projectWithShots);
    useDawStore.setState({ guestMode: null });

    const user = userEvent.setup();
    renderWorkspace(true, { initialTab: "reframe" });

    const shotInput = await screen.findByLabelText("Shot ID");
    expect(shotInput).toHaveValue("shot-prog-1");
    await user.clear(shotInput);
    expect(shotInput).toHaveValue("");
    await user.type(shotInput, "shot-custom");
    expect(shotInput).toHaveValue("shot-custom");
  });

  it("supports 4-way camera jumps across Cameras -> Monitor -> Reframe and Program -> Monitor", async () => {
    const syncedMedia = {
      media_id: "m-1",
      source_id: "src-1",
      kind: "video",
      label: "clip.mp4",
      display_path: "cameras/cam-a.mp4",
      storage_mode: "reference",
      quick_fp: "fp-1",
      size_bytes: 1024,
      duration_sec: 30,
      width: 1920,
      height: 1080,
      codec: "h264",
      synced: true,
      sync: [],
    };
    const camerasPayload = {
      visible: true,
      cameras: [
        {
          camera_id: "cam-a",
          label: "Host Camera",
          follows_track_id: "track-1",
          wide: false,
          media: [syncedMedia],
        },
        {
          camera_id: "cam-b",
          label: "Guest Camera",
          follows_track_id: "track-2",
          wide: false,
          media: [{ ...syncedMedia, media_id: "m-2", quick_fp: "fp-2" }],
        },
      ],
    };
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url =
        typeof input === "string"
          ? input
          : input instanceof Request
            ? input.url
            : input.href;
      if (url.includes("/api/video/overlays")) {
        return new Response(JSON.stringify({ visible: false, overlays: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.includes("/api/video/manifest")) {
        return new Response(
          JSON.stringify({
            schema_version: 1,
            audience: "host",
            quick_fp: "fp-2",
            duration_sec: 30,
            tiers: {},
            sprites: [],
            stills: [],
            manifest_version: "v1",
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify(camerasPayload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    useDawStore.getState().hydrate(PROJECT_PATH, {
      ...minimalProject({
        tracks: [
          sampleTrack({ id: "track-1", label: "Host" }),
          sampleTrack({ id: "track-2", label: "Guest" }),
        ],
      }),
      video: DIRECTED,
    });
    useDawStore.setState({ guestMode: null });

    const user = userEvent.setup();
    renderWorkspace(true, { initialTab: "cameras" });

    // Cameras -> Monitor on Guest Camera
    await user.click(
      await screen.findByRole("button", {
        name: "Open Guest Camera in Monitor",
      }),
    );
    expect(screen.getByRole("tab", { name: "Monitor" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    const angleGroup = await screen.findByRole("group", {
      name: "Camera angle",
    });
    expect(
      angleGroup.querySelector('button[aria-pressed="true"]'),
    ).toHaveTextContent("Guest Camera");
    // It was opened for one camera, so it shows that one and not the show.
    expect(screen.getByRole("button", { name: "Single" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );

    // Monitor -> Reframe keeps Guest Camera focused
    await user.click(screen.getByRole("button", { name: "Reframe" }));
    expect(screen.getByRole("tab", { name: "Reframe" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    const reframePanel = await screen.findByRole("region", {
      name: "Video reframe and captions",
    });
    await waitFor(() => {
      expect(
        reframePanel.querySelector('button[aria-pressed="true"]'),
      ).toHaveTextContent("Guest Camera");
    });

    // Program -> Monitor focuses Host Camera on shot 1
    await user.click(screen.getByRole("tab", { name: "Program" }));
    await user.click(
      await screen.findByRole("button", { name: "Open Monitor" }),
    );
    expect(screen.getByRole("tab", { name: "Monitor" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    await waitFor(() => {
      const updatedAngleGroup = screen.getByRole("group", {
        name: "Camera angle",
      });
      expect(
        updatedAngleGroup.querySelector('button[aria-pressed="true"]'),
      ).toHaveTextContent("Host Camera");
    });
    expect(
      within(screen.getByRole("group", { name: "Monitor layout" })).getByRole(
        "button",
        { name: "Program" },
      ),
    ).toHaveAttribute("aria-pressed", "true");
  });

  it("jumps from Overlays Preview button to Monitor tab and seeks transport past overlay fade-in", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url =
        typeof input === "string"
          ? input
          : input instanceof Request
            ? input.url
            : input.href;
      if (url.includes("/api/video/overlays")) {
        return new Response(
          JSON.stringify(
            overlayListResponse({
              overlays: [
                overlayEntry({
                  id: "ov-jump",
                  start_sec: 14.5,
                  end_sec: 18.5,
                }),
              ],
            }),
          ),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      return new Response(JSON.stringify({ visible: false, cameras: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    setHostProject();
    const user = userEvent.setup();
    renderWorkspace(true, { initialTab: "overlays" });

    await user.click(
      await screen.findByRole("button", {
        name: "Preview overlay ov-jump in Monitor",
      }),
    );

    expect(seekTransport).toHaveBeenCalledWith(14.8, null);
    expect(screen.getByRole("tab", { name: "Monitor" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });

  it("shows empty state on Segments when 0 cameras exist and jumps to Cameras on click", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(
      async () =>
        new Response(JSON.stringify({ visible: false, cameras: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );

    setHostProject();
    renderWorkspace(true, { initialTab: "segments" });

    expect(await screen.findByText("No video cameras yet")).toBeInTheDocument();
    expect(
      screen.getByText(
        "Add or link a camera in Cameras to inspect landed video segments.",
      ),
    ).toBeInTheDocument();

    await userEvent.click(screen.getByRole("button", { name: "Open Cameras" }));
    expect(screen.getByRole("tab", { name: "Cameras" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
  });

  it("syncs Segments camera focus with Monitor and Reframe across workspace tabs", async () => {
    const camerasPayload = {
      visible: true,
      cameras: [
        {
          camera_id: "cam-a",
          label: "Host Camera",
          follows_track_id: "track-1",
          wide: false,
          media: [],
        },
        {
          camera_id: "cam-b",
          label: "Guest Camera",
          follows_track_id: "track-2",
          wide: false,
          media: [],
        },
      ],
    };
    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url =
        typeof input === "string"
          ? input
          : input instanceof Request
            ? input.url
            : input.href;
      if (url.includes("/segments/continuity")) {
        const camId = url.includes("/cameras/cam-b/") ? "cam-b" : "cam-a";
        return new Response(
          JSON.stringify({
            visible: true,
            take_id: "take-sync",
            camera_id: camId,
            spans: [
              {
                segment_index: 0,
                media_id: `${camId}-m0`,
                rung_id: "1080p30",
                width: 1920,
                height: 1080,
                fps: 30,
                timeline_start_sec: 0,
                timeline_end_sec: 60,
                is_rung_transition: false,
                gap_before_sec: 0,
              },
            ],
            rung_sequence: ["1080p30"],
            rung_transition_count: 0,
            missing_segment_indices: [],
            has_gaps: false,
            total_playable_duration_sec: 60,
            remux_required: false,
          }),
          { status: 200, headers: { "Content-Type": "application/json" } },
        );
      }
      if (url.includes("/api/video/overlays")) {
        return new Response(JSON.stringify({ visible: false, overlays: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response(JSON.stringify(camerasPayload), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      });
    });

    setHostProject();
    const user = userEvent.setup();
    renderWorkspace(true, { initialTab: "segments" });

    const guestRadio = await screen.findByRole("radio", {
      name: "Guest Camera",
    });
    await user.click(guestRadio);
    await waitFor(() =>
      expect(guestRadio).toHaveAttribute("aria-checked", "true"),
    );

    await user.click(screen.getByRole("button", { name: "Open in Monitor" }));
    expect(screen.getByRole("tab", { name: "Monitor" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    const angleGroup = await screen.findByRole("group", {
      name: "Camera angle",
    });
    expect(
      angleGroup.querySelector('button[aria-pressed="true"]'),
    ).toHaveTextContent("Guest Camera");

    await user.click(screen.getByRole("tab", { name: "Segments" }));
    await waitFor(() =>
      expect(
        screen.getByRole("radio", { name: "Guest Camera" }),
      ).toHaveAttribute("aria-checked", "true"),
    );
    await user.click(screen.getByRole("button", { name: "Reframe" }));
    expect(screen.getByRole("tab", { name: "Reframe" })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    const reframePanel = await screen.findByRole("region", {
      name: "Video reframe and captions",
    });
    await waitFor(() => {
      expect(
        reframePanel.querySelector('button[aria-pressed="true"]'),
      ).toHaveTextContent("Guest Camera");
    });
  });
});
