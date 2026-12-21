import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  addVideoOverlay,
  fetchVideoOverlays,
  planVideoOverlayLayout,
  removeVideoOverlay,
  updateVideoOverlay,
} from "../api";
import { PHONE_MQ } from "../hooks/useViewportClass";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  overlayEntry,
  overlayLayoutPlanResponse,
  overlayListResponse,
  overlayMutationResponse,
} from "../test/videoOverlaysFixtures";
import { VideoOverlaysPanel } from "./VideoOverlaysPanel";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoOverlays: vi.fn(),
  addVideoOverlay: vi.fn(),
  removeVideoOverlay: vi.fn(),
  planVideoOverlayLayout: vi.fn(),
  updateVideoOverlay: vi.fn(),
}));

const PROJECT_PATH = "/episodes/ep-18/episode.sharecut";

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
      tracks: [
        sampleTrack({ id: "track-1", label: "Host", speaker: "ada" }),
        sampleTrack({ id: "track-2", label: "Guest", speaker: "grace" }),
        sampleTrack({ id: "track-music", label: "Theme", role: "music" }),
        sampleTrack({ id: "track-intro", label: "Intro", role: "intro" }),
      ],
    }),
  );
  useDawStore.setState({ guestMode: null });
}

function clearHostProject() {
  useDawStore.setState({ project: null, projectPath: "", guestMode: null });
}

