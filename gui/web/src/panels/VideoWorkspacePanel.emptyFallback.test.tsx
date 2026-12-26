import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { VideoWorkspacePanel } from "./VideoWorkspacePanel";

const PROJECT_PATH = "/episodes/ep-empty/episode.sharecut";

function models(video: boolean): ModelsApi {
  return {
    ...modelsApi({ status: modelStatus(registryRows()) }),
    video,
  };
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

beforeEach(() => {
  localStorage.clear();
  setHostProject();
  vi.spyOn(globalThis, "fetch").mockImplementation(
    async () =>
      new Response(JSON.stringify({ visible: false, cameras: [] }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
  );
});

afterEach(() => {
  localStorage.clear();
  useDawStore.setState({ guestMode: null, project: null, projectPath: "" });
  vi.restoreAllMocks();
});

describe("VideoWorkspacePanel zero-camera emptyFallback", () => {
  it.each(["program", "reframe", "overlays", "export"] as const)(
    "renders zero-camera fallback with Open Cameras on %s tab and navigates to Cameras cleanly",
    async (tabId) => {
      const user = userEvent.setup();
      const { container } = render(
        <ModelsContext.Provider value={models(true)}>
          <main>
            <VideoWorkspacePanel initialTab={tabId} />
          </main>
        </ModelsContext.Provider>,
      );

      await waitFor(() => {
        expect(screen.getByText("No video cameras yet")).toBeInTheDocument();
      });
      const openBtn = screen.getByRole("button", { name: "Open Cameras" });
      await expectNoA11yViolations(container);

      await user.click(openBtn);
      expect(screen.getByRole("tab", { name: "Cameras" })).toHaveAttribute(
        "aria-selected",
        "true",
      );
    },
  );
});
