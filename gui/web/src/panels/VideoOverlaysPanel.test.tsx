import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  endOverlayCopy,
  fetchOverlayCopy,
  fetchVideoOverlays,
  keepOverlayFile,
  pickOverlayFile,
  planVideoOverlayLayout,
  submitDocumentCommand,
} from "../api";
import { PHONE_MQ } from "../hooks/useViewportClass";
import { type ModelsApi, ModelsContext } from "../models/useModels";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { expectTip } from "../test/expectTip";
import { minimalProject, sampleTrack } from "../test/fixtures";
import { modelStatus, modelsApi, registryRows } from "../test/renderWithModels";
import {
  overlayCommandReply,
  overlayEntry,
  overlayLayoutPlanResponse,
  overlayListResponse,
} from "../test/videoOverlaysFixtures";
import { VideoOverlaysPanel } from "./VideoOverlaysPanel";

vi.mock("../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../api")>()),
  fetchVideoOverlays: vi.fn(),
  endOverlayCopy: vi.fn(async () => undefined),
  fetchOverlayCopy: vi.fn(async () => ({
    read_bytes: 1_000_000_000,
    total_bytes: 4_000_000_000,
  })),
  keepOverlayFile: vi.fn(),
  pickOverlayFile: vi.fn(),
  planVideoOverlayLayout: vi.fn(),
  submitDocumentCommand: vi.fn(),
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

/** The next reads list these overlays, as after a saved command. */
function serve(overlays: ReturnType<typeof overlayEntry>[]) {
  vi.mocked(fetchVideoOverlays).mockResolvedValue(
    overlayListResponse({ overlays }),
  );
}

