import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  endOverlayCopy,
  fetchOverlayCopy,
  fetchVideoOverlays,
  keepOverlayFile,
  pickOverlayFile,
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

const HOST = "lower third Host, 0:02 to 0:06";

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
    await user.selectOptions(add.getByLabelText("Person"), "Host");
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
      await screen.findByText("Ada Lovelace · Mathematician · 0:02 to 0:06"),
    ).toBeInTheDocument();
    // The next one is for someone else.
    expect(add.getByLabelText("Name")).toHaveValue("");

    await user.click(
      screen.getByRole("button", {
        name: "Edit lower third Ada Lovelace, 0:02 to 0:06",
      }),
    );
    const edit = within(
      screen.getByRole("form", {
        name: "Edit lower third Ada Lovelace, 0:02 to 0:06",
      }),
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

  it("adds and removes an overlay, with no axe violation", async () => {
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
    const clipStart = screen.getByLabelText("Start in clip");
    await user.clear(clipStart);
    await user.type(clipStart, "0:02.5");

    const endInput = screen.getByLabelText("End");
    await user.clear(endInput);
    await user.type(endInput, "0");
    expect(screen.getByRole("button", { name: "Add overlay" })).toBeGated();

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
      await screen.findByText("desk.mp4 · 0:01 to 0:05 · Row 2"),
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
        times_head_id: "root",
      },
    );

    await expectNoA11yViolations(container);

    serve([]);
    await user.click(
      screen.getByRole("button", {
        name: "Remove b-roll desk.mp4, 0:01 to 0:05",
      }),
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

  it("plays the sound of b-roll where someone asks for it", async () => {
    setHostProject();
    const announceStatus = vi.fn();
    useDawStore.setState({ announceStatus });
    serve([]);
    const chosen = {
      path: "/Users/ada/Trailer.mov",
      kind: "broll",
      durationSec: 6,
      hasSound: false,
    } as const;
    vi.mocked(pickOverlayFile).mockResolvedValue({ chosen });
    vi.mocked(keepOverlayFile).mockResolvedValue({
      ref: "trailer",
      media_path: "raw/overlays/Trailer.mov",
      kind: "broll",
      note: "Trailer.mov has 2 sound tracks, and ShareCut uses number 1.",
    });
    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={{ ...models(true), canPickFolder: true }}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    const add = await screen.findByRole("form", { name: "Add video overlay" });
    const check = { name: "Play its sound" };
    await user.click(within(add).getByRole("radio", { name: "Still" }));
    expect(within(add).queryByRole("checkbox", check)).toBeNull();
    const choose = within(add).getByRole("button", { name: "Choose file" });
    await user.click(choose);
    expect(
      await within(add).findByText("This video has no sound."),
    ).toBeInTheDocument();
    expect(within(add).queryByRole("checkbox", check)).toBeNull();

    vi.mocked(pickOverlayFile).mockResolvedValue({
      chosen: { ...chosen, hasSound: true },
    });
    await user.click(choose);
    const sound = await within(add).findByRole("checkbox", check);
    expect(sound).not.toBeChecked();
    expect(sound).toHaveAccessibleDescription(
      "Without it, the video is silent.",
    );
    await user.click(sound);
    expect(sound).toHaveAccessibleDescription(
      "It follows the video on a track of its own, B-roll sound. Set its volume there.",
    );
    await expectNoA11yViolations(container);
    const added = overlayEntry({
      id: "ov-1",
      kind: "broll",
      ref: "trailer",
      media_path: "raw/overlays/Trailer.mov",
      start_sec: 0,
      end_sec: 6,
      sound: true,
    });
    serve([added]);
    await user.click(within(add).getByRole("button", { name: "Add overlay" }));
    expect(
      await screen.findByText("Trailer.mov · 0:00 to 0:06 · With sound"),
    ).toBeInTheDocument();
    expect(keepOverlayFile).toHaveBeenCalledWith(
      PROJECT_PATH,
      { file: chosen.path, kind: "broll", sound: true },
      expect.any(String),
      expect.any(AbortSignal),
    );
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      "AddOverlay",
      expect.objectContaining({ ref: "trailer", sound: true }),
    );
    expect(announceStatus).toHaveBeenLastCalledWith(
      "Added overlay. Trailer.mov has 2 sound tracks, and ShareCut uses number 1.",
      expect.anything(),
    );
    // The next clip is silent again until someone asks.
    expect(within(add).getByRole("checkbox", check)).not.toBeChecked();

    const name = "Edit b-roll Trailer.mov, 0:00 to 0:06";
    await user.click(screen.getByRole("button", { name }));
    const edit = screen.getByRole("form", { name });
    vi.mocked(keepOverlayFile).mockClear();
    const heard = within(edit).getByRole("checkbox", check);
    expect(heard).toBeChecked();
    await user.click(heard);
    serve([{ ...added, sound: false }]);
    await user.click(within(edit).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(submitDocumentCommand).toHaveBeenLastCalledWith(
        PROJECT_PATH,
        "UpdateOverlay",
        { overlay_id: "ov-1", sound: false },
      ),
    );
    expect(keepOverlayFile).not.toHaveBeenCalled();

    // On again: the sound is made ready first, as that can take a while.
    await screen.findByText("Trailer.mov · 0:00 to 0:06");
    await user.click(screen.getByRole("button", { name }));
    const again = screen.getByRole("form", { name });
    await user.click(within(again).getByRole("checkbox", check));
    await user.click(within(again).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(submitDocumentCommand).toHaveBeenLastCalledWith(
        PROJECT_PATH,
        "UpdateOverlay",
        { overlay_id: "ov-1", sound: true },
      ),
    );
    expect(keepOverlayFile).toHaveBeenCalledWith(
      PROJECT_PATH,
      { file: "raw/overlays/Trailer.mov", kind: "broll", sound: true },
      expect.any(String),
      expect.any(AbortSignal),
    );
  });

  it("says where a sound that was moved by hand plays, and lines it up again", async () => {
    setHostProject();
    vi.mocked(keepOverlayFile).mockResolvedValue({
      ref: "trailer",
      media_path: "raw/overlays/Trailer.mov",
      kind: "broll",
      note: null,
    });
    serve([
      overlayEntry({
        id: "ov-1",
        kind: "broll",
        ref: "trailer",
        media_path: "raw/overlays/Trailer.mov",
        start_sec: 0,
        end_sec: 6,
        sound_moved: true,
      }),
    ]);
    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    expect(
      await screen.findByText(
        "Trailer.mov · 0:00 to 0:06 · Sound moved by hand",
      ),
    ).toBeInTheDocument();
    const name = "Edit b-roll Trailer.mov, 0:00 to 0:06";
    await user.click(screen.getByRole("button", { name }));
    const edit = screen.getByRole("form", { name });
    const sound = within(edit).getByRole("checkbox", {
      name: "Play its sound",
    });
    expect(sound).not.toBeChecked();
    expect(sound).toHaveAccessibleDescription(
      "Its sound plays where it was moved by hand and no longer follows the video. Tick this to line it up with the video again.",
    );
    await user.click(sound);
    await user.click(within(edit).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(submitDocumentCommand).toHaveBeenLastCalledWith(
        PROJECT_PATH,
        "UpdateOverlay",
        { overlay_id: "ov-1", sound: true },
      ),
    );
  });

  it("tells where the sound of another file plays after the old one was moved", async () => {
    setHostProject();
    const announceStatus = vi.fn();
    useDawStore.setState({ announceStatus });
    vi.mocked(pickOverlayFile).mockResolvedValue({
      chosen: {
        path: "/Users/ada/City.mov",
        kind: "broll",
        durationSec: 6,
        hasSound: true,
      },
    });
    vi.mocked(keepOverlayFile).mockResolvedValue({
      ref: "city",
      media_path: "raw/overlays/City.mov",
      kind: "broll",
      note: "City.mov has 2 sound tracks, and ShareCut uses number 1.",
    });
    const told =
      "The sound of City.mov plays where the old one was moved by hand.";
    vi.mocked(submitDocumentCommand).mockResolvedValue({
      command: { payload: { result: { changed: true, note: told } } },
    });
    serve([
      overlayEntry({
        id: "ov-1",
        kind: "broll",
        ref: "trailer",
        media_path: "raw/overlays/Trailer.mov",
        start_sec: 0,
        end_sec: 6,
        sound_moved: true,
      }),
    ]);
    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={{ ...models(true), canPickFolder: true }}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    const name = "Edit b-roll Trailer.mov, 0:00 to 0:06";
    await user.click(await screen.findByRole("button", { name }));
    const edit = screen.getByRole("form", { name });
    await user.click(within(edit).getByRole("button", { name: "Choose file" }));
    await within(edit).findByDisplayValue("/Users/ada/City.mov");
    expect(
      within(edit).getByRole("checkbox", { name: "Play its sound" }),
    ).toHaveAccessibleDescription(/^Its sound plays where it was moved/);
    await user.click(within(edit).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(announceStatus).toHaveBeenCalledWith(
        `Changed overlay. City.mov has 2 sound tracks, and ShareCut uses number 1. ${told}`,
        { undo: null },
      ),
    );
    expect(keepOverlayFile).toHaveBeenCalledWith(
      PROJECT_PATH,
      { file: "/Users/ada/City.mov", kind: "broll", sound: true },
      expect.any(String),
      expect.any(AbortSignal),
    );
    expect(submitDocumentCommand).toHaveBeenLastCalledWith(
      PROJECT_PATH,
      "UpdateOverlay",
      { overlay_id: "ov-1", ref: "city", media_path: "raw/overlays/City.mov" },
    );
  });

  it("asks for no sound of another file that has none", async () => {
    setHostProject();
    vi.mocked(pickOverlayFile).mockResolvedValue({
      chosen: {
        path: "/Users/ada/Mute.mov",
        kind: "broll",
        durationSec: 6,
        hasSound: false,
      },
    });
    vi.mocked(keepOverlayFile).mockResolvedValue({
      ref: "mute",
      media_path: "raw/overlays/Mute.mov",
      kind: "broll",
      note: null,
    });
    serve([
      overlayEntry({
        id: "ov-1",
        kind: "broll",
        ref: "trailer",
        media_path: "raw/overlays/Trailer.mov",
        start_sec: 0,
        end_sec: 6,
      }),
    ]);
    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={{ ...models(true), canPickFolder: true }}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    const name = "Edit b-roll Trailer.mov, 0:00 to 0:06";
    await user.click(await screen.findByRole("button", { name }));
    const edit = screen.getByRole("form", { name });
    await user.click(
      within(edit).getByRole("checkbox", { name: "Play its sound" }),
    );
    await user.click(within(edit).getByRole("button", { name: "Choose file" }));
    expect(
      await within(edit).findByText("This video has no sound."),
    ).toBeInTheDocument();
    await user.click(within(edit).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(submitDocumentCommand).toHaveBeenLastCalledWith(
        PROJECT_PATH,
        "UpdateOverlay",
        {
          overlay_id: "ov-1",
          ref: "mute",
          media_path: "raw/overlays/Mute.mov",
        },
      ),
    );
    expect(keepOverlayFile).toHaveBeenCalledWith(
      PROJECT_PATH,
      { file: "/Users/ada/Mute.mov", kind: "broll", sound: false },
      expect.any(String),
      expect.any(AbortSignal),
    );
  });

  it("shows a new still whole and fills the frame with b-roll, until someone chooses", async () => {
    setHostProject();
    const box = (aspect: "16:9" | "9:16" | "1:1") =>
      ({ aspect, cx: 0.5, cy: 0.5, zoom: 1, whole: true }) as const;
    const cover = overlayEntry({
      id: "ov-1",
      kind: "still",
      ref: "cover",
      media_path: "raw/cover.png",
      start_sec: 20,
      end_sec: 24,
      framing: {
        "16:9": box("16:9"),
        "9:16": box("9:16"),
        "1:1": box("1:1"),
      },
    });
    serve([cover]);
    vi.mocked(keepOverlayFile).mockResolvedValue({
      ref: "desk",
      media_path: "broll/desk.mp4",
      kind: "broll",
    });
    const user = userEvent.setup();
    const { container } = render(
      <ModelsContext.Provider value={{ ...models(true), canPickFolder: false }}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    const add = await screen.findByRole("form", { name: "Add video overlay" });
    const fits = () =>
      within(
        within(add).getByRole("radiogroup", { name: "Picture in the frame" }),
      );
    expect(within(add).queryByText("Picture in the frame")).toBeNull();
    await user.click(within(add).getByRole("radio", { name: "Still" }));
    expect(fits().getByRole("radio", { name: "Show all of it" })).toBeChecked();
    expect(
      within(add).getByText(
        "Where its shape differs from the frame, the room beside it is black. A see-through logo keeps the show in sight around it.",
      ),
    ).toBeInTheDocument();
    await user.click(within(add).getByRole("radio", { name: "B-Roll" }));
    expect(fits().getByRole("radio", { name: "Fill the frame" })).toBeChecked();
    await user.click(fits().getByRole("radio", { name: "Show all of it" }));
    // No part of a clip is see-through.
    expect(
      within(add).getByText(
        "Where its shape differs from the frame, the room beside it is black.",
      ),
    ).toBeInTheDocument();
    await user.type(within(add).getByLabelText("File"), "broll/desk.mp4");
    await user.click(within(add).getByRole("button", { name: "Add overlay" }));
    await waitFor(() =>
      expect(submitDocumentCommand).toHaveBeenLastCalledWith(
        PROJECT_PATH,
        "AddOverlay",
        expect.objectContaining({ kind: "broll", whole: true }),
      ),
    );
    // The next clip starts from what b-roll usually does.
    await waitFor(() =>
      expect(
        fits().getByRole("radio", { name: "Fill the frame" }),
      ).toBeChecked(),
    );

    const name = "Edit still cover.png, 0:20 to 0:24";
    await user.click(await screen.findByRole("button", { name }));
    const edit = screen.getByRole("form", { name });
    const whole = within(edit).getByRole("radio", { name: "Show all of it" });
    expect(whole).toBeChecked();
    await expectNoA11yViolations(container);
    await user.click(
      within(edit).getByRole("radio", { name: "Fill the frame" }),
    );
    await user.click(within(edit).getByRole("button", { name: "Save" }));
    await waitFor(() =>
      expect(submitDocumentCommand).toHaveBeenLastCalledWith(
        PROJECT_PATH,
        "UpdateOverlay",
        { overlay_id: "ov-1", whole: false },
      ),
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
        start_sec: 20,
        end_sec: 24,
      }),
    ]);
    vi.mocked(pickOverlayFile).mockResolvedValue({
      chosen: {
        path: "/Users/ada/Beach.mov",
        kind: "broll",
        durationSec: 6,
        hasSound: true,
      },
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
    expect(within(add).getByLabelText("End")).toHaveValue("0:06.0");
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
      await screen.findByRole("button", {
        name: "Edit still card.png, 0:20 to 0:24",
      }),
    );
    const edit = screen.getByRole("form", {
      name: "Edit still card.png, 0:20 to 0:24",
    });
    expect(within(edit).getByLabelText("File")).toHaveValue("raw/card.png");
    vi.mocked(pickOverlayFile).mockResolvedValue({
      chosen: {
        path: "/Users/ada/logo.png",
        kind: "still",
        durationSec: null,
        hasSound: false,
      },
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
    serve([]);
    const announceStatus = vi.fn();
    useDawStore.setState({ announceStatus });
    let ended: AbortSignal | undefined;
    let sent: string | undefined;
    vi.mocked(keepOverlayFile).mockImplementation(
      (_path, _file, copyId, signal) =>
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
    expect(screen.getByRole("button", { name: "Add overlay" })).toBeGated();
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

  it("keeps the keyboard's place after Save, Cancel and Remove", async () => {
    setHostProject();
    const at = (id: string, start_sec: number) =>
      overlayEntry({ id, ref: "ada", start_sec, end_sec: start_sec + 4 });
    const [first, second] = [at("a", 2), at("b", 10)];
    serve([first, second]);
    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    const press = async (name: string) =>
      user.click(await screen.findByRole("button", { name }));
    const edit = (name: string) => screen.getByRole("button", { name });
    const SECOND = "lower third Host, 0:10 to 0:14";

    await press(`Edit ${HOST}`);
    await press("Cancel");
    expect(edit(`Edit ${HOST}`)).toHaveFocus();

    await press(`Edit ${HOST}`);
    await user.type(
      screen.getByLabelText("Line under the name", {
        selector: ".video-overlays-edit-form input",
      }),
      "Host",
    );
    await press("Save");
    await waitFor(() => expect(edit(`Edit ${HOST}`)).toHaveFocus());

    serve([second]);
    await press(`Remove ${HOST}`);
    await waitFor(() => expect(edit(`Edit ${SECOND}`)).toHaveFocus());

    serve([]);
    await press(`Remove ${SECOND}`);
    await waitFor(() =>
      expect(
        screen.getByRole("heading", { name: "Video overlays" }),
      ).toHaveFocus(),
    );
  });

  it("goes to the add form's heading when Add overlay stays disabled", async () => {
    setHostProject();
    serve([]);
    let answer: (reply: ReturnType<typeof overlayCommandReply>) => void = () =>
      undefined;
    vi.mocked(submitDocumentCommand).mockReturnValue(
      new Promise((resolve) => {
        answer = resolve;
      }),
    );
    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    await user.selectOptions(await screen.findByLabelText("Person"), "Host");
    const add = screen.getByRole("button", { name: "Add overlay" });
    await user.click(add);
    await waitFor(() => expect(add).toBeGated());
    expect(add).toHaveFocus();
    serve([overlayEntry({ ref: "ada", start_sec: 0, end_sec: 4 })]);
    await act(async () => answer(overlayCommandReply()));
    await waitFor(() => expect(add).toHaveAccessibleDescription(/^Row 1 /));
    expect(add).toBeGated();
    expect(screen.getByRole("heading", { name: "Add overlay" })).toHaveFocus();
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
        screen.getByRole("list", { name: "Overlays" }),
      ).toBeInTheDocument();
    });
  });

  it("fills the times from the playhead, offers the show's people, edits in one command and shows an overlay in Monitor", async () => {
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
        screen.getByRole("button", { name: `Edit ${HOST}` }),
      ).toBeInTheDocument();
    });

    // The people of the show, and nobody for music or an intro.
    const person = screen.getByLabelText("Person");
    expect(
      within(person)
        .getAllByRole("option")
        .map((option) => option.textContent),
    ).toEqual(["Choose a person", "Host", "Guest"]);
    const add = screen.getByRole("button", { name: "Add overlay" });
    expect(add).toBeGated();
    expect(add).toHaveAccessibleDescription("Choose a person.");
    await user.selectOptions(person, "Guest");
    expect(add).toBeGated();
    expect(add).toHaveAccessibleDescription(
      "Row 1 already has an overlay from 0:02 to 0:06. Choose another time or row.",
    );
    await user.click(screen.getByRole("radio", { name: "B-Roll" }));
    expect(screen.queryByLabelText("Person")).toBeNull();
    await user.click(screen.getByRole("radio", { name: "Lower third" }));

    // Use playhead fills Start & End from the playhead, 4 seconds long
    await user.click(screen.getByRole("button", { name: "Use playhead" }));
    expect(screen.getByLabelText("Start")).toHaveValue("0:12.3");
    expect(screen.getByLabelText("End")).toHaveValue("0:16.3");
    expect(add).toBeEnabled();

    // Preview button calls onPreviewInMonitor past fade-in (or midpoint for short overlays)
    await user.click(screen.getByRole("button", { name: `Preview ${HOST}` }));
    expect(onPreviewInMonitor).toHaveBeenCalledWith(2.3);

    await user.click(
      screen.getByRole("button", {
        name: "Preview lower third Guest, 0:10.0 to 0:10.4",
      }),
    );
    expect(onPreviewInMonitor).toHaveBeenCalledWith(10.2);

    // Open inline edit form, check axe with form open, validate bad bounds, then Save
    await user.click(screen.getByRole("button", { name: `Edit ${HOST}` }));
    const editForm = screen.getByRole("form", { name: `Edit ${HOST}` });
    await expectNoA11yViolations(container);

    const editEnd = within(editForm).getByLabelText("End");
    await user.clear(editEnd);
    await user.type(editEnd, "1");
    expect(within(editForm).getByRole("button", { name: "Save" })).toBeGated();

    await user.click(within(editForm).getByRole("button", { name: "Cancel" }));
    expect(screen.queryByRole("form", { name: `Edit ${HOST}` })).toBeNull();

    await user.click(screen.getByRole("button", { name: `Edit ${HOST}` }));
    const reopened = screen.getByRole("form", { name: `Edit ${HOST}` });
    const editRef = within(reopened).getByLabelText("Person");
    const editStart = within(reopened).getByLabelText("Start");
    const editEnd2 = within(reopened).getByLabelText("End");
    const editZ = within(reopened).getByLabelText("Row");
    await user.selectOptions(editRef, "Guest");
    await user.clear(editStart);
    await user.type(editStart, "4.5");
    await user.clear(editEnd2);
    await user.type(editEnd2, "9.5");
    expect(editZ).toHaveValue("1");
    await user.clear(editZ);
    await user.type(editZ, "2");
    serve([ov1Updated, ov2Short]);
    await user.click(within(reopened).getByRole("button", { name: "Save" }));

    expect(
      await screen.findByText("Guest · 0:05 to 0:10 · Row 2"),
    ).toBeInTheDocument();
    expect(submitDocumentCommand).toHaveBeenCalledExactlyOnceWith(
      PROJECT_PATH,
      "UpdateOverlay",
      {
        overlay_id: "ov-1",
        ref: "grace",
        start: 4.5,
        end: 9.5,
        z: 1,
        times_head_id: "root",
      },
    );
    expect(screen.queryByRole("form", { name: `Edit ${HOST}` })).toBeNull();
  });

  it("names people, also one who is not in the episode, and changes who a lower third is for", async () => {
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
      media_path: "raw/desk.mp4",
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
      expect(screen.getByText("Host · 0:01 to 0:05")).toBeInTheDocument();
    });
    expect(
      screen.getByText("Someone not in this episode · 0:06 to 0:09"),
    ).toBeInTheDocument();
    expect(
      screen.getByText("desk.mp4 · 0:10 to 0:14 · Row 2"),
    ).toBeInTheDocument();

    await user.click(
      screen.getByRole("button", {
        name: "Edit lower third Someone not in this episode, 0:06 to 0:09",
      }),
    );
    expect(
      within(screen.getByRole("form", { name: /^Edit / })).getByLabelText(
        "Person",
      ),
    ).toHaveDisplayValue("Someone not in this episode");

    await user.click(
      screen.getByRole("button", {
        name: "Edit lower third Host, 0:01 to 0:05",
      }),
    );
    const editForm = screen.getByRole("form", {
      name: "Edit lower third Host, 0:01 to 0:05",
    });
    const person = within(editForm).getByLabelText("Person");
    expect(person).toHaveDisplayValue("Host");
    await expectNoA11yViolations(container);
    await user.selectOptions(person, "Guest");

    serve([updated, ltUnknown, brollSameRef]);
    await user.click(within(editForm).getByRole("button", { name: "Save" }));
    expect(await screen.findByText("Guest · 0:01 to 0:05")).toBeInTheDocument();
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

  it("enforces single overlay row on phone viewports with Single row pill, no Row field, a hint for an overlay on another row, and axe clean", async () => {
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
      expect(screen.queryByLabelText("Row")).toBeNull();

      await user.selectOptions(screen.getByLabelText("Person"), "Host");
      await user.clear(screen.getByLabelText("Start"));
      await user.type(screen.getByLabelText("Start"), "0:20");
      await user.clear(screen.getByLabelText("End"));
      await user.type(screen.getByLabelText("End"), "0:24");
      await user.click(screen.getByRole("button", { name: "Add overlay" }));
      await waitFor(() => {
        expect(submitDocumentCommand).toHaveBeenLastCalledWith(
          PROJECT_PATH,
          "AddOverlay",
          expect.objectContaining({ z: 0 }),
        );
      });

      // An overlay on the bottom row has no hint.
      await user.click(
        screen.getByRole("button", {
          name: "Edit lower third Host, 0:01 to 0:05",
        }),
      );
      const editZeroForm = screen.getByRole("form", {
        name: "Edit lower third Host, 0:01 to 0:05",
      });
      expect(within(editZeroForm).queryByLabelText("Row")).toBeNull();
      expect(
        within(editZeroForm).queryByText(/overlays share one row/),
      ).toBeNull();

      // One on a higher row says that Save moves it to the bottom.
      await user.click(
        screen.getByRole("button", {
          name: "Edit b-roll desk-broll, 0:06 to 0:10",
        }),
      );
      const editTwoForm = screen.getByRole("form", {
        name: "Edit b-roll desk-broll, 0:06 to 0:10",
      });
      expect(within(editTwoForm).queryByLabelText("Row")).toBeNull();
      expect(
        within(editTwoForm).getByText(
          "On a phone, overlays share one row. Save moves this one to row 1, at the bottom.",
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

      // Explicit isPhone={false} prop overrides phone viewport detection.
      const { container: overrideContainer } = render(
        <ModelsContext.Provider value={models(true)}>
          <VideoOverlaysPanel isPhone={false} />
        </ModelsContext.Provider>,
      );
      await waitFor(() => {
        expect(
          within(overrideContainer).getByLabelText("Row"),
        ).toBeInTheDocument();
      });
      expect(within(overrideContainer).queryByText("Single row")).toBeNull();
    } finally {
      vi.unstubAllGlobals();
    }
  });

  it("marks wide text fields (File, Name, Line under the name) so long paths and titles stretch without squeezing m:ss.s inputs", async () => {
    setHostProject();
    serve([]);
    const user = userEvent.setup();
    render(
      <ModelsContext.Provider value={models(true)}>
        <VideoOverlaysPanel />
      </ModelsContext.Provider>,
    );
    const addForm = within(
      await screen.findByRole("form", { name: "Add video overlay" }),
    );
    expect(addForm.getByLabelText("Name").closest("label")).toHaveClass(
      "video-overlays-field--wide",
    );
    expect(
      addForm.getByLabelText("Line under the name").closest("label"),
    ).toHaveClass("video-overlays-field--wide");
    expect(addForm.getByLabelText("Start").closest("label")).not.toHaveClass(
      "video-overlays-field--wide",
    );
    expect(addForm.getByLabelText("End").closest("label")).not.toHaveClass(
      "video-overlays-field--wide",
    );

    await user.click(addForm.getByRole("radio", { name: "B-Roll" }));
    expect(addForm.getByLabelText("File").closest("label")).toHaveClass(
      "video-overlays-field--wide",
    );
    expect(
      addForm.getByLabelText("Start in clip").closest("label"),
    ).not.toHaveClass("video-overlays-field--wide");
  });
});