describe("VideoOverlaysPanel", () => {
  beforeEach(() => {
    clearHostProject();
    vi.mocked(fetchVideoOverlays).mockResolvedValue(overlayListResponse());
  });

  afterEach(() => {
    clearHostProject();
    vi.resetAllMocks();
  });

  it("renders nothing and makes zero requests when video disabled, guest mode, or Home", () => {
    setHostProject();
    const { container: off } = render(
      <ModelsContext.Provider value={models(false)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    expect(off.firstChild).toBeNull();

    useDawStore.setState({ guestMode: "view" });
    const { container: guest } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    expect(guest.firstChild).toBeNull();

    clearHostProject();
    const { container: home } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    expect(home.firstChild).toBeNull();

    useDawStore.setState({
      project: minimalProject(),
      projectPath: "share:tok",
    });
    const { container: shared } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    expect(shared.firstChild).toBeNull();
    expect(fetchVideoOverlays).not.toHaveBeenCalled();
  });

  it("renders nothing when visible === false (audio-only sovereignty)", async () => {
    setHostProject();
    vi.mocked(fetchVideoOverlays).mockResolvedValue(
      overlayListResponse({ visible: false, overlays: [] }),
    );

    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );

    await waitFor(() => {
      expect(fetchVideoOverlays).toHaveBeenCalledTimes(1);
    });
    expect(container.firstChild).toBeNull();
  });

  it("adds, removes, and previews overlay layout cleanly with axe clean", async () => {
    setHostProject();
    vi.mocked(fetchVideoOverlays).mockResolvedValue(
      overlayListResponse({ overlays: [] }),
    );
    const added = overlayEntry({
      id: "ov-broll-1",
      kind: "broll",
      ref: "desk-broll",
      start_sec: 1,
      end_sec: 5,
      z: 1,
      media_path: "broll/desk.mp4",
    });
    vi.mocked(addVideoOverlay).mockResolvedValue(
      overlayMutationResponse({
        operation: "add",
        overlay_id: "ov-broll-1",
        overlay: added,
        overlays: [added],
      }),
    );
    vi.mocked(removeVideoOverlay).mockResolvedValue(
      overlayMutationResponse({
        operation: "remove",
        overlay_id: "ov-broll-1",
        overlay: null,
        overlays: [],
      }),
    );
    vi.mocked(planVideoOverlayLayout).mockResolvedValue(
      overlayLayoutPlanResponse({ aspect: "9:16", width: 1080, height: 1920 }),
    );

    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );

    await waitFor(() => {
      expect(
        screen.getByRole("region", { name: "Video overlays" }),
      ).toBeInTheDocument();
    });
    expect(
      screen.getByText("No video overlays on this timeline yet."),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Brand template: Studio Brand · Inter/),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("radio", { name: "B-Roll" }));
    const mediaInput = screen.getByLabelText("Media ID");
    await user.clear(mediaInput);
    await user.type(mediaInput, "desk-broll");
    await user.type(screen.getByLabelText("Media asset"), "broll/desk.mp4");

    const endInput = screen.getByLabelText("End (s)");
    await user.clear(endInput);
    await user.type(endInput, "0");
    expect(screen.getByRole("button", { name: "Add overlay" })).toBeDisabled();

    await user.clear(endInput);
    await user.type(endInput, "5");
    await user.click(screen.getByRole("button", { name: "Add overlay" }));

    await waitFor(() => {
      expect(addVideoOverlay).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          kind: "broll",
          ref: "desk-broll",
          mediaPath: "broll/desk.mp4",
        }),
      );
    });
    expect(
      screen.getByText(/desk-broll · 1\.0s–5\.0s · z:1 · broll\/desk\.mp4/),
    ).toBeInTheDocument();

    await user.selectOptions(screen.getByLabelText("Aspect"), "9:16");
    await user.click(screen.getByRole("button", { name: "Preview layout" }));
    await waitFor(() => {
      expect(planVideoOverlayLayout).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          aspect: "9:16",
        }),
      );
    });
    expect(
      screen.getByText(/Layout at 3\.0s \(9:16, 1080x1920\): 1 active layers/),
    ).toBeInTheDocument();

    await expectNoA11yViolations(container);

    await user.click(
      screen.getByRole("button", { name: "Remove overlay ov-broll-1" }),
    );
    await waitFor(() => {
      expect(removeVideoOverlay).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          overlayId: "ov-broll-1",
        }),
      );
    });
    expect(
      screen.getByText("No video overlays on this timeline yet."),
    ).toBeInTheDocument();
  });

  it("shows error with Retry action when initial load fails", async () => {
    setHostProject();
    vi.mocked(fetchVideoOverlays)
      .mockRejectedValueOnce(new Error("Overlays load failed"))
      .mockResolvedValueOnce(overlayListResponse());

    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );

    await waitFor(() => {
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Overlays load failed",
      );
    });
    await user.click(screen.getByRole("button", { name: "Retry" }));
    await waitFor(() => {
      expect(
        screen.getByText(/Brand template: Studio Brand/),
      ).toBeInTheDocument();
    });
  });

  it("fills start/end from playhead, quick-picks speakers only on lower third, edits inline via PATCH, and calls onPreviewInMonitor", async () => {
    setHostProject();
    useDawStore.getState().setPlayheadSec(12.34);

    const ov1 = overlayEntry({
      id: "ov-1",
      kind: "lower_third",
      ref: "ada",
      start_sec: 2.0,
      end_sec: 6.0,
      z: 0,
    });
    const ov2Short = overlayEntry({
      id: "ov-short",
      kind: "lower_third",
      ref: "grace",
      start_sec: 10.0,
      end_sec: 10.4,
      z: 1,
    });
    const ov1Updated = overlayEntry({
      id: "ov-1",
      kind: "lower_third",
      ref: "grace",
      start_sec: 4.5,
      end_sec: 9.5,
      z: 1,
    });

    vi.mocked(fetchVideoOverlays).mockResolvedValue(
      overlayListResponse({ overlays: [ov1, ov2Short] }),
    );
    vi.mocked(updateVideoOverlay).mockResolvedValue(
      overlayMutationResponse({
        operation: "update",
        overlay_id: "ov-1",
        overlay: ov1Updated,
        overlays: [ov1Updated, ov2Short],
      }),
    );

    const onPreviewInMonitor = vi.fn();
    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel onPreviewInMonitor={onPreviewInMonitor} />
      </ModelsContext.Provider>,
    );

    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: "Edit overlay ov-1" }),
      ).toBeInTheDocument();
    });

    // Speaker quick-pick populates Speaker ID + Display name and hides for broll/still
    const speakerGroup = screen.getByRole("group", {
      name: "Speaker quick-pick",
    });
    expect(
      within(speakerGroup).queryByRole("button", { name: "Theme" }),
    ).toBeNull();
    expect(
      within(speakerGroup).queryByRole("button", { name: "Intro" }),
    ).toBeNull();
    await user.click(
      within(speakerGroup).getByRole("button", { name: "Guest" }),
    );
    expect(screen.getByLabelText("Speaker ID")).toHaveValue("grace");
    expect(screen.getByLabelText("Display name")).toHaveValue("Guest");

    await user.click(screen.getByRole("radio", { name: "B-Roll" }));
    expect(
      screen.queryByRole("group", { name: "Speaker quick-pick" }),
    ).toBeNull();
    await user.click(screen.getByRole("radio", { name: "Still" }));
    expect(
      screen.queryByRole("group", { name: "Speaker quick-pick" }),
    ).toBeNull();
    await user.click(screen.getByRole("radio", { name: "Lower third" }));

    // Use playhead fills Start & End from store playhead + brandTemplate lower_third_duration_sec (4.0s)
    await user.click(screen.getByRole("button", { name: "Use playhead" }));
    expect(screen.getByLabelText("Start (s)")).toHaveValue(12.3);
    expect(screen.getByLabelText("End (s)")).toHaveValue(16.3);

    // Preview button calls onPreviewInMonitor past fade-in (or midpoint for short overlays)
    await user.click(
      screen.getByRole("button", { name: "Preview overlay ov-1 in Monitor" }),
    );
    expect(onPreviewInMonitor).toHaveBeenCalledWith(2.3);

    await user.click(
      screen.getByRole("button", {
        name: "Preview overlay ov-short in Monitor",
      }),
    );
    expect(onPreviewInMonitor).toHaveBeenCalledWith(10.2);

    // Open inline edit form, check axe with form open, validate bad bounds, then Save via PATCH
    await user.click(screen.getByRole("button", { name: "Edit overlay ov-1" }));
    const editForm = screen.getByRole("form", { name: "Edit overlay ov-1" });
    await expectNoA11yViolations(container);

    const editEnd = within(editForm).getByLabelText("End (s)");
    await user.clear(editEnd);
    await user.type(editEnd, "1");
    expect(
      within(editForm).getByRole("button", { name: "Save" }),
    ).toBeDisabled();

    await user.click(within(editForm).getByRole("button", { name: "Cancel" }));
    expect(
      screen.queryByRole("form", { name: "Edit overlay ov-1" }),
    ).toBeNull();

    await user.click(screen.getByRole("button", { name: "Edit overlay ov-1" }));
    const reopened = screen.getByRole("form", { name: "Edit overlay ov-1" });
    const editRef = within(reopened).getByLabelText("Speaker ID");
    const editStart = within(reopened).getByLabelText("Start (s)");
    const editEnd2 = within(reopened).getByLabelText("End (s)");
    const editZ = within(reopened).getByLabelText("Layer z");
    await user.clear(editRef);
    await user.type(editRef, "grace");
    await user.clear(editStart);
    await user.type(editStart, "4.5");
    await user.clear(editEnd2);
    await user.type(editEnd2, "9.5");
    await user.clear(editZ);
    await user.type(editZ, "1");
    await user.click(within(reopened).getByRole("button", { name: "Save" }));

    await waitFor(() => {
      expect(updateVideoOverlay).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          overlayId: "ov-1",
          ref: "grace",
          startSec: 4.5,
          endSec: 9.5,
          z: 1,
        }),
      );
    });
    expect(
      screen.queryByRole("form", { name: "Edit overlay ov-1" }),
    ).toBeNull();
    expect(screen.getByText(/Guest · 4\.5s–9\.5s · z:1/)).toBeInTheDocument();
  });

  it("resolves lower-third speaker names, provides inline edit speaker quick-pick, and supports emptyFallback", async () => {
    setHostProject();
    const ltKnown = overlayEntry({
      id: "ov-known",
      kind: "lower_third",
      ref: "ada",
      start_sec: 1.0,
      end_sec: 5.0,
      z: 0,
    });
    const ltUnknown = overlayEntry({
      id: "ov-unknown",
      kind: "lower_third",
      ref: "mystery-spk",
      start_sec: 6.0,
      end_sec: 9.0,
      z: 0,
    });
    const brollSameRef = overlayEntry({
      id: "ov-broll",
      kind: "broll",
      ref: "ada",
      start_sec: 10.0,
      end_sec: 14.0,
      z: 1,
    });
    const updated = overlayEntry({
      ...ltKnown,
      ref: "grace",
    });

    vi.mocked(fetchVideoOverlays).mockResolvedValue(
      overlayListResponse({ overlays: [ltKnown, ltUnknown, brollSameRef] }),
    );
    vi.mocked(updateVideoOverlay).mockResolvedValue(
      overlayMutationResponse({
        operation: "update",
        overlay_id: "ov-known",
        overlay: updated,
        overlays: [updated, ltUnknown, brollSameRef],
      }),
    );

    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );

    await waitFor(() => {
      expect(screen.getByText(/Host · 1\.0s–5\.0s · z:0/)).toBeInTheDocument();
    });
    expect(
      screen.getByText(/mystery-spk · 6\.0s–9\.0s · z:0/),
    ).toBeInTheDocument();
    expect(screen.getByText(/ada · 10\.0s–14\.0s · z:1/)).toBeInTheDocument();

    // B-roll inline edit omits Speaker quick-pick
    await user.click(
      screen.getByRole("button", { name: "Edit overlay ov-broll" }),
    );
    const brollForm = screen.getByRole("form", {
      name: "Edit overlay ov-broll",
    });
    expect(
      within(brollForm).queryByRole("group", { name: "Speaker quick-pick" }),
    ).toBeNull();

    // Lower-third inline edit renders Speaker quick-pick ToggleButtons and updates ref cleanly
    await user.click(
      screen.getByRole("button", { name: "Edit overlay ov-known" }),
    );
    const editForm = screen.getByRole("form", {
      name: "Edit overlay ov-known",
    });
    const inlinePicker = within(editForm).getByRole("group", {
      name: "Speaker quick-pick",
    });
    const hostBtn = within(inlinePicker).getByRole("button", { name: "Host" });
    const guestBtn = within(inlinePicker).getByRole("button", {
      name: "Guest",
    });
    expect(hostBtn).toHaveAttribute("aria-pressed", "true");
    expect(guestBtn).toHaveAttribute("aria-pressed", "false");

    await expectNoA11yViolations(container);

    await user.click(guestBtn);
    expect(within(editForm).getByLabelText("Speaker ID")).toHaveValue("grace");
    expect(guestBtn).toHaveAttribute("aria-pressed", "true");
    expect(hostBtn).toHaveAttribute("aria-pressed", "false");

    await user.click(within(editForm).getByRole("button", { name: "Save" }));
    await waitFor(() => {
      expect(updateVideoOverlay).toHaveBeenCalledWith(
        expect.objectContaining({
          projectPath: PROJECT_PATH,
          overlayId: "ov-known",
          ref: "grace",
        }),
      );
    });
    expect(screen.getByText(/Guest · 1\.0s–5\.0s · z:0/)).toBeInTheDocument();
  });

  it("shows Checking overlays while loading emptyFallback and renders emptyFallback after hidden load settles", async () => {
    setHostProject();
    let resolveLoad!: (value: ReturnType<typeof overlayListResponse>) => void;
    vi.mocked(fetchVideoOverlays).mockReturnValue(
      new Promise((resolve) => {
        resolveLoad = resolve;
      }),
    );

    const { container } = render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel
          emptyFallback={<p role="note">No video overlays available.</p>}
        />
      </ModelsContext.Provider>,
    );

    expect(screen.getByRole("status")).toHaveTextContent("Checking overlays…");
    expect(screen.queryByText("No video overlays available.")).toBeNull();

    resolveLoad(overlayListResponse({ visible: false, overlays: [] }));
    await waitFor(() => {
      expect(
        screen.getByText("No video overlays available."),
      ).toBeInTheDocument();
    });
    expect(screen.queryByText("Checking overlays…")).toBeNull();
    await expectNoA11yViolations(container);
  });

  it("enforces single overlay row on phone viewports with Single row pill, hidden z inputs, z>0 move hint, and axe clean", async () => {
    setHostProject();
    const rowZero = overlayEntry({
      id: "ov-z0",
      kind: "lower_third",
      ref: "ada",
      start_sec: 1,
      end_sec: 5,
      z: 0,
    });
    const rowTwo = overlayEntry({
      id: "ov-z2",
      kind: "broll",
      ref: "desk-broll",
      start_sec: 6,
      end_sec: 10,
      z: 2,
    });
    const flattened = overlayEntry({ ...rowTwo, z: 0 });
    vi.mocked(fetchVideoOverlays).mockResolvedValue(
      overlayListResponse({ overlays: [rowZero, rowTwo] }),
    );
    vi.mocked(addVideoOverlay).mockResolvedValue(
      overlayMutationResponse({
        operation: "add",
        overlay_id: "ov-new",
        overlay: rowZero,
        overlays: [rowZero, rowTwo],
      }),
    );
    vi.mocked(updateVideoOverlay).mockResolvedValue(
      overlayMutationResponse({
        operation: "update",
        overlay_id: "ov-z2",
        overlay: flattened,
        overlays: [rowZero, flattened],
      }),
    );
    vi.mocked(planVideoOverlayLayout).mockResolvedValue(
      overlayLayoutPlanResponse({ aspect: "9:16", width: 1080, height: 1920 }),
    );

    vi.stubGlobal(
      "matchMedia",
      vi.fn((query: string) => ({
        matches: query === PHONE_MQ,
        media: query,
        onchange: null,
        addEventListener: vi.fn(),
        removeEventListener: vi.fn(),
        addListener: vi.fn(),
        removeListener: vi.fn(),
        dispatchEvent: vi.fn(),
      })),
    );
    try {
      const user = userEvent.setup();
      const { container } = render(
        <ModelsContext.Provider value={models(true)}>
          <VideoOverlaysPanel />
        </ModelsContext.Provider>,
      );

      await waitFor(() => {
        expect(screen.getByText("Single row")).toBeInTheDocument();
      });
      expect(screen.queryByLabelText("Row (z)")).toBeNull();

      await user.click(screen.getByRole("button", { name: "Add overlay" }));
      await waitFor(() => {
        expect(addVideoOverlay).toHaveBeenCalledWith(
          expect.objectContaining({
            projectPath: PROJECT_PATH,
            z: 0,
            phoneSingleRow: true,
          }),
        );
      });

      // Editing z === 0 overlay hides Layer z and does not show the z>0 move hint.
      await user.click(
        screen.getByRole("button", { name: "Edit overlay ov-z0" }),
      );
      const editZeroForm = screen.getByRole("form", {
        name: "Edit overlay ov-z0",
      });
      expect(within(editZeroForm).queryByLabelText("Layer z")).toBeNull();
      expect(
        within(editZeroForm).queryByText(/saving moves this overlay to row 0/i),
      ).toBeNull();

      // Editing z > 0 overlay shows move-to-row-0 hint and saves z=0 with phoneSingleRow: true.
      await user.click(
        screen.getByRole("button", { name: "Edit overlay ov-z2" }),
      );
      const editTwoForm = screen.getByRole("form", {
        name: "Edit overlay ov-z2",
      });
      expect(within(editTwoForm).queryByLabelText("Layer z")).toBeNull();
      expect(
        within(editTwoForm).getByText(
          "Phone uses a single overlay row; saving moves this overlay to row 0.",
        ),
      ).toBeInTheDocument();
      await expectNoA11yViolations(container);

      await user.click(
        within(editTwoForm).getByRole("button", { name: "Save" }),
      );
      await waitFor(() => {
        expect(updateVideoOverlay).toHaveBeenCalledWith(
          expect.objectContaining({
            projectPath: PROJECT_PATH,
            overlayId: "ov-z2",
            z: 0,
            phoneSingleRow: true,
          }),
        );
      });

      await user.click(screen.getByRole("button", { name: "Preview layout" }));
      await waitFor(() => {
        expect(planVideoOverlayLayout).toHaveBeenCalledWith(
          expect.objectContaining({
            projectPath: PROJECT_PATH,
            phoneSingleRow: true,
            dropPhoneConflicts: true,
          }),
        );
      });

      // Explicit isPhone={false} prop overrides phone viewport detection.
      const { container: overrideContainer } = render(
        <ModelsContext.Provider value={models(true)}>
          <VideoOverlaysPanel isPhone={false} />
        </ModelsContext.Provider>,
      );
      await waitFor(() => {
        expect(
          within(overrideContainer).getByLabelText("Row (z)"),
        ).toBeInTheDocument();
      });
      expect(within(overrideContainer).queryByText("Single row")).toBeNull();
    } finally {
      vi.unstubAllGlobals();
    }
  });
});