describe("VideoOverlaysPanel", () => {
  beforeEach(() => {
    clearHostProject();
    vi.mocked(fetchVideoOverlays).mockResolvedValue(overlayListResponse());
    vi.mocked(submitDocumentCommand).mockResolvedValue(overlayCommandReply());
  });

  afterEach(() => {
    clearHostProject();
    vi.resetAllMocks();
  });

  it("gives a lower third its own name, a line under it and a side", async () => {
    setHostProject();
    serve([]);
    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    const add = within(
      await screen.findByRole("form", { name: "Add video overlay" }),
    );
    await user.click(add.getByRole("button", { name: "Host" }));
    // The video shows the speaker's name, not the track's label.
    expect(add.getByLabelText("Name")).toHaveAttribute("placeholder", "ada");
    await user.type(add.getByLabelText("Name"), "Ada Lovelace");
    await user.type(add.getByLabelText("Line under the name"), "Mathematician");
    await user.selectOptions(add.getByLabelText("Alignment"), "right");
    const text = {
      name: "Ada Lovelace",
      subtitle: "Mathematician",
      align: "right",
    } as const;
    serve([overlayEntry({ id: "ov-ada", ref: "ada", ...text })]);
    await user.click(add.getByRole("button", { name: "Add overlay" }));
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      "AddOverlay",
      expect.objectContaining({ kind: "lower_third", ref: "ada", ...text }),
    );
    expect(
      await screen.findByText(/^Ada Lovelace · Mathematician · /),
    ).toBeInTheDocument();
    // The next one is for someone else.
    expect(add.getByLabelText("Name")).toHaveValue("");

    await user.click(
      screen.getByRole("button", { name: "Edit overlay ov-ada" }),
    );
    const edit = within(
      screen.getByRole("form", { name: "Edit overlay ov-ada" }),
    );
    await user.clear(edit.getByLabelText("Line under the name"));
    await user.click(edit.getByRole("button", { name: "Save" }));
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      "UpdateOverlay",
      { overlay_id: "ov-ada", subtitle: "" },
    );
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
    vi.mocked(planVideoOverlayLayout).mockResolvedValue(
      overlayLayoutPlanResponse({ aspect: "9:16", width: 1080, height: 1920 }),
    );

    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={{ ...models(true), canPickFolder: false }}>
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

    await user.click(screen.getByRole("radio", { name: "B-Roll" }));
    expectTip(
      screen.getByRole("button", { name: "Add overlay" }),
      "Choose a video.",
    );
    // Without the computer's file window, as here, the path is typed.
    expect(screen.queryByRole("button", { name: "Choose file" })).toBeNull();
    await user.type(screen.getByLabelText("File"), "broll/desk.mp4");
    const clipStart = screen.getByLabelText("Start in clip (s)");
    await user.clear(clipStart);
    await user.type(clipStart, "2.5");

    const endInput = screen.getByLabelText("End (s)");
    await user.clear(endInput);
    await user.type(endInput, "0");
    expect(screen.getByRole("button", { name: "Add overlay" })).toBeDisabled();

    await user.clear(endInput);
    await user.type(endInput, "5");
    vi.mocked(keepOverlayFile).mockResolvedValue({
      ref: "desk-broll",
      media_path: "broll/desk.mp4",
      kind: "broll",
    });
    serve([added]);
    await user.click(screen.getByRole("button", { name: "Add overlay" }));

    expect(
      await screen.findByText("desk.mp4 · 1.0s–5.0s · z:1"),
    ).toBeInTheDocument();
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      "AddOverlay",
      {
        kind: "broll",
        ref: "desk-broll",
        start: 0,
        end: 5,
        z: 0,
        media_path: "broll/desk.mp4",
        source_start: 2.5,
      },
    );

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

    serve([]);
    await user.click(
      screen.getByRole("button", { name: "Remove overlay ov-broll-1" }),
    );
    expect(
      await screen.findByText("No video overlays on this timeline yet."),
    ).toBeInTheDocument();
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      "RemoveOverlay",
      { overlay_id: "ov-broll-1" },
    );
  });

  it("chooses a file in the computer's window, for a new overlay and for one there is", async () => {
    setHostProject();
    serve([
      overlayEntry({
        id: "ov-1",
        kind: "still",
        ref: "card",
        media_path: "raw/card.png",
      }),
    ]);
    vi.mocked(pickOverlayFile).mockResolvedValue({
      chosen: { path: "/Users/ada/Beach.mov", kind: "broll", durationSec: 6 },
    });
    let kept!: (file: Awaited<ReturnType<typeof keepOverlayFile>>) => void;
    vi.mocked(keepOverlayFile).mockReturnValue(
      new Promise((resolve) => {
        kept = resolve;
      }),
    );
    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={{ ...models(true), canPickFolder: true }}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    await user.click(await screen.findByRole("radio", { name: "Still" }));
    const add = screen.getByRole("form", { name: "Add video overlay" });
    await user.click(within(add).getByRole("button", { name: "Choose file" }));
    // The file says what kind it is and where it ends.
    expect(pickOverlayFile).toHaveBeenLastCalledWith(undefined);
    expect(screen.getByRole("radio", { name: "B-Roll" })).toBeChecked();
    expect(within(add).getByLabelText("File")).toHaveValue(
      "/Users/ada/Beach.mov",
    );
    expect(within(add).getByLabelText("End (s)")).toHaveValue(6);
    await user.click(within(add).getByRole("button", { name: "Add overlay" }));
    expect(
      await screen.findByText(/^Copying the file into the project/),
    ).toHaveAttribute("role", "status");
    expect(within(add).getByLabelText("File")).toHaveAttribute("readonly");
    kept({
      ref: "beach",
      media_path: "raw/overlays/Beach.mov",
      kind: "broll",
    });
    await waitFor(() =>
      expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
        PROJECT_PATH,
        "AddOverlay",
        expect.objectContaining({ ref: "beach", kind: "broll", end: 6 }),
      ),
    );

    await user.click(
      await screen.findByRole("button", { name: "Edit overlay ov-1" }),
    );
    const edit = screen.getByRole("form", { name: "Edit overlay ov-1" });
    expect(within(edit).getByLabelText("File")).toHaveValue("raw/card.png");
    vi.mocked(pickOverlayFile).mockResolvedValue({
      chosen: { path: "/Users/ada/logo.png", kind: "still", durationSec: null },
    });
    await user.click(within(edit).getByRole("button", { name: "Choose file" }));
    expect(pickOverlayFile).toHaveBeenLastCalledWith("still");
    expect(within(edit).getByLabelText("File")).toHaveValue(
      "/Users/ada/logo.png",
    );
    await expectNoA11yViolations(container);
  });

  it("cancels a copy, also after coming back to the panel", async () => {
    setHostProject();
    const announceStatus = vi.fn();
    useDawStore.setState({ announceStatus });
    let ended: AbortSignal | undefined;
    let sent: string | undefined;
    vi.mocked(keepOverlayFile).mockImplementation(
      (_path, _file, _kind, copyId, signal) =>
        new Promise((_, reject) => {
          sent = copyId;
          ended = signal;
          signal?.addEventListener("abort", () => reject(signal.reason));
        }),
    );
    const user = userEvent.setup();
    const panel = (
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>
    );
    const first = render(panel);
    await user.click(await screen.findByRole("radio", { name: "Still" }));
    await user.type(screen.getByLabelText("File"), "a.png");
    await user.click(screen.getByRole("button", { name: "Add overlay" }));
    await screen.findByRole("button", { name: "Cancel copy" });
    expect(await screen.findByText("1.0 GB of 4.0 GB")).toBeInTheDocument();
    expect(fetchOverlayCopy).toHaveBeenCalledWith(sent, expect.anything());
    first.unmount();
    expect(ended?.aborted).toBe(false);
    expect(endOverlayCopy).not.toHaveBeenCalled();

    render(panel);
    const cancel = await screen.findByRole("button", { name: "Cancel copy" });
    // One file at a time, so nobody adds it twice.
    expect(screen.getByRole("button", { name: "Add overlay" })).toBeDisabled();
    await user.click(cancel);
    expect(ended?.aborted).toBe(true);
    expect(endOverlayCopy).toHaveBeenCalledExactlyOnceWith(sent);
    await waitFor(() =>
      expect(screen.queryByRole("button", { name: "Cancel copy" })).toBeNull(),
    );
    expect(
      screen.getByRole("region", { name: "Video overlays" }),
    ).toHaveFocus();
    expect(announceStatus).toHaveBeenCalledExactlyOnceWith(
      "Copying the file was cancelled",
    );
    expect(submitDocumentCommand).not.toHaveBeenCalled();
    expect(screen.queryByRole("alert")).toBeNull();
  });

  it("opens the overlay selected on the timeline in its form, once", async () => {
    setHostProject();
    serve([overlayEntry({ id: "ov-ada" })]);
    act(() =>
      useDawStore.setState({ selection: { kind: "overlay", id: "ov-ada" } }),
    );
    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    const form = await screen.findByRole("form", { name: /^Edit / });
    await user.click(within(form).getByRole("button", { name: "Cancel" }));
    await user.click(screen.getByRole("button", { name: "Refresh overlays" }));
    await waitFor(() => expect(fetchVideoOverlays).toHaveBeenCalledTimes(2));
    expect(screen.queryByRole("form", { name: /^Edit / })).toBeNull();
    act(() => useDawStore.setState({ selection: null }));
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
        screen.getByRole("list", { name: "Overlay timeline items" }),
      ).toBeInTheDocument();
    });
  });

  it("fills start/end from playhead, quick-picks speakers only on lower third, edits inline in one command, and calls onPreviewInMonitor", async () => {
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

    // Speaker quick-pick populates Speaker ID and hides for broll/still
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

    await user.click(screen.getByRole("radio", { name: "B-Roll" }));
    expect(
      screen.queryByRole("group", { name: "Speaker quick-pick" }),
    ).toBeNull();
    await user.click(screen.getByRole("radio", { name: "Still" }));
    expect(
      screen.queryByRole("group", { name: "Speaker quick-pick" }),
    ).toBeNull();
    await user.click(screen.getByRole("radio", { name: "Lower third" }));

    // Use playhead fills Start & End from the playhead, 4 seconds long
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

    // Open inline edit form, check axe with form open, validate bad bounds, then Save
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
    serve([ov1Updated, ov2Short]);
    await user.click(within(reopened).getByRole("button", { name: "Save" }));

    expect(
      await screen.findByText(/Guest · 4\.5s–9\.5s · z:1/),
    ).toBeInTheDocument();
    expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
      PROJECT_PATH,
      "UpdateOverlay",
      { overlay_id: "ov-1", ref: "grace", start: 4.5, end: 9.5, z: 1 },
    );
    expect(
      screen.queryByRole("form", { name: "Edit overlay ov-1" }),
    ).toBeNull();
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

    serve([updated, ltUnknown, brollSameRef]);
    await user.click(within(editForm).getByRole("button", { name: "Save" }));
    expect(
      await screen.findByText(/Guest · 1\.0s–5\.0s · z:0/),
    ).toBeInTheDocument();
    expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
      PROJECT_PATH,
      "UpdateOverlay",
      expect.objectContaining({ overlay_id: "ov-known", ref: "grace" }),
    );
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
    vi.mocked(fetchVideoOverlays).mockResolvedValue(
      overlayListResponse({ overlays: [rowZero, rowTwo] }),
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
        expect(submitDocumentCommand).toHaveBeenLastCalledWith(
          PROJECT_PATH,
          "AddOverlay",
          expect.objectContaining({ z: 0 }),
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

      // Editing z > 0 overlay shows move-to-row-0 hint and saves it on row 0.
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
        expect(submitDocumentCommand).toHaveBeenLastCalledWith(
          PROJECT_PATH,
          "UpdateOverlay",
          { overlay_id: "ov-z2", z: 0 },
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
