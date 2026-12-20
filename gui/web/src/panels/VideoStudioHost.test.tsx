import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import { VideoStudioHost } from "./VideoStudioHost";

const PROJECT_PATH = "/episodes/ep-19/episode.sharecut";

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

function renderHost(video: boolean) {
  return render(
    <ModelsContext.Provider value={models(video)}>
      <div data-daw-app-chrome>
        <main>
          <p>Episode content</p>
        </main>
      </div>
      <VideoStudioHost />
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

describe("VideoStudioHost", () => {
  it("renders null with zero DOM nodes and zero network calls when video is off, guest, or Home", () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch");

    setHostProject();
    const rOff = render(
      <ModelsContext.Provider value={models(false)}>
        <VideoStudioHost />
      </ModelsContext.Provider>,
    );
    expect(rOff.container).toBeEmptyDOMElement();
    rOff.unmount();

    useDawStore.setState({ guestMode: "tok" });
    const rGuest = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoStudioHost />
      </ModelsContext.Provider>,
    );
    expect(rGuest.container).toBeEmptyDOMElement();
    rGuest.unmount();

    clearHostProject();
    const rHome = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoStudioHost />
      </ModelsContext.Provider>,
    );
    expect(rHome.container).toBeEmptyDOMElement();
    rHome.unmount();

    expect(fetchSpy).not.toHaveBeenCalled();
  });

  it("mounts trigger without eager network calls, opens Video studio lazily, restores focus on close, and passes axe", async () => {
    const fetchSpy = vi.spyOn(globalThis, "fetch").mockImplementation(
      async () =>
        new Response(JSON.stringify({ visible: false, cameras: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );

    setHostProject();
    const { container } = renderHost(true);

    const trigger = screen.getByRole("button", { name: "Video" });
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(fetchSpy).not.toHaveBeenCalled();
    await expectNoA11yViolations(container);

    await userEvent.click(trigger);
    await waitFor(() => {
      expect(
        screen.getByRole("dialog", { name: "Video studio" }),
      ).toBeInTheDocument();
    });
    expect(screen.getByRole("tablist", { name: "Video studio" })).toBeVisible();
    await waitFor(() => {
      expect(fetchSpy).toHaveBeenCalledTimes(1);
    });
    await expectNoA11yViolations(document.body);

    await userEvent.click(screen.getByRole("button", { name: "Close" }));
    await waitFor(() => {
      expect(screen.queryByRole("dialog", { name: "Video studio" })).toBeNull();
    });
    expect(trigger).toHaveFocus();
  });

  it("offers compact phone controls by default on phone viewports and can switch to workspace", async () => {
    vi.spyOn(globalThis, "fetch").mockImplementation(
      async () =>
        new Response(JSON.stringify({ visible: false, cameras: [] }), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        }),
    );
    const origMatchMedia = window.matchMedia;
    window.matchMedia = vi.fn().mockImplementation((query: string) => ({
      matches: query.includes("767px"),
      media: query,
      onchange: null,
      addListener: vi.fn(),
      removeListener: vi.fn(),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
      dispatchEvent: vi.fn(),
    })) as typeof window.matchMedia;

    try {
      setHostProject();
      renderHost(true);

      await userEvent.click(screen.getByRole("button", { name: "Video" }));
      await waitFor(() => {
        expect(
          screen.getByRole("radio", { name: "Controls" }),
        ).toBeInTheDocument();
      });
      expect(screen.getByRole("radio", { name: "Controls" })).toHaveAttribute(
        "aria-checked",
        "true",
      );

      await userEvent.click(screen.getByRole("radio", { name: "Workspace" }));
      expect(
        screen.getByRole("tablist", { name: "Video studio" }),
      ).toBeInTheDocument();
    } finally {
      window.matchMedia = origMatchMedia;
    }
  });
});
