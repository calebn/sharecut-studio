import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { VideoWorkspaceTabId } from "../hooks/useVideoWorkspace";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { VideoWorkspacePanel } from "./VideoWorkspacePanel";

const PROJECT_PATH = "/episodes/ep-18/episode.sharecut";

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
});
