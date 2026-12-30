import {
  act,
  fireEvent,
  render as rtlRender,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactElement } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  BootstrapJobSnapshot,
  RecentProject,
  VersionProblem,
} from "../../api";
import * as api from "../../api";
import * as kitsApi from "../../api/kits";
import * as segments from "../../api/segments";
import { CREATE_LABEL, REPORT_TITLE } from "../../home/HelpDialogView";
import { PHONE_MQ, TABLET_MQ } from "../../hooks/useViewportClass";
import * as ingest from "../../ingest/ingestFiles";
import { KIT_FILE, waitingKit } from "../../kits/fixtures";
import { ModelsProvider } from "../../models/ModelsProvider";
import { ModelsContext, useModels } from "../../models/useModels";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { first as firstItem } from "../../test/at";
import { deferred } from "../../test/deferred";
import { waitForDialogFocus } from "../../test/dialogFocus";
import { stubMatchMedia } from "../../test/matchMedia";
import { pipelineConfig } from "../../test/pipelineConfigFixture";
import {
  modelStatus,
  modelsApi,
  modelsWrapper,
  registryRows,
} from "../../test/renderWithModels";
import {
  UNSUPPORTED_SENTENCE,
  UNSUPPORTED_STATUS,
} from "../../test/unsupportedStatus";
import { ApiError } from "../../utils/apiError";
import {
  _resetHomeVisitCountForTests,
  HOME_SCREEN_HINT_DISMISSED_KEY,
  HOME_VISITS_KEY,
} from "../../utils/homeScreenHint";
import {
  takeAutoRun,
  takeImportNotes,
  takeOpenStage,
} from "../../utils/openIntent";
import {
  readDeliverOutput,
  readLastStage,
  writeDeliverOutput,
  writeLastStage,
} from "../../utils/stagePref";
import { writeSoundScanStart } from "../prepare/soundScan";
import { HomeScreen, SETUP_DISMISSED_KEY } from "./HomeScreen";
import { notAudioLine } from "./homeModel";

const tauri = vi.hoisted(() => ({ on: false }));
vi.mock("@tauri-apps/api/core", () => ({ isTauri: () => tauri.on }));
vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  fetchBootstrapStatus: vi.fn(),
  fetchBootstrapJob: vi.fn(),
  waitForBootstrapJob: vi.fn(),
  cancelBootstrap: vi.fn(),
  runBootstrap: vi.fn(),
  listRecentProjects: vi.fn(),
  forgetRecentProject: vi.fn(),
  revealRecentProject: vi.fn(),
  duplicateRecentProject: vi.fn(),
  createEpisodeProject: vi.fn(),
  enqueueSetupRun: vi.fn(),
  addTrackCommand: vi.fn(),
  cancelStagedMediaBatch: vi.fn(),
  importMediaBatchCommand: vi.fn(),
  uploadMediaFile: vi.fn(),
  openEpisodeProject: vi.fn(),
  loadPipelineConfig: vi.fn(),
  putPipelineConfig: vi.fn(),
  pickEpisodeProject: vi.fn(),
  fetchDiagnosticsMeta: vi.fn(async () => ({
    report_available: false,
    support_url: null,
    privacy_url: null,
    repository_url: null,
    release_manifest_url: null,
  })),
}));
vi.mock("../../api/kits", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/kits")>()),
  loadKits: vi.fn(),
  previewKitImport: vi.fn(),
  cancelKitImport: vi.fn(),
}));
vi.mock("../../api/segments", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api/segments")>()),
  loadSegments: vi.fn(),
  removeSegment: vi.fn(),
}));
vi.mock("../../ingest/ingestFiles", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../ingest/ingestFiles")>()),
  pickAudioFiles: vi.fn(),
  ingestIntoNewProject: vi.fn(),
}));

const loadKits = vi.mocked(kitsApi.loadKits);
const loadSegments = vi.mocked(segments.loadSegments);
const removeSegment = vi.mocked(segments.removeSegment);
const list = vi.mocked(api.listRecentProjects);
const forget = vi.mocked(api.forgetRecentProject);
const reveal = vi.mocked(api.revealRecentProject);
const duplicate = vi.mocked(api.duplicateRecentProject);
const create = vi.mocked(api.createEpisodeProject);
const enqueueSetup = vi.mocked(api.enqueueSetupRun);
const open = vi.mocked(api.openEpisodeProject);
const loadCfg = vi.mocked(api.loadPipelineConfig);
const putCfg = vi.mocked(api.putPipelineConfig);
const pick = vi.mocked(api.pickEpisodeProject);
const pickFiles = vi.mocked(ingest.pickAudioFiles);
const ingestInto = vi.mocked(ingest.ingestIntoNewProject);

const EP = "/ws/rosa/episode.sharecut";

function freshConfig() {
  return pipelineConfig({
    config: { transcribe: { language: "fr" } },
    enabled_steps: ["transcribe_tracks"],
  });
}

const SCAN_ON_BODY = {
  config: {
    transcribe: { language: "fr" },
    tighten: { apply_non_speech: true },
  },
  enabled_steps: ["transcribe_tracks", "apply_sound_actions"],
};

function recent(overrides: Partial<RecentProject> = {}): RecentProject {
  return {
    path: EP,
    name: "Rosa and Maya",
    opened_at: new Date().toISOString(),
    edited_at: new Date().toISOString(),
    duration_sec: 3130,
    stage: "review",
    chip: { text: "Review 6", state: "needs-you" },
    peaks: [],
    folder_missing: false,
    ...overrides,
  };
}

function render(ui: ReactElement, ready = true) {
  return rtlRender(ui, {
    wrapper: modelsWrapper(
      modelsApi({ status: modelStatus(registryRows(), { ready }) }),
    ),
  });
}

function renderOnAPhone(ui: ReactElement) {
  return rtlRender(ui, {
    wrapper: modelsWrapper(
      modelsApi({
        status: modelStatus(registryRows(), {
          ready: true,
          host: UNSUPPORTED_STATUS.host,
        }),
      }),
    ),
  });
}

async function chooseAppMenuRow(
  user: ReturnType<typeof userEvent.setup>,
  name: string,
) {
  await user.click(screen.getByRole("button", { name: "ShareCut app menu" }));
  await user.click(screen.getByRole("menuitem", { name }));
}

// jsdom schedules frames on setTimeout: a faked one left pending would stop
// requestAnimationFrame for the rest of the file.
function restoreRealTimers() {
  vi.runOnlyPendingTimers();
  vi.useRealTimers();
}

describe("HomeScreen", () => {
  const assign = vi.fn();

  beforeEach(() => {
    tauri.on = false;
    vi.clearAllMocks();
    useDawStore.getState().setCommandPaletteOpen(false);
    useDawStore.getState().setHelpDialogOpen(false);
    useDawStore.getState().setModelsSheetOpen(false);
    useDawStore.getState().setSegmentLibraryOpen(false);
    useDawStore.getState().setHostMcpDialogOpen(false);
    window.sessionStorage.clear();
    window.localStorage.clear();
    list.mockResolvedValue([recent()]);
    loadSegments.mockResolvedValue([]);
    loadKits.mockResolvedValue([]);
    forget.mockResolvedValue(undefined);
    enqueueSetup.mockReset().mockResolvedValue(true);
    assign.mockReset();
    vi.stubGlobal("location", {
      href: "http://127.0.0.1:8765/?home=1",
      search: "?home=1",
      assign,
    });
  });

  afterEach(() => {
    vi.unstubAllGlobals();
  });

  function navigatedTo(): URL {
    expect(assign).toHaveBeenCalledOnce();
    return new URL(String(assign.mock.calls[0]?.[0]));
  }

  it("refreshes Recent while an episode waits for setup and then runs", async () => {
    vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
    const waiting = recent({
      stage: "prepare",
      chip: { text: "Waiting for setup", state: "needs-you" },
    });
    list.mockResolvedValue([waiting]);
    const { unmount } = render(<HomeScreen />);
    try {
      await act(async () => vi.advanceTimersByTimeAsync(0));
      expect(screen.getByText("Waiting for setup")).toBeVisible();
      list.mockResolvedValue([
        recent({ chip: { text: "Processing", state: "running" } }),
      ]);
      await act(async () => vi.advanceTimersByTimeAsync(5000));
      expect(screen.queryByText("Waiting for setup")).not.toBeInTheDocument();
      expect(screen.getByText("Processing")).toBeVisible();
      list.mockResolvedValue([recent()]);
      await act(async () => vi.advanceTimersByTimeAsync(5000));
      expect(screen.getByText("Review 6")).toBeVisible();
    } finally {
      unmount();
      restoreRealTimers();
    }
  });

  it("lists the recent episodes as cards", async () => {
    render(<HomeScreen />);
    const list_ = await screen.findByRole("list", { name: "Recent episodes" });
    const card = within(list_).getByRole("button", { name: /Rosa and Maya/ });
    expect(card).toHaveTextContent("52:10 · edited just now");
    expect(card).toHaveTextContent("Review 6");
  });

  it("shows the empty line when nothing was opened yet", async () => {
    list.mockResolvedValue([]);
    render(<HomeScreen />);
    expect(
      await screen.findByText("Your episodes will appear here."),
    ).toBeInTheDocument();
  });

  it("retains the focused card while restored-page recents reload", async () => {
    let finish!: (value: RecentProject[]) => void;
    list.mockResolvedValueOnce([recent()]).mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    render(<HomeScreen />);
    const card = await screen.findByRole("button", { name: /Rosa and Maya/ });
    card.focus();
    act(() => {
      window.dispatchEvent(
        new PageTransitionEvent("pageshow", { persisted: true }),
      );
    });
    expect(list).toHaveBeenCalledTimes(2);
    expect(card).toHaveFocus();
    expect(card).toBeInTheDocument();
    await act(async () => {
      finish([recent({ name: "Latest episode" })]);
    });
    expect(await screen.findByRole("button", { name: /Latest episode/ })).toBe(
      card,
    );
    expect(card).toHaveFocus();
  });

  it("keeps a newer restored-page list when an older read finishes last", async () => {
    let oldReply!: (value: RecentProject[]) => void;
    let newReply!: (value: RecentProject[]) => void;
    list
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            oldReply = resolve;
          }),
      )
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            newReply = resolve;
          }),
      );
    render(<HomeScreen />);
    act(() => {
      window.dispatchEvent(
        new PageTransitionEvent("pageshow", { persisted: true }),
      );
    });
    expect(list).toHaveBeenCalledTimes(2);
    await act(async () => {
      newReply([recent({ name: "Latest episode" })]);
    });
    expect(
      await screen.findByRole("button", { name: /Latest episode/ }),
    ).toBeInTheDocument();
    await act(async () => {
      oldReply([recent({ name: "Retired episode" })]);
    });
    expect(
      screen.getByRole("button", { name: /Latest episode/ }),
    ).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: /Retired episode/ }),
    ).toBeNull();
  });

  it("opens a card on the stage its chip names and drops ?home=1", async () => {
    const user = userEvent.setup();
    open.mockResolvedValue({ project_path: EP, name: "rosa" });
    render(<HomeScreen />);
    await user.click(await screen.findByRole("button", { name: /Rosa/ }));
    await waitFor(() => expect(open).toHaveBeenCalledWith(EP, undefined));
    await waitFor(() => expect(assign).toHaveBeenCalled());
    const url = navigatedTo();
    expect(url.searchParams.get("project")).toBe(EP);
    expect(url.searchParams.has("home")).toBe(false);
    expect(takeOpenStage(EP)).toBe("review");
  });

  it("says so in plain words when an episode will not open", async () => {
    const user = userEvent.setup();
    open.mockRejectedValue(
      new ApiError("boom /secret/path", "project_open_failed", 400),
    );
    render(<HomeScreen />);
    await user.click(await screen.findByRole("button", { name: /Rosa/ }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("That episode didn't open. Try again.");
    expect(alert).not.toHaveTextContent("secret");
    expect(assign).not.toHaveBeenCalled();
  });

  it("tells the user to rename the old file by hand when Studio could not", async () => {
    const user = userEvent.setup();
    open.mockRejectedValue(
      new ApiError("boom /secret/path", "project_old_filename", 400),
    );
    render(<HomeScreen />);
    await user.click(await screen.findByRole("button", { name: /Rosa/ }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent(
      "Studio couldn't update this episode's old file name. In its folder, rename episode.project.json to episode.sharecut, then open it again.",
    );
    expect(alert).not.toHaveTextContent("secret");
    expect(assign).not.toHaveBeenCalled();
  });

  it("shows the server's plain words when an episode was saved by a newer app", async () => {
    const user = userEvent.setup();
    const message =
      "This episode was saved by a newer version of ShareCut Studio (project format 3.0). Update the app, then open it again.";
    open.mockRejectedValue(new ApiError(message, "project_version_newer", 400));
    render(<HomeScreen />);
    await user.click(await screen.findByRole("button", { name: /Rosa/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(message);
    expect(assign).not.toHaveBeenCalled();
  });

  it("shows any other coded open refusal in the server's words when they read as plain words", async () => {
    const user = userEvent.setup();
    open.mockRejectedValue(
      new ApiError(
        "The project file is damaged and could not be read. Restore it from a backup.",
        "project_unreadable",
        400,
      ),
    );
    render(<HomeScreen />);
    await user.click(await screen.findByRole("button", { name: /Rosa/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Restore it from a backup.",
    );
  });

  it("keeps the generic line when a coded refusal carries a path", async () => {
    const user = userEvent.setup();
    open.mockRejectedValue(
      new ApiError(
        "Cannot read /Users/rosa/ep/episode.sharecut",
        "some_code",
        400,
      ),
    );
    render(<HomeScreen />);
    await user.click(await screen.findByRole("button", { name: /Rosa/ }));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("That episode didn't open. Try again.");
    expect(alert).not.toHaveTextContent("Users");
  });

  it("says a failed read and reads again on Try again", async () => {
    const user = userEvent.setup();
    list.mockRejectedValueOnce(new Error("500"));
    render(<HomeScreen />);
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Couldn't load your episodes.",
    );
    await user.click(screen.getByRole("button", { name: "Try again" }));
    expect(
      await screen.findByRole("list", { name: "Recent episodes" }),
    ).toBeInTheDocument();
    expect(list).toHaveBeenCalledTimes(2);
  });

  it("keeps typing in the path field when the list arrives late", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("location", {
      href: "http://127.0.0.1:8765/?home=1&openOther=1",
      search: "?home=1&openOther=1",
      assign,
    });
    render(<HomeScreen />);
    const field = await screen.findByRole("textbox", {
      name: "Folder of the episode",
    });
    await screen.findByRole("list", { name: "Recent episodes" });
    expect(field).toHaveFocus();
    await user.keyboard("/ws");
    expect(field).toHaveValue("/ws");
  });

  it("shows a card's open failure even when the path field is closed", async () => {
    const user = userEvent.setup();
    pick.mockResolvedValue({ unavailable: true });
    open.mockRejectedValue(new ApiError("x", "project_open_failed", 400));
    render(<HomeScreen />);
    await user.click(
      await screen.findByRole("button", { name: "Open other…" }),
    );
    await screen.findByRole("textbox", { name: "Folder of the episode" });
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Rosa/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "That episode didn't open. Try again.",
    );
  });

  it("says Opening… while a card opens and refuses a second action in words", async () => {
    const user = userEvent.setup();
    let release: (v: { project_path: string; name: string }) => void = () => {};
    open.mockReturnValue(new Promise((resolve) => (release = resolve)));
    render(<HomeScreen />);
    await user.click(await screen.findByRole("button", { name: /Rosa/ }));
    expect(await screen.findByText("Opening…")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Rosa/ })).toHaveAttribute(
      "aria-busy",
      "true",
    );
    await user.click(screen.getByRole("button", { name: /^Record/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Finish the current step first.",
    );
    expect(create).not.toHaveBeenCalled();
    release({ project_path: EP, name: "rosa" });
    await waitFor(() => expect(assign).toHaveBeenCalled());
    expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Rosa/ })).toHaveAttribute(
      "aria-busy",
      "true",
    );
  });

  it("blocks every switch while a recording is armed", async () => {
    const user = userEvent.setup();
    vi.stubGlobal("location", {
      href: "http://127.0.0.1:8765/?home=1&sc_close_guard=host",
      search: "?home=1&sc_close_guard=host",
      assign,
    });
    render(<HomeScreen />);
    await user.click(await screen.findByRole("button", { name: /Rosa/ }));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "Return to the recording project",
    );
    await user.click(screen.getByRole("button", { name: /^Record/ }));
    expect(open).not.toHaveBeenCalled();
    expect(create).not.toHaveBeenCalled();
    expect(assign).not.toHaveBeenCalled();
  });

  describe("Open other", () => {
    it("opens what the OS picker returns", async () => {
      const user = userEvent.setup();
      pick.mockResolvedValue({ project_path: EP });
      open.mockResolvedValue({ project_path: EP, name: "rosa" });
      render(<HomeScreen />);
      await user.click(
        await screen.findByRole("button", { name: "Open other…" }),
      );
      await waitFor(() => expect(assign).toHaveBeenCalled());
      expect(open).toHaveBeenCalledWith(EP, undefined);
      expect(navigatedTo().searchParams.get("project")).toBe(EP);
    });

    it("shows a cancel detail and stays", async () => {
      const user = userEvent.setup();
      pick.mockResolvedValue({
        cancelled: true,
        detail: "File dialog timed out.",
      });
      render(<HomeScreen />);
      await user.click(
        await screen.findByRole("button", { name: "Open other…" }),
      );
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "File dialog timed out.",
      );
      expect(open).not.toHaveBeenCalled();
    });

    it.each(["", "   "])(
      "asks for an episode folder when the path is %j",
      async (path) => {
        const user = userEvent.setup();
        pick.mockResolvedValue({ unavailable: true });
        render(<HomeScreen />);
        const trigger = await screen.findByRole("button", {
          name: "Open other…",
        });
        await user.click(trigger);
        const field = await screen.findByRole("textbox", {
          name: "Folder of the episode",
        });
        await waitFor(() => expect(field).toHaveFocus());
        if (path) await user.type(field, path);
        await user.keyboard("{Enter}");
        expect(await screen.findByRole("alert")).toHaveTextContent(
          "Type or paste the path to the episode folder.",
        );
        expect(open).not.toHaveBeenCalled();
        await user.keyboard("{Escape}");
        expect(screen.queryByRole("textbox")).not.toBeInTheDocument();
        expect(trigger).toHaveFocus();
      },
    );

    it("falls back to a path field when there is no picker", async () => {
      const user = userEvent.setup();
      pick.mockResolvedValue({ unavailable: true });
      open.mockRejectedValueOnce(
        new ApiError("expected episode.sharecut", "project_path_invalid", 400),
      );
      render(<HomeScreen />);
      await user.click(
        await screen.findByRole("button", { name: "Open other…" }),
      );
      const field = await screen.findByRole("textbox", {
        name: "Folder of the episode",
      });
      await user.type(field, "/ws/nope{Enter}");
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "That folder has no ShareCut episode.",
      );
      open.mockResolvedValue({ project_path: EP, name: "rosa" });
      await user.clear(field);
      await user.type(field, `${EP}{Enter}`);
      await waitFor(() => expect(assign).toHaveBeenCalled());
      expect(open).toHaveBeenLastCalledWith(EP, undefined);
    });

    it.each([
      [
        "project_folder_missing",
        "Studio couldn't find that folder. Check the path, then try again.",
      ],
      [
        "project_not_a_folder",
        "That path is a file, not a folder. Choose the folder that holds episode.sharecut.",
      ],
      [
        "project_not_found",
        "That folder has no ShareCut episode. Choose the folder that holds episode.sharecut.",
      ],
      [
        "project_path_invalid",
        "That folder has no ShareCut episode. Choose the folder that holds episode.sharecut.",
      ],
    ])(
      "answers %s with its own sentence on the field, never the server's text",
      async (code, sentence) => {
        const user = userEvent.setup();
        pick.mockResolvedValue({ unavailable: true });
        open.mockRejectedValueOnce(
          new ApiError("no such thing at /secret/path", code, 400),
        );
        render(<HomeScreen />);
        await user.click(
          await screen.findByRole("button", { name: "Open other…" }),
        );
        const field = await screen.findByRole("textbox", {
          name: "Folder of the episode",
        });
        await user.type(field, "/ws/nope{Enter}");
        const alert = await screen.findByRole("alert");
        expect(alert.textContent).toBe(sentence);
        expect(alert.textContent).not.toContain("/secret/path");
        expect(field).toHaveAttribute("aria-invalid", "true");
        expect(field).toHaveAccessibleDescription(sentence);
        expect(screen.getAllByRole("alert")).toHaveLength(1);
      },
    );

    it("opens the path field at once when Studio sent the person here", async () => {
      vi.stubGlobal("location", {
        href: "http://127.0.0.1:8765/?home=1&openOther=1",
        search: "?home=1&openOther=1",
        assign,
      });
      render(<HomeScreen />);
      expect(
        await screen.findByRole("textbox", { name: "Folder of the episode" }),
      ).toBeInTheDocument();
    });
  });

  describe("on a device with no folder picker", () => {
    it("draws no Open other and no Find on a moved episode", async () => {
      list.mockResolvedValue([recent({ folder_missing: true })]);
      renderOnAPhone(<HomeScreen />);
      expect(await screen.findByText("Rosa and Maya")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: "Open other…" })).toBeNull();
      expect(screen.queryByRole("button", { name: /Find/ })).toBeNull();
      // The moved card still offers its one way out, the visible Remove from list.
      expect(
        screen.getByRole("button", {
          name: "Remove from list, Rosa and Maya",
        }),
      ).toBeInTheDocument();
    });

    it("leaves Mod+O alone", async () => {
      const user = userEvent.setup();
      renderOnAPhone(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      await user.keyboard("{Control>}o{/Control}");
      expect(pick).not.toHaveBeenCalled();
    });

    it("tells the person to remove a moved card, not to use Open other", async () => {
      const user = userEvent.setup();
      duplicate.mockRejectedValueOnce(
        new ApiError("gone", "project_file_missing", 404),
      );
      renderOnAPhone(<HomeScreen />);
      const card = await screen.findByRole("button", { name: /Rosa/ });
      await user.pointer({ keys: "[MouseRight]", target: card });
      await user.click(
        within(await screen.findByRole("menu", { name: /actions/ })).getByRole(
          "menuitem",
          { name: "Duplicate" },
        ),
      );
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "That episode's folder has moved. Remove the card.",
      );
    });

    it("keeps Open other and Find where a picker exists", async () => {
      list.mockResolvedValue([recent({ folder_missing: true })]);
      render(<HomeScreen />);
      expect(
        await screen.findByRole("button", { name: "Open other…" }),
      ).toBeInTheDocument();
      expect(screen.getByRole("button", { name: /Find/ })).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: /^Remove from list/ }),
      ).toBeInTheDocument();
    });
  });

  describe("Remove from list on a moved episode", () => {
    const REMOVE = "Remove from list, Rosa and Maya";

    it("forgets the card, leaves the episode, announces by name and lands focus on Import", async () => {
      const user = userEvent.setup();
      list.mockResolvedValue([recent({ folder_missing: true })]);
      render(<HomeScreen />);
      await user.click(await screen.findByRole("button", { name: REMOVE }));
      expect(forget).toHaveBeenCalledExactlyOnceWith(EP);
      expect(
        await screen.findByText("Your episodes will appear here."),
      ).toBeInTheDocument();
      expect(open).not.toHaveBeenCalled();
      const line = await screen.findByText("Removed from list: Rosa and Maya.");
      const status = line.closest("[role=status]")!;
      expect(status).toHaveClass("sr-only");
      expect(status.textContent).not.toContain(EP);
      await waitFor(() =>
        expect(document.querySelector(".sys-start--import")).toHaveFocus(),
      );
    });

    it("restores the card on failure and shows only the failure", async () => {
      const user = userEvent.setup();
      list.mockResolvedValue([recent({ folder_missing: true })]);
      forget.mockRejectedValueOnce(new Error("down"));
      render(<HomeScreen />);
      await user.click(await screen.findByRole("button", { name: REMOVE }));
      expect(
        await screen.findByText("That episode is still listed. Try again."),
      ).toBeInTheDocument();
      expect(
        await screen.findByRole("button", { name: REMOVE }),
      ).toBeInTheDocument();
      expect(screen.queryByText(/^Removed from list:/)).toBeNull();
    });

    it("clears an earlier notice before it removes, so a later failure shows only its own", async () => {
      const user = userEvent.setup();
      list.mockResolvedValue([
        recent({ folder_missing: true }),
        recent({ folder_missing: true, path: `${EP}.2`, name: "Maya" }),
      ]);
      forget.mockRejectedValueOnce(new Error("down"));
      render(<HomeScreen />);
      await user.click(await screen.findByRole("button", { name: REMOVE }));
      expect(
        await screen.findByText("That episode is still listed. Try again."),
      ).toBeInTheDocument();
      await user.click(
        await screen.findByRole("button", { name: "Remove from list, Maya" }),
      );
      expect(
        screen.queryByText("That episode is still listed. Try again."),
      ).toBeNull();
      expect(
        await screen.findByText("Removed from list: Maya."),
      ).toBeInTheDocument();
    });

    it("re-announces an identical name in a new node", async () => {
      const user = userEvent.setup();
      list.mockResolvedValue([
        recent({ folder_missing: true }),
        recent({ folder_missing: true, path: `${EP}.2` }),
      ]);
      render(<HomeScreen />);
      const first = firstItem(
        await screen.findAllByRole("button", { name: REMOVE }),
      );
      await user.click(first);
      const one = await screen.findByText("Removed from list: Rosa and Maya.");
      await user.click(await screen.findByRole("button", { name: REMOVE }));
      await waitFor(() =>
        expect(screen.getByText("Removed from list: Rosa and Maya.")).not.toBe(
          one,
        ),
      );
    });

    it("keeps one live region across removals and clears the line when the next remove starts", async () => {
      const user = userEvent.setup();
      list.mockResolvedValue([
        recent({ folder_missing: true }),
        recent({ folder_missing: true, path: `${EP}.2`, name: "Maya" }),
      ]);
      render(<HomeScreen />);
      await user.click(await screen.findByRole("button", { name: REMOVE }));
      const line = await screen.findByText("Removed from list: Rosa and Maya.");
      const region = line.closest("[role=status]")!;
      let finish: () => void = () => undefined;
      forget.mockReturnValueOnce(
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
      );
      await user.click(
        await screen.findByRole("button", { name: "Remove from list, Maya" }),
      );
      // The next remove has started and not answered: the earlier line is already gone.
      expect(screen.queryByText(/^Removed from list:/)).toBeNull();
      finish();
      const next = await screen.findByText("Removed from list: Maya.");
      expect(next.closest("[role=status]")).toBe(region);
      expect(region.isConnected).toBe(true);
    });

    it("keeps a later removal's line when an earlier removal fails afterwards", async () => {
      const user = userEvent.setup();
      list.mockResolvedValue([
        recent({ folder_missing: true }),
        recent({ folder_missing: true, path: `${EP}.2`, name: "Maya" }),
      ]);
      let fail: (error: Error) => void = () => undefined;
      forget.mockReturnValueOnce(
        new Promise<void>((_, reject) => {
          fail = reject;
        }),
      );
      render(<HomeScreen />);
      await user.click(await screen.findByRole("button", { name: REMOVE }));
      await user.click(
        await screen.findByRole("button", { name: "Remove from list, Maya" }),
      );
      await screen.findByText("Removed from list: Maya.");
      fail(new Error("down"));
      expect(
        await screen.findByText("That episode is still listed. Try again."),
      ).toBeInTheDocument();
      expect(screen.getByText("Removed from list: Maya.")).toBeInTheDocument();
      // A real reload still clears it.
      act(() => {
        window.dispatchEvent(
          new PageTransitionEvent("pageshow", { persisted: true }),
        );
      });
      expect(screen.queryByText(/^Removed from list:/)).toBeNull();
    });

    it("clears the line when Recent reloads", async () => {
      const user = userEvent.setup();
      list.mockResolvedValue([recent({ folder_missing: true })]);
      render(<HomeScreen />);
      await user.click(await screen.findByRole("button", { name: REMOVE }));
      await screen.findByText("Removed from list: Rosa and Maya.");
      act(() => {
        window.dispatchEvent(
          new PageTransitionEvent("pageshow", { persisted: true }),
        );
      });
      expect(screen.queryByText(/^Removed from list:/)).toBeNull();
    });

    it("clears the line after 6 seconds", async () => {
      list.mockResolvedValue([recent({ folder_missing: true })]);
      render(<HomeScreen />);
      const button = await screen.findByRole("button", { name: REMOVE });
      vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
      try {
        fireEvent.click(button);
        await act(async () => {
          await Promise.resolve();
        });
        expect(
          screen.getByText("Removed from list: Rosa and Maya."),
        ).toBeInTheDocument();
        act(() => {
          vi.advanceTimersByTime(5900);
        });
        expect(
          screen.getByText("Removed from list: Rosa and Maya."),
        ).toBeInTheDocument();
        act(() => {
          vi.advanceTimersByTime(200);
        });
        expect(screen.queryByText(/^Removed from list:/)).toBeNull();
      } finally {
        restoreRealTimers();
      }
    });
  });

  describe("Find", () => {
    it("opens the picked folder and drops the moved entry", async () => {
      const user = userEvent.setup();
      list.mockResolvedValue([recent({ folder_missing: true })]);
      const moved = "/new/rosa/episode.sharecut";
      pick.mockResolvedValue({ project_path: moved });
      open.mockResolvedValue({ project_path: moved, name: "rosa" });
      render(<HomeScreen />);
      await user.click(await screen.findByRole("button", { name: /Find/ }));
      await waitFor(() => expect(assign).toHaveBeenCalled());
      expect(open).toHaveBeenCalledWith(moved, EP); // its share links come along
      expect(forget).toHaveBeenCalledWith(EP);
      expect(navigatedTo().searchParams.get("project")).toBe(moved);
    });

    it("with no picker, replaces the moved entry once the path field opens the folder", async () => {
      const user = userEvent.setup();
      list.mockResolvedValue([recent({ folder_missing: true })]);
      pick.mockResolvedValue({ unavailable: true });
      const moved = "/new/rosa/episode.sharecut";
      open.mockResolvedValue({ project_path: moved, name: "rosa" });
      render(<HomeScreen />);
      await user.click(await screen.findByRole("button", { name: /Find/ }));
      const field = await screen.findByRole("textbox", {
        name: "Folder of the episode",
      });
      expect(screen.getByRole("alert").textContent).toBe(
        "Type the moved folder's path in the field, then press Open. It replaces this card.",
      );
      await user.type(field, `${moved}{Enter}`);
      await waitFor(() => expect(assign).toHaveBeenCalled());
      expect(forget).toHaveBeenCalledWith(EP);
      expect(navigatedTo().searchParams.get("project")).toBe(moved);
    });

    it("with no picker, forgets nothing once the person closes the path field and opens another folder", async () => {
      const user = userEvent.setup();
      list.mockResolvedValue([recent({ folder_missing: true })]);
      pick.mockResolvedValue({ unavailable: true });
      const other = "/other/maya/episode.sharecut";
      open.mockResolvedValue({ project_path: other, name: "maya" });
      render(<HomeScreen />);
      await user.click(await screen.findByRole("button", { name: /Find/ }));
      const field = await screen.findByRole("textbox", {
        name: "Folder of the episode",
      });
      await user.type(field, "{Escape}");
      expect(
        screen.queryByRole("textbox", { name: "Folder of the episode" }),
      ).not.toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: "Open other…" }));
      await user.type(
        await screen.findByRole("textbox", { name: "Folder of the episode" }),
        `${other}{Enter}`,
      );
      await waitFor(() => expect(assign).toHaveBeenCalled());
      expect(forget).not.toHaveBeenCalled();
    });

    it("forgets nothing when the picker is cancelled and another folder is typed", async () => {
      const user = userEvent.setup();
      vi.stubGlobal("location", {
        href: "http://127.0.0.1:8765/?home=1&openOther=1",
        search: "?home=1&openOther=1",
        assign,
      });
      list.mockResolvedValue([recent({ folder_missing: true })]);
      pick.mockResolvedValue({ cancelled: true });
      const other = "/other/maya/episode.sharecut";
      open.mockResolvedValue({ project_path: other, name: "maya" });
      render(<HomeScreen />);
      await user.click(await screen.findByRole("button", { name: /Find/ }));
      await waitFor(() => expect(pick).toHaveBeenCalled());
      await user.type(
        await screen.findByRole("textbox", { name: "Folder of the episode" }),
        `${other}{Enter}`,
      );
      await waitFor(() => expect(assign).toHaveBeenCalled());
      expect(forget).not.toHaveBeenCalled();
    });

    it("keeps the entry when the picker is cancelled", async () => {
      const user = userEvent.setup();
      list.mockResolvedValue([recent({ folder_missing: true })]);
      pick.mockResolvedValue({ cancelled: true });
      render(<HomeScreen />);
      await user.click(await screen.findByRole("button", { name: /Find/ }));
      await waitFor(() => expect(pick).toHaveBeenCalled());
      expect(forget).not.toHaveBeenCalled();
      expect(assign).not.toHaveBeenCalled();
    });
  });

  describe("the Source tiles", () => {
    it("Record creates an episode in the default folder and opens Record", async () => {
      const user = userEvent.setup();
      create.mockResolvedValue({ project_path: EP, name: "x" });
      loadCfg.mockResolvedValue(freshConfig());
      render(<HomeScreen />);
      await user.click(await screen.findByRole("button", { name: /^Record/ }));
      await waitFor(() => expect(assign).toHaveBeenCalled());
      expect(putCfg).toHaveBeenCalledWith(EP, SCAN_ON_BODY);
      expect(localStorage.getItem("sharecut.soundScanStartFailed")).toBeNull();
      expect(create).toHaveBeenCalledWith(
        "",
        expect.stringMatching(/^Untitled episode · \d+ \w{3}$/),
      );
      expect(navigatedTo().searchParams.get("project")).toBe(EP);
      expect(takeOpenStage(EP)).toBe("record");
    });

    it("Import uploads the chosen audio, then opens Prepare to process it", async () => {
      const user = userEvent.setup();
      const file = new File(["x"], "Rosa.wav", { type: "audio/wav" });
      pickFiles.mockResolvedValue([file]);
      create.mockResolvedValue({ project_path: EP, name: "Rosa" });
      ingestInto.mockResolvedValue({ added: 1 });
      loadCfg.mockResolvedValue(freshConfig());
      render(<HomeScreen />);
      await user.click(
        await screen.findByRole("button", { name: /^Import audio/ }),
      );
      await waitFor(() => expect(assign).toHaveBeenCalled());
      expect(create).toHaveBeenCalledWith("", "Rosa");
      expect(putCfg).toHaveBeenCalledWith(EP, SCAN_ON_BODY);
      expect(localStorage.getItem("sharecut.soundScanStartFailed")).toBeNull();
      expect(ingestInto).toHaveBeenCalledWith(
        EP,
        [file],
        expect.objectContaining({
          signal: expect.any(AbortSignal),
          onProgress: expect.any(Function),
          onCommitStart: expect.any(Function),
        }),
      );
      expect(takeOpenStage(EP)).toBe("prepare");
      expect(enqueueSetup).toHaveBeenCalledWith(EP);
      expect(enqueueSetup).toHaveBeenCalledAfter(ingestInto);
      expect(assign).toHaveBeenCalledAfter(enqueueSetup);
      expect(takeAutoRun(EP)).toBe(false);
    });

    it("uses the on-open run when the host cannot queue setup", async () => {
      const user = userEvent.setup();
      pickFiles.mockResolvedValue([new File(["x"], "Rosa.wav")]);
      create.mockResolvedValue({ project_path: EP, name: "Rosa" });
      ingestInto.mockResolvedValue({ added: 1 });
      loadCfg.mockResolvedValue(freshConfig());
      enqueueSetup.mockResolvedValue(false);
      render(<HomeScreen />);
      await user.click(
        await screen.findByRole("button", { name: /^Import audio/ }),
      );
      await waitFor(() => expect(assign).toHaveBeenCalledOnce());
      expect(takeAutoRun(EP)).toBe(true);
    });

    it("keeps the imported episode in Recent if queuing setup fails", async () => {
      expect.assertions(3);
      const user = userEvent.setup();
      pickFiles.mockResolvedValue([new File(["x"], "Rosa.wav")]);
      create.mockResolvedValue({ project_path: EP, name: "Rosa" });
      ingestInto.mockResolvedValue({ added: 1, fileNotes: "It is short." });
      loadCfg.mockResolvedValue(freshConfig());
      enqueueSetup.mockRejectedValue(new Error("queue unavailable"));
      render(<HomeScreen />);
      await user.click(
        await screen.findByRole("button", { name: /^Import audio/ }),
      );
      expect(
        await screen.findByText(/Audio was added to "Rosa".* It is short\.$/),
      ).toBeVisible();
      expect(assign).not.toHaveBeenCalled();
      expect(takeAutoRun(EP)).toBe(false);
    });

    it("Import is enabled and starts an episode while models are missing", async () => {
      const user = userEvent.setup();
      const file = new File(["x"], "Rosa.wav", { type: "audio/wav" });
      pickFiles.mockResolvedValue([file]);
      create.mockResolvedValue({ project_path: EP, name: "Rosa" });
      ingestInto.mockResolvedValue({ added: 1 });
      loadCfg.mockResolvedValue(freshConfig());
      render(<HomeScreen />, false);
      await screen.findByRole("button", { name: "Get ready" });
      const importButton = screen.getByRole("button", {
        name: /^Import audio/,
      });
      expect(importButton).toBeEnabled();
      expect(screen.getByRole("button", { name: "Get ready" })).not.toHaveClass(
        "primary",
      );
      await user.click(importButton);
      await waitFor(() => expect(assign).toHaveBeenCalled());
      expect(ingestInto).toHaveBeenCalledWith(
        EP,
        [file],
        expect.objectContaining({
          signal: expect.any(AbortSignal),
          onProgress: expect.any(Function),
          onCommitStart: expect.any(Function),
        }),
      );
      expect(takeOpenStage(EP)).toBe("prepare");
    });

    it("Import keeps this browser's Off for the new episode", async () => {
      const user = userEvent.setup();
      writeSoundScanStart(false);
      const file = new File(["x"], "Rosa.wav", { type: "audio/wav" });
      pickFiles.mockResolvedValue([file]);
      create.mockResolvedValue({ project_path: EP, name: "Rosa" });
      ingestInto.mockResolvedValue({ added: 1 });
      loadCfg.mockResolvedValue(
        pipelineConfig({
          config: { tighten: { apply_non_speech: true } },
          enabled_steps: ["transcribe_tracks", "apply_sound_actions"],
        }),
      );
      render(<HomeScreen />);
      await user.click(
        await screen.findByRole("button", { name: /^Import audio/ }),
      );
      await waitFor(() => expect(assign).toHaveBeenCalled());
      expect(putCfg).toHaveBeenCalledWith(EP, {
        config: { tighten: { apply_non_speech: false } },
        enabled_steps: ["transcribe_tracks"],
      });
    });

    it("Import with nothing chosen does nothing", async () => {
      const user = userEvent.setup();
      pickFiles.mockResolvedValue([]);
      render(<HomeScreen />);
      await user.click(
        await screen.findByRole("button", { name: /^Import audio/ }),
      );
      await waitFor(() => expect(pickFiles).toHaveBeenCalled());
      expect(create).not.toHaveBeenCalled();
    });

    it("a failed first upload says nothing was added and where the folder is", async () => {
      const user = userEvent.setup();
      pickFiles.mockResolvedValue([new File(["x"], "a.wav")]);
      create.mockResolvedValue({ project_path: EP, name: "a" });
      ingestInto.mockResolvedValue({
        added: 0,
        failed: new Error("Disk full."),
      });
      render(<HomeScreen />);
      await user.click(
        await screen.findByRole("button", { name: /^Import audio/ }),
      );
      expect(await screen.findByRole("alert")).toHaveTextContent(
        `Disk full. Nothing was added. The new episode has no audio yet and is still in Recent. Its folder is /ws/rosa.`,
      );
      expect(forget).not.toHaveBeenCalled();
      expect(assign).not.toHaveBeenCalled();
      expect(takeAutoRun(EP)).toBe(false);
    });

    it("a first upload that really fails leaves zero tracks, cancels staging, and says the episode has no audio", async () => {
      const user = userEvent.setup();
      const real = await vi.importActual<
        typeof import("../../ingest/ingestFiles")
      >("../../ingest/ingestFiles");
      ingestInto.mockImplementationOnce(real.ingestIntoNewProject);
      vi.mocked(api.uploadMediaFile).mockRejectedValue(new Error("Disk full."));
      vi.mocked(api.cancelStagedMediaBatch).mockResolvedValue({
        cancelled: true,
        batch_id: "deadbeef0001",
      });
      pickFiles.mockResolvedValue([new File(["x"], "a.wav")]);
      create.mockResolvedValue({ project_path: EP, name: "a" });
      render(<HomeScreen />);
      await user.click(
        await screen.findByRole("button", { name: /^Import audio/ }),
      );
      expect(await screen.findByRole("alert")).toHaveTextContent(
        `Disk full. Nothing was added. The new episode has no audio yet and is still in Recent. Its folder is /ws/rosa.`,
      );
      expect(api.importMediaBatchCommand).not.toHaveBeenCalled();
      expect(api.cancelStagedMediaBatch).toHaveBeenCalledOnce();
      expect(assign).not.toHaveBeenCalled();
    });

    it("shows live progress and lets the user Cancel during Home import staging", async () => {
      const user = userEvent.setup();
      let releaseIngest!: (value: {
        added: number;
        cancelled?: boolean;
      }) => void;
      ingestInto.mockImplementationOnce(async (_path, _files, opts) => {
        opts?.onProgress?.({ completedFiles: 1, totalFiles: 2, percent: 50 });
        return new Promise((resolve) => {
          opts?.signal?.addEventListener("abort", () => {
            resolve({ added: 0, cancelled: true });
          });
          releaseIngest = resolve;
        });
      });
      pickFiles.mockResolvedValue([
        new File(["a"], "a.wav"),
        new File(["b"], "b.wav"),
      ]);
      create.mockResolvedValue({ project_path: EP, name: "Episode, 6 Dec" });
      render(<HomeScreen />);
      await user.click(
        await screen.findByRole("button", { name: /^Import audio/ }),
      );
      expect(
        await screen.findByText("Importing 2 files · 50%"),
      ).toBeInTheDocument();
      const cancelBtn = screen.getByRole("button", { name: "Cancel" });
      await user.click(cancelBtn);
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "Import cancelled.",
      );
      expect(assign).not.toHaveBeenCalled();
      expect(releaseIngest).toBeTypeOf("function");
    });

    it("a later failed upload says how many files were added", async () => {
      const user = userEvent.setup();
      pickFiles.mockResolvedValue([
        new File(["x"], "a.wav"),
        new File(["y"], "b.wav"),
        new File(["z"], "c.wav"),
      ]);
      create.mockResolvedValue({ project_path: EP, name: "Episode, 29 Oct" });
      ingestInto.mockResolvedValue({
        added: 2,
        failed: new Error("Disk full."),
      });
      render(<HomeScreen />);
      await user.click(
        await screen.findByRole("button", { name: /^Import audio/ }),
      );
      expect(await screen.findByRole("alert")).toHaveTextContent(
        `Disk full. 2 of 3 files were added to "Episode, 29 Oct". Open it from Recent to add the rest. Its folder is /ws/rosa.`,
      );
      expect(forget).not.toHaveBeenCalled();
      expect(assign).not.toHaveBeenCalled();
    });

    it("says Starting an episode… while Record creates it", async () => {
      const user = userEvent.setup();
      let release: (v: { project_path: string; name: string }) => void =
        () => {};
      create.mockReturnValue(new Promise((resolve) => (release = resolve)));
      render(<HomeScreen />);
      await user.click(await screen.findByRole("button", { name: /^Record/ }));
      expect(await screen.findByText("Starting an episode…")).toBeVisible();
      release({ project_path: EP, name: "x" });
      await waitFor(() => expect(assign).toHaveBeenCalled());
    });

    it("ignores a second Record while the page is leaving", async () => {
      const user = userEvent.setup();
      create.mockResolvedValue({ project_path: EP, name: "x" });
      render(<HomeScreen />);
      const record = await screen.findByRole("button", { name: /^Record/ });
      await user.click(record);
      await waitFor(() => expect(assign).toHaveBeenCalledOnce());
      await user.click(record);
      expect(create).toHaveBeenCalledOnce();
      expect(assign).toHaveBeenCalledOnce();
    });

    it("frees Home when the browser restores it from the back-forward cache", async () => {
      const user = userEvent.setup();
      open.mockResolvedValue({ project_path: EP, name: "rosa" });
      create.mockResolvedValue({ project_path: EP, name: "x" });
      render(<HomeScreen />);
      const card = await screen.findByRole("button", { name: /Rosa/ });
      await user.click(card);
      await waitFor(() => expect(assign).toHaveBeenCalledOnce());
      expect(card).toHaveAttribute("aria-busy", "true");
      expect(screen.getByText("Opening…")).toBeInTheDocument();

      act(() => {
        window.dispatchEvent(new PageTransitionEvent("pageshow"));
      });
      expect(card).toHaveAttribute("aria-busy", "true");
      expect(screen.getByText("Opening…")).toBeInTheDocument();
      expect(list).toHaveBeenCalledOnce();

      act(() => {
        window.dispatchEvent(
          new PageTransitionEvent("pageshow", { persisted: true }),
        );
      });
      await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
      expect(card).not.toHaveAttribute("aria-busy");
      expect(screen.queryByText("Opening…")).not.toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: /^Record/ }));
      await waitFor(() => expect(create).toHaveBeenCalledOnce());
      expect(screen.queryByRole("alert")).not.toBeInTheDocument();
    });

    it("lets Record run again after a failed start", async () => {
      const user = userEvent.setup();
      create.mockRejectedValueOnce(new Error("nope"));
      create.mockResolvedValue({ project_path: EP, name: "x" });
      render(<HomeScreen />);
      const record = await screen.findByRole("button", { name: /^Record/ });
      await user.click(record);
      await screen.findByRole("alert");
      await user.click(record);
      await waitFor(() => expect(assign).toHaveBeenCalledOnce());
      expect(create).toHaveBeenCalledTimes(2);
    });

    it("a cancelled Import keeps a visible error", async () => {
      const user = userEvent.setup();
      create.mockRejectedValueOnce(new Error("nope"));
      render(<HomeScreen />);
      await user.click(await screen.findByRole("button", { name: /^Record/ }));
      await screen.findByRole("alert");
      pickFiles.mockResolvedValue([]);
      await user.click(screen.getByRole("button", { name: /^Import audio/ }));
      await waitFor(() => expect(pickFiles).toHaveBeenCalled());
      expect(screen.getByRole("alert")).toHaveTextContent(
        "The episode didn't start.",
      );
    });

    it("names an episode after the day when the file is called con", async () => {
      const user = userEvent.setup();
      pickFiles.mockResolvedValue([
        new File(["x"], "con.wav", { type: "audio/wav" }),
      ]);
      render(<HomeScreen />);
      await user.click(
        await screen.findByRole("button", { name: /^Import audio/ }),
      );
      await waitFor(() => expect(create).toHaveBeenCalled());
      expect(create).toHaveBeenCalledWith(
        "",
        expect.stringMatching(/^Episode, /),
      );
    });

    it("names a reserved Windows name instead of the generic failure", async () => {
      const user = userEvent.setup();
      const file = new File(["x"], "c:on.wav", { type: "audio/wav" });
      pickFiles.mockResolvedValue([file]);
      create.mockRejectedValue(
        new ApiError("server words", "project_name_reserved", 400),
      );
      render(<HomeScreen />);
      await user.click(
        await screen.findByRole("button", { name: /^Import audio/ }),
      );
      expect(await screen.findByRole("alert")).toHaveTextContent(
        `Windows can't use "c:on" as a folder name. Rename the file and drop it again.`,
      );
      expect(ingestInto).not.toHaveBeenCalled();
    });

    it("says the episode did not start when create fails", async () => {
      const user = userEvent.setup();
      create.mockRejectedValue(new Error("nope"));
      render(<HomeScreen />);
      await user.click(await screen.findByRole("button", { name: /^Record/ }));
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "The episode didn't start.",
      );
    });
  });

  describe("Setup", () => {
    it("shows an adopted Fast job's bytes and cancels that job while Best is selected", async () => {
      vi.stubGlobal(
        "fetch",
        vi.fn(() => Promise.reject(new Error("Unexpected live fetch"))),
      );
      const fast: BootstrapJobSnapshot = {
        id: "home-fast",
        kind: "bootstrap",
        failed_components: [],
        status: "running",
        components: ["whisper"],
        whisper_model: "tiny.en",
        download: {
          component: "whisper",
          bytes: 25_000_000,
          total: 75_000_000,
        },
      };
      vi.mocked(api.fetchBootstrapStatus).mockResolvedValue(
        modelStatus(registryRows()),
      );
      vi.mocked(api.fetchBootstrapJob).mockResolvedValue(fast);
      const done = deferred<BootstrapJobSnapshot>();
      vi.mocked(api.waitForBootstrapJob).mockReturnValue(done.promise);
      vi.mocked(api.cancelBootstrap).mockResolvedValue({
        ...fast,
        status: "cancelled",
      });
      rtlRender(
        <ModelsProvider>
          <HomeScreen />
        </ModelsProvider>,
      );
      expect(await screen.findByText("25 MB of 75 MB")).toBeVisible();
      expect(screen.getByText("Getting ShareCut ready")).toBeVisible();
      await userEvent.click(screen.getByRole("button", { name: /cancel/i }));
      await waitFor(() =>
        expect(api.cancelBootstrap).toHaveBeenCalledExactlyOnceWith(
          "home-fast",
        ),
      );
      expect(api.runBootstrap).not.toHaveBeenCalled();
      await act(async () => done.resolve({ ...fast, status: "cancelled" }));
      await waitFor(() =>
        expect(screen.queryByText("Getting ShareCut ready")).toBeNull(),
      );
      expect(
        await screen.findByRole("button", { name: "Get ready" }),
      ).toBeVisible();
    });

    it("counts Fast before word timing in the live job order and cancels the exact bundle", async () => {
      const fast: BootstrapJobSnapshot = {
        id: "home-fast-aligner",
        kind: "bootstrap",
        failed_components: [],
        status: "running",
        components: ["whisper", "word-aligner"],
        whisper_model: "tiny.en",
        download: {
          component: "whisper",
          bytes: 25_000_000,
          total: 75_000_000,
        },
      };
      vi.mocked(api.fetchBootstrapStatus).mockImplementation((variant) =>
        Promise.resolve(
          modelStatus(
            registryRows().map((row) =>
              row.id === "whisper" && variant === "tiny.en"
                ? {
                    ...row,
                    model: "tiny.en",
                    size: "75 MB",
                    size_bytes: 75_000_000,
                  }
                : row,
            ),
            { whisper_model: variant ?? "large-v3-turbo" },
          ),
        ),
      );
      vi.mocked(api.fetchBootstrapJob).mockResolvedValue(fast);
      const done = deferred<BootstrapJobSnapshot>();
      let progress: (job: BootstrapJobSnapshot) => void = () => undefined;
      vi.mocked(api.waitForBootstrapJob).mockImplementation((_id, options) => {
        progress = (job) => options?.onUpdate?.(job);
        return done.promise;
      });
      vi.mocked(api.cancelBootstrap).mockResolvedValue({
        ...fast,
        status: "cancelled",
      });
      rtlRender(
        <ModelsProvider>
          <HomeScreen />
        </ModelsProvider>,
      );
      expect(await screen.findByText("25 MB of 435 MB")).toBeVisible();
      act(() =>
        progress({
          ...fast,
          download: {
            component: "whisper",
            bytes: 75_000_000,
            total: 75_000_000,
          },
        }),
      );
      expect(await screen.findByText("75 MB of 435 MB")).toBeVisible();
      act(() =>
        progress({
          ...fast,
          download: {
            component: "word-aligner",
            bytes: 10_000_000,
            total: 360_000_000,
          },
        }),
      );
      expect(await screen.findByText("85 MB of 435 MB")).toBeVisible();
      act(() =>
        progress({
          ...fast,
          download: {
            component: "word-aligner",
            bytes: 20_000_000,
            total: null,
          },
        }),
      );
      expect(await screen.findByText("95 MB downloaded")).toBeVisible();
      expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
      await userEvent.click(screen.getByRole("button", { name: /cancel/i }));
      await waitFor(() =>
        expect(api.cancelBootstrap).toHaveBeenCalledExactlyOnceWith(
          "home-fast-aligner",
        ),
      );
      await act(async () => done.resolve({ ...fast, status: "cancelled" }));
      expect(
        await screen.findByRole("button", { name: "Get ready" }),
      ).toBeVisible();
    });

    it.each([
      {
        scenario: "adopting after a failure before bytes",
        sawPartialFast: false,
        total: 360_000_000,
        detail: "10 MB of 360 MB",
      },
      {
        scenario: "observing a failure after partial bytes",
        sawPartialFast: true,
        total: null,
        detail: "10 MB downloaded",
      },
    ])(
      "excludes failed Fast from Setup when $scenario",
      async ({ sawPartialFast, total, detail }) => {
        vi.stubGlobal(
          "fetch",
          vi.fn(() => Promise.reject(new Error("Unexpected live fetch"))),
        );
        const components = ["whisper", "word-aligner"];
        const fast = {
          id: "failed-fast-aligner",
          kind: "bootstrap",
          status: "running",
          components,
          whisper_model: "tiny.en",
          failed_components: [],
          current: 0,
          total: 2,
          failure: null,
          result: null,
          download: {
            component: "whisper",
            bytes: 25_000_000,
            total: 75_000_000,
          },
        };
        const aligner = {
          ...fast,
          failed_components: ["whisper"],
          current: 1,
          download: { component: "word-aligner", bytes: 10_000_000, total },
        };
        vi.mocked(api.fetchBootstrapStatus).mockImplementation((variant) =>
          Promise.resolve(
            modelStatus(
              registryRows().map((row) =>
                row.id === "whisper" && variant === "tiny.en"
                  ? {
                      ...row,
                      model: "tiny.en",
                      size: "75 MB",
                      size_bytes: 75_000_000,
                    }
                  : row,
              ),
              { whisper_model: variant ?? "large-v3-turbo" },
            ),
          ),
        );
        vi.mocked(api.fetchBootstrapJob).mockResolvedValue(
          sawPartialFast ? fast : aligner,
        );
        const done = deferred<BootstrapJobSnapshot>();
        let progress: (job: BootstrapJobSnapshot) => void = () => undefined;
        vi.mocked(api.waitForBootstrapJob).mockImplementation(
          (_id, options) => {
            progress = (job) => options?.onUpdate?.(job);
            return done.promise;
          },
        );
        function SelectedWhisper() {
          const { whisper } = useModels();
          return (
            <output aria-label="Selected Whisper">{whisper.variant}</output>
          );
        }
        rtlRender(
          <ModelsProvider>
            <HomeScreen />
            <SelectedWhisper />
          </ModelsProvider>,
        );
        if (sawPartialFast) {
          expect(await screen.findByText("25 MB of 435 MB")).toBeVisible();
          act(() => progress(aligner));
        }
        expect(await screen.findByText(detail)).toBeVisible();
        expect(screen.getByLabelText("Selected Whisper")).toHaveTextContent(
          "large-v3-turbo",
        );
        if (total === null) {
          expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
        } else {
          expect(screen.getByRole("progressbar")).toBeVisible();
        }
      },
    );

    it("keeps the needed card unchanged in the desktop app", async () => {
      tauri.on = true;
      const models = modelsApi({
        status: modelStatus(registryRows(), { ready: false }),
      });
      rtlRender(
        <ModelsContext.Provider value={models}>
          <HomeScreen />
        </ModelsContext.Provider>,
      );
      expect(
        await screen.findByRole("button", { name: "Get ready" }),
      ).toBeInTheDocument();
      expect(screen.getByText("Get ShareCut ready")).toBeInTheDocument();
      expect(screen.queryByText(/audio tools are missing/i)).toBeNull();
      expect(screen.queryByText(/Download ShareCut Studio again/)).toBeNull();
    });

    it("offers the bundle, starts the download and remembers Not now", async () => {
      const user = userEvent.setup();
      const models = modelsApi({
        status: modelStatus(registryRows(), { ready: false }),
      });
      rtlRender(
        <ModelsContext.Provider value={models}>
          <HomeScreen />
        </ModelsContext.Provider>,
      );
      await user.click(
        await screen.findByRole("button", { name: "Get ready" }),
      );
      expect(models.download).toHaveBeenCalledWith([
        "whisper",
        "rnnoise",
        "word-aligner",
        "speaker-ecapa",
      ]);
      await user.click(
        screen.getByRole("button", { name: "More about setup" }),
      );
      await user.click(
        await screen.findByRole("menuitem", { name: "Not now" }),
      );
      expect(screen.queryByText("Get ShareCut ready")).not.toBeInTheDocument();
      expect(window.sessionStorage.getItem(SETUP_DISMISSED_KEY)).toBe("1");
    });

    it("keeps a failed or running download visible after Not now", async () => {
      window.sessionStorage.setItem(SETUP_DISMISSED_KEY, "1");
      const failed = modelsApi({
        status: modelStatus(registryRows(), { ready: false }),
        failures: { "whisper/large-v3-turbo": { kind: "network", plain: "x" } },
      });
      const { unmount } = rtlRender(
        <ModelsContext.Provider value={failed}>
          <HomeScreen />
        </ModelsContext.Provider>,
      );
      expect(
        await screen.findByText("The download didn't finish."),
      ).toBeInTheDocument();
      unmount();
      const base = modelsApi({
        status: modelStatus(registryRows(), { ready: false }),
      });
      const running = {
        ...base,
        models: (base.models ?? []).map((m) =>
          m.id === "whisper"
            ? {
                ...m,
                state: { kind: "downloading" as const, bytes: 1, total: 2 },
              }
            : m,
        ),
      };
      running.downloads = running.models;
      rtlRender(
        <ModelsContext.Provider value={running}>
          <HomeScreen />
        </ModelsContext.Provider>,
      );
      expect(
        await screen.findByText("Getting ShareCut ready"),
      ).toBeInTheDocument();
    });

    it("re-reads the status on Try again after the check gave up, without a download", async () => {
      vi.useFakeTimers({ shouldAdvanceTime: true });
      try {
        const models = {
          ...modelsApi({ status: modelStatus(registryRows()) }),
          models: null,
        };
        rtlRender(
          <ModelsContext.Provider value={models}>
            <HomeScreen />
          </ModelsContext.Provider>,
        );
        await act(() => vi.advanceTimersByTimeAsync(8100));
        await userEvent
          .setup({ advanceTimers: vi.advanceTimersByTime })
          .click(await screen.findByRole("button", { name: "Try again" }));
        expect(models.refresh).toHaveBeenCalledTimes(1);
        expect(models.download).not.toHaveBeenCalled();
      } finally {
        restoreRealTimers();
      }
    });

    describe("the line that brings the Setup card back", () => {
      const waiting = (path = EP, name = "Rosa and Maya") =>
        recent({
          path,
          name,
          stage: "prepare",
          chip: { text: "Waiting for setup", state: "needs-you" },
        });
      const LINE = /episodes? (is|are) waiting for setup\./;
      const needed = () =>
        modelsApi({ status: modelStatus(registryRows(), { ready: false }) });
      const checking = () => ({
        ...modelsApi({ status: modelStatus(registryRows()) }),
        models: null,
      });
      const mount = (models: ReturnType<typeof modelsApi>) =>
        rtlRender(
          <ModelsContext.Provider value={models}>
            <HomeScreen />
          </ModelsContext.Provider>,
        );

      beforeEach(() => {
        window.sessionStorage.setItem(SETUP_DISMISSED_KEY, "1");
        list.mockResolvedValue([waiting()]);
      });

      it("says one episode waits and offers Show setup after Not now", async () => {
        mount(needed());
        expect(
          await screen.findByText("1 episode is waiting for setup."),
        ).toBeVisible();
        expect(
          screen.getByRole("button", { name: "Show setup" }),
        ).toHaveAccessibleDescription("1 episode is waiting for setup.");
        expect(screen.queryByText("Get ShareCut ready")).toBeNull();
      });

      it("counts every waiting episode", async () => {
        list.mockResolvedValue([
          waiting("/ws/a/episode.sharecut", "A"),
          waiting("/ws/b/episode.sharecut", "B"),
          recent(),
        ]);
        mount(needed());
        expect(
          await screen.findByText("2 episodes are waiting for setup."),
        ).toBeVisible();
      });

      it("shows no line when no episode waits or the card is showing", async () => {
        list.mockResolvedValue([recent()]);
        const { unmount } = mount(needed());
        await screen.findByRole("list", { name: "Recent episodes" });
        expect(screen.queryByText(LINE)).toBeNull();
        unmount();
        window.sessionStorage.clear();
        list.mockResolvedValue([waiting()]);
        mount(needed());
        expect(
          await screen.findByRole("button", { name: "Get ready" }),
        ).toBeVisible();
        expect(screen.queryByText(LINE)).toBeNull();
      });

      it("keeps the card and no line for a failed download", async () => {
        mount(
          modelsApi({
            status: modelStatus(registryRows(), { ready: false }),
            failures: {
              "whisper/large-v3-turbo": { kind: "network", plain: "x" },
            },
          }),
        );
        expect(
          await screen.findByText("The download didn't finish."),
        ).toBeVisible();
        expect(screen.queryByText(LINE)).toBeNull();
      });

      it("keeps the card and no line while a download runs", async () => {
        const base = needed();
        const running = {
          ...base,
          models: (base.models ?? []).map((m) =>
            m.id === "whisper"
              ? {
                  ...m,
                  state: { kind: "downloading" as const, bytes: 1, total: 2 },
                }
              : m,
          ),
        };
        running.downloads = running.models;
        mount(running);
        expect(await screen.findByText("Getting ShareCut ready")).toBeVisible();
        expect(screen.queryByText(LINE)).toBeNull();
      });

      it("shows the line when the status read failed, and reopens Try again", async () => {
        const user = userEvent.setup();
        mount({ ...checking(), loadError: "Offline." });
        await user.click(
          await screen.findByRole("button", { name: "Show setup" }),
        );
        const retry = await screen.findByRole("button", { name: "Try again" });
        await waitFor(() => expect(retry).toHaveFocus());
        expect(screen.queryByText(LINE)).toBeNull();
      });

      it("shows nothing while the read is checking, then the line at 8 s", async () => {
        vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
        try {
          mount(checking());
          await act(async () => vi.advanceTimersByTimeAsync(7900));
          expect(
            screen.getByRole("list", { name: "Recent episodes" }),
          ).toBeVisible();
          expect(screen.queryByText(LINE)).toBeNull();
          await act(async () => vi.advanceTimersByTimeAsync(100));
          expect(
            screen.getByText("1 episode is waiting for setup."),
          ).toBeVisible();
        } finally {
          restoreRealTimers();
        }
      });

      it("times the 8 s from the read, not from when the episodes arrive", async () => {
        vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
        try {
          const late = deferred<RecentProject[]>();
          list.mockReturnValue(late.promise);
          mount(checking());
          await act(async () => vi.advanceTimersByTimeAsync(6000));
          await act(async () => late.resolve([waiting()]));
          await act(async () => vi.advanceTimersByTimeAsync(1900));
          expect(
            screen.getByRole("list", { name: "Recent episodes" }),
          ).toBeVisible();
          expect(screen.queryByText(LINE)).toBeNull();
          await act(async () => vi.advanceTimersByTimeAsync(100));
          expect(
            screen.getByText("1 episode is waiting for setup."),
          ).toBeVisible();
        } finally {
          restoreRealTimers();
        }
      });

      it("drops the line when a slow read returns ready", async () => {
        vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
        try {
          const view = mount(checking());
          await act(async () => vi.advanceTimersByTimeAsync(8100));
          expect(
            screen.getByText("1 episode is waiting for setup."),
          ).toBeVisible();
          view.rerender(
            <ModelsContext.Provider
              value={modelsApi({
                status: modelStatus(registryRows(), { ready: true }),
              })}
            >
              <HomeScreen />
            </ModelsContext.Provider>,
          );
          expect(screen.queryByText(LINE)).toBeNull();
        } finally {
          restoreRealTimers();
        }
      });

      it("brings the card back with its Get ready focused, clears the flag, and loops", async () => {
        const user = userEvent.setup();
        mount(needed());
        await user.click(
          await screen.findByRole("button", { name: "Show setup" }),
        );
        const getReady = await screen.findByRole("button", {
          name: "Get ready",
        });
        await waitFor(() => expect(getReady).toHaveFocus());
        expect(window.sessionStorage.getItem(SETUP_DISMISSED_KEY)).toBeNull();
        expect(screen.queryByText(LINE)).toBeNull();
        await user.click(
          screen.getByRole("button", { name: "More about setup" }),
        );
        await user.click(
          await screen.findByRole("menuitem", { name: "Not now" }),
        );
        const again = await screen.findByRole("button", { name: "Show setup" });
        await waitFor(() => expect(again).toHaveFocus());
        expect(window.sessionStorage.getItem(SETUP_DISMISSED_KEY)).toBe("1");
        await user.click(again);
        await waitFor(() =>
          expect(
            screen.getByRole("button", { name: "Get ready" }),
          ).toHaveFocus(),
        );
      });

      it("focuses the first episode when Not now leaves no line", async () => {
        window.sessionStorage.clear();
        list.mockResolvedValue([recent()]);
        const user = userEvent.setup();
        mount(needed());
        await user.click(
          await screen.findByRole("button", { name: "More about setup" }),
        );
        await user.click(
          await screen.findByRole("menuitem", { name: "Not now" }),
        );
        await waitFor(() =>
          expect(
            screen.getByRole("button", { name: /Rosa and Maya/ }),
          ).toHaveFocus(),
        );
      });

      it("keeps the line across a remount while the tab remembers Not now", async () => {
        const first = mount(needed());
        await screen.findByRole("button", { name: "Show setup" });
        first.unmount();
        mount(needed());
        expect(
          await screen.findByRole("button", { name: "Show setup" }),
        ).toBeVisible();
      });

      it("moves focus to the first episode when the chip clears under the focused line", async () => {
        vi.useFakeTimers({ toFake: ["setTimeout", "clearTimeout"] });
        try {
          mount(needed());
          await act(async () => vi.advanceTimersByTimeAsync(0));
          const line = screen.getByRole("button", { name: "Show setup" });
          line.focus();
          list.mockResolvedValue([recent()]);
          await act(async () => vi.advanceTimersByTimeAsync(5000));
          expect(screen.queryByText(LINE)).toBeNull();
          expect(
            screen.getByRole("button", { name: /Rosa and Maya/ }),
          ).toHaveFocus();
        } finally {
          restoreRealTimers();
        }
      });
    });

    describe("on a device that cannot have audio tools", () => {
      const sentence = UNSUPPORTED_SENTENCE;
      const unsupported = () => modelsApi({ status: UNSUPPORTED_STATUS });

      it("says so on the card with no download, even after Not now", async () => {
        window.sessionStorage.setItem(SETUP_DISMISSED_KEY, "1");
        const models = unsupported();
        rtlRender(
          <ModelsContext.Provider value={models}>
            <HomeScreen />
          </ModelsContext.Provider>,
        );
        expect(await screen.findByText(sentence)).toBeInTheDocument();
        expect(
          screen.queryByRole("button", {
            name: /^(Get|Try again|Check again|Update)/,
          }),
        ).not.toBeInTheDocument();
        expect(screen.queryByRole("progressbar")).not.toBeInTheDocument();
        expect(
          screen.queryByText(/audio tools are missing/i),
        ).not.toBeInTheDocument();
        expect(
          screen.queryByText(/download it again/i),
        ).not.toBeInTheDocument();
        expect(models.download).not.toHaveBeenCalled();
      });

      it("Import and Record give the same sentence instead of starting an episode", async () => {
        const user = userEvent.setup();
        pickFiles.mockResolvedValue([new File(["x"], "Rosa.wav")]);
        rtlRender(
          <ModelsContext.Provider value={unsupported()}>
            <HomeScreen />
          </ModelsContext.Provider>,
        );
        await user.click(
          await screen.findByRole("button", { name: /^Import audio/ }),
        );
        expect(
          await screen.findByText(sentence, {
            selector: "[role=status], [role=alert], p, div",
          }),
        ).toBeInTheDocument();
        await user.click(screen.getByRole("button", { name: /^Record/ }));
        expect(create).not.toHaveBeenCalled();
        expect(assign).not.toHaveBeenCalled();
      });
    });

    describe("with no audio tools", () => {
      const wrongVersion: VersionProblem = {
        kind: "unsupported",
        found: { ffmpeg: "8.0.1", ffprobe: null },
        needed: "9.0.2",
      };
      const noTools = (versionProblem: VersionProblem | null = null) =>
        modelsApi({
          status: modelStatus(
            registryRows().map((r) => ({ ...r, state: "installed" as const })),
            {
              ready: false,
              tools: {
                ffmpeg: {
                  state: "missing",
                  source: "not found",
                  hint: "Cannot run 'ffprobe' ... set PODCAST_MCP_FFMPEG",
                  version_problem: versionProblem,
                },
              },
            },
          ),
        });

      it("shows the card with no download, even after Not now, and never the raw hint", async () => {
        window.sessionStorage.setItem(SETUP_DISMISSED_KEY, "1");
        const models = noTools();
        rtlRender(
          <ModelsContext.Provider value={models}>
            <HomeScreen />
          </ModelsContext.Provider>,
        );
        expect(
          await screen.findByText("Audio tools are missing."),
        ).toBeInTheDocument();
        expect(
          screen.queryByRole("button", { name: "Get ready" }),
        ).not.toBeInTheDocument();
        expect(document.body).not.toHaveTextContent("PODCAST_MCP_FFMPEG");
        expect(
          screen.getByRole("link", { name: "Setup guide for the audio tools" }),
        ).toBeInTheDocument();
        await userEvent.click(
          screen.getByRole("button", { name: "Check again" }),
        );
        expect(models.refresh).toHaveBeenCalled();
        expect(models.download).not.toHaveBeenCalled();
      });

      it("names the wrong FFmpeg version instead of saying to reinstall", async () => {
        window.sessionStorage.setItem(SETUP_DISMISSED_KEY, "1");
        const models = noTools(wrongVersion);
        rtlRender(
          <ModelsContext.Provider value={models}>
            <HomeScreen />
          </ModelsContext.Provider>,
        );
        expect(
          await screen.findByText(
            "This computer has FFmpeg 8.0.1, but ShareCut needs 9.0.2 or a later 9.x.",
          ),
        ).toBeInTheDocument();
        expect(
          screen.queryByText("Reinstall ShareCut Studio to restore them."),
        ).not.toBeInTheDocument();
        expect(document.body).not.toHaveTextContent("PODCAST_MCP_FFMPEG");
        expect(
          screen.getByRole("link", { name: "Setup guide for the audio tools" }),
        ).toBeInTheDocument();
      });

      it("says plainly to download the app again, with no link, in the desktop app", async () => {
        tauri.on = true;
        window.sessionStorage.setItem(SETUP_DISMISSED_KEY, "1");
        const models = noTools();
        rtlRender(
          <ModelsContext.Provider value={models}>
            <HomeScreen />
          </ModelsContext.Provider>,
        );
        expect(
          await screen.findByText("ShareCut's audio tools are missing."),
        ).toBeInTheDocument();
        expect(
          screen.getByText(
            /Download ShareCut Studio again from where you got it/,
          ),
        ).toBeVisible();
        expect(screen.queryByText("Audio tools are missing.")).toBeNull();
        expect(screen.queryByRole("link")).toBeNull();
        expect(document.body).not.toHaveTextContent("PODCAST_MCP_FFMPEG");
        await userEvent.click(
          screen.getByRole("button", { name: "Check again" }),
        );
        expect(models.refresh).toHaveBeenCalled();
      });

      it("keeps the reinstall line and no link on an iPhone shell", async () => {
        tauri.on = true;
        const models = { ...noTools(), onPhone: true };
        rtlRender(
          <ModelsContext.Provider value={models}>
            <HomeScreen />
          </ModelsContext.Provider>,
        );
        expect(
          await screen.findByText("Audio tools are missing."),
        ).toBeInTheDocument();
        expect(
          screen.getByText("Reinstall ShareCut Studio to restore them."),
        ).toBeVisible();
        expect(
          screen.queryByRole("link", {
            name: "Setup guide for the audio tools",
          }),
        ).toBeNull();
      });

      it("Import and Record say why instead of starting an empty episode", async () => {
        const user = userEvent.setup();
        pickFiles.mockResolvedValue([new File(["x"], "Rosa.wav")]);
        rtlRender(
          <ModelsContext.Provider value={noTools()}>
            <HomeScreen />
          </ModelsContext.Provider>,
        );
        await user.click(
          await screen.findByRole("button", { name: /^Import audio/ }),
        );
        expect(
          await screen.findByText(/Audio tools are missing, so/),
        ).toBeInTheDocument();
        await user.click(screen.getByRole("button", { name: /^Record/ }));
        expect(pickFiles).not.toHaveBeenCalled();
        expect(create).not.toHaveBeenCalled();
        expect(assign).not.toHaveBeenCalled();
      });

      it.each(["Import audio", "Record"])(
        "%s names the incompatible version in a browser",
        async (action) => {
          const user = userEvent.setup();
          rtlRender(
            <ModelsContext.Provider value={noTools(wrongVersion)}>
              <HomeScreen />
            </ModelsContext.Provider>,
          );
          await user.click(
            await screen.findByRole("button", {
              name: new RegExp(`^${action}`),
            }),
          );
          expect(await screen.findByRole("alert")).toHaveTextContent(
            "This computer has FFmpeg 8.0.1, but ShareCut needs 9.0.2 or a later 9.x.",
          );
          expect(pickFiles).not.toHaveBeenCalled();
          expect(create).not.toHaveBeenCalled();
        },
      );

      it("points Import to Check again in the desktop app", async () => {
        tauri.on = true;
        const user = userEvent.setup();
        rtlRender(
          <ModelsContext.Provider value={noTools(wrongVersion)}>
            <HomeScreen />
          </ModelsContext.Provider>,
        );
        await user.click(
          await screen.findByRole("button", { name: /^Import audio/ }),
        );
        expect(
          await screen.findByText(
            "Audio tools are missing, so an episode can't start yet. Use Check again in Get ShareCut ready, then try again.",
          ),
        ).toBeInTheDocument();
        expect(create).not.toHaveBeenCalled();
      });

      it.each(["Import audio", "Record"])(
        "%s names the incompatible app build version on an iPhone",
        async (action) => {
          tauri.on = true;
          const user = userEvent.setup();
          const models = { ...noTools(wrongVersion), onPhone: true };
          rtlRender(
            <ModelsContext.Provider value={models}>
              <HomeScreen />
            </ModelsContext.Provider>,
          );
          await user.click(
            await screen.findByRole("button", {
              name: new RegExp(`^${action}`),
            }),
          );
          const alert = await screen.findByRole("alert");
          expect(alert).toHaveTextContent(
            "This app build has FFmpeg 8.0.1, but ShareCut needs 9.0.2 or a later 9.x.",
          );
          expect(alert).not.toHaveTextContent(/computer/);
          expect(create).not.toHaveBeenCalled();
        },
      );

      it("keeps the existing Import refusal on an iPhone without a version problem", async () => {
        tauri.on = true;
        const user = userEvent.setup();
        const models = { ...noTools(), onPhone: true };
        rtlRender(
          <ModelsContext.Provider value={models}>
            <HomeScreen />
          </ModelsContext.Provider>,
        );
        await user.click(
          await screen.findByRole("button", { name: /^Import audio/ }),
        );
        expect(await screen.findByRole("alert")).toHaveTextContent(
          "Audio tools are missing, so an episode can't start yet. Set them up above, then try again.",
        );
        expect(create).not.toHaveBeenCalled();
      });
    });

    it("stays away after it was dismissed, and when models are ready", async () => {
      window.sessionStorage.setItem(SETUP_DISMISSED_KEY, "1");
      const { unmount } = render(<HomeScreen />, false);
      await screen.findByRole("list", { name: "Recent episodes" });
      expect(screen.queryByText("Get ShareCut ready")).not.toBeInTheDocument();
      unmount();
      window.sessionStorage.clear();
      render(<HomeScreen />, true);
      await screen.findByRole("list", { name: "Recent episodes" });
      expect(screen.queryByText("Get ShareCut ready")).not.toBeInTheDocument();
    });
  });

  describe("the card menu", () => {
    async function openMenu(user: ReturnType<typeof userEvent.setup>) {
      const card = await screen.findByRole("button", { name: /Rosa/ });
      await user.pointer({ keys: "[MouseRight]", target: card });
      return screen.findByRole("menu", { name: /actions/ });
    }

    it("opens on right-click with Open, Reveal in folder, Duplicate and Remove from list", async () => {
      const user = userEvent.setup();
      render(<HomeScreen />);
      const menu = await openMenu(user);
      expect(
        within(menu)
          .getAllByRole("menuitem")
          .map((item) => item.textContent),
      ).toEqual(["Open", "Reveal in folder", "Duplicate", "Remove from list"]);
    });

    it("opens the episode from the menu", async () => {
      const user = userEvent.setup();
      open.mockResolvedValue({ project_path: EP, name: "rosa" });
      render(<HomeScreen />);
      await user.click(
        within(await openMenu(user)).getByRole("menuitem", { name: "Open" }),
      );
      await waitFor(() => expect(open).toHaveBeenCalledWith(EP, undefined));
    });

    it("reveals the folder and says so when this computer cannot", async () => {
      const user = userEvent.setup();
      reveal.mockResolvedValueOnce(undefined);
      render(<HomeScreen />);
      await user.click(
        within(await openMenu(user)).getByRole("menuitem", {
          name: "Reveal in folder",
        }),
      );
      expect(reveal).toHaveBeenCalledWith(EP);
      reveal.mockRejectedValueOnce(
        new ApiError("no file manager", "reveal_unavailable", 409),
      );
      await user.click(
        within(await openMenu(user)).getByRole("menuitem", {
          name: "Reveal in folder",
        }),
      );
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "This computer couldn't open its file manager.",
      );
    });

    it("says the folder moved when reveal or duplicate finds no episode", async () => {
      const user = userEvent.setup();
      reveal.mockRejectedValueOnce(
        new ApiError("gone", "project_file_missing", 404),
      );
      duplicate.mockRejectedValueOnce(
        new ApiError("gone", "project_file_missing", 404),
      );
      render(<HomeScreen />);
      for (const name of ["Reveal in folder", "Duplicate"]) {
        await user.click(
          within(await openMenu(user)).getByRole("menuitem", { name }),
        );
        expect(await screen.findByRole("alert")).toHaveTextContent(
          "That episode's folder has moved.",
        );
      }
    });

    it("shows Find after a failed reveal, once the list flags the folder as moved", async () => {
      const user = userEvent.setup();
      reveal.mockRejectedValueOnce(
        new ApiError("gone", "project_not_found", 404),
      );
      list
        .mockResolvedValueOnce([recent()])
        .mockResolvedValue([recent({ folder_missing: true })]);
      render(<HomeScreen />);
      await user.click(
        within(await openMenu(user)).getByRole("menuitem", {
          name: "Reveal in folder",
        }),
      );
      expect(await screen.findByRole("button", { name: /Find/ })).toBeVisible();
      expect(list).toHaveBeenCalledTimes(2);
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Use Find… on its card to choose the new folder",
      );
    });

    it("shows Find after a failed duplicate, once the list flags the folder as moved", async () => {
      const user = userEvent.setup();
      duplicate.mockRejectedValueOnce(
        new ApiError("gone", "project_not_found", 404),
      );
      list
        .mockResolvedValueOnce([recent()])
        .mockResolvedValue([recent({ folder_missing: true })]);
      render(<HomeScreen />);
      await user.click(
        within(await openMenu(user)).getByRole("menuitem", {
          name: "Duplicate",
        }),
      );
      expect(await screen.findByRole("button", { name: /Find/ })).toBeVisible();
      expect(list).toHaveBeenCalledTimes(2);
      expect(screen.getByRole("alert")).toHaveTextContent(
        "Use Find… on its card to choose the new folder",
      );
    });

    it("keeps Try again for a copy that failed for another reason", async () => {
      const user = userEvent.setup();
      duplicate.mockRejectedValueOnce(
        new ApiError("disk", "project_duplicate_failed", 400),
      );
      render(<HomeScreen />);
      await user.click(
        within(await openMenu(user)).getByRole("menuitem", {
          name: "Duplicate",
        }),
      );
      expect(await screen.findByRole("alert")).toHaveTextContent(
        "That episode didn't copy. Try again.",
      );
      expect(list).toHaveBeenCalledTimes(1);
    });

    it("duplicates the episode and reads the list again", async () => {
      const user = userEvent.setup();
      duplicate.mockResolvedValue({
        project_path: "/ws/rosa-copy/episode.sharecut",
        name: "Rosa and Maya copy",
      });
      render(<HomeScreen />);
      await user.click(
        within(await openMenu(user)).getByRole("menuitem", {
          name: "Duplicate",
        }),
      );
      await waitFor(() => expect(duplicate).toHaveBeenCalledWith(EP));
      await waitFor(() => expect(list).toHaveBeenCalledTimes(2));
      expect(assign).not.toHaveBeenCalled();
    });

    it("removes the card from the list without touching the episode", async () => {
      writeLastStage(EP, "deliver");
      writeDeliverOutput(EP, "chapters");
      const user = userEvent.setup();
      render(<HomeScreen />);
      await user.click(
        within(await openMenu(user)).getByRole("menuitem", {
          name: "Remove from list",
        }),
      );
      expect(forget).toHaveBeenCalledWith(EP);
      expect(
        await screen.findByText("Your episodes will appear here."),
      ).toBeInTheDocument();
      expect(readLastStage(EP)).toBeNull();
      expect(readDeliverOutput(EP)).toBeNull();
      expect(open).not.toHaveBeenCalled();
    });

    it("restores a recent card from the server after removal fails", async () => {
      writeLastStage(EP, "deliver");
      writeDeliverOutput(EP, "feed");
      const user = userEvent.setup();
      const removal = deferred<void>();
      const refreshed = deferred<RecentProject[]>();
      forget.mockReturnValueOnce(removal.promise);
      list
        .mockResolvedValueOnce([recent()])
        .mockReturnValueOnce(refreshed.promise);
      render(<HomeScreen />);

      await user.click(
        within(await openMenu(user)).getByRole("menuitem", {
          name: "Remove from list",
        }),
      );
      expect(forget).toHaveBeenCalledExactlyOnceWith(EP);
      expect(
        screen.queryByRole("button", { name: /Rosa/ }),
      ).not.toBeInTheDocument();
      expect(list).toHaveBeenCalledTimes(1);

      await act(async () =>
        removal.reject(new Error("Recent list is unavailable")),
      );
      expect(
        screen.getByText("That episode is still listed. Try again."),
      ).toBeInTheDocument();
      expect(list).toHaveBeenCalledTimes(2);
      expect(
        screen.queryByRole("button", { name: /Rosa/ }),
      ).not.toBeInTheDocument();

      await act(async () =>
        refreshed.resolve([recent({ name: "Rosa updated on the server" })]),
      );
      expect(
        await screen.findByRole("button", {
          name: /Rosa updated on the server/,
        }),
      ).toBeInTheDocument();
      expect(open).not.toHaveBeenCalled();
      expect(readLastStage(EP)).toBe("deliver");
      expect(readDeliverOutput(EP)).toBe("feed");
    });
  });

  describe("the Home keys", () => {
    it("runs Import on Mod+I and Record on R", async () => {
      const user = userEvent.setup();
      pickFiles.mockResolvedValue([]);
      create.mockResolvedValue({ project_path: EP, name: "Untitled" });
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      await user.keyboard("{Control>}i{/Control}");
      await waitFor(() => expect(pickFiles).toHaveBeenCalledOnce());
      await user.keyboard("r");
      await waitFor(() => expect(create).toHaveBeenCalledOnce());
    });

    it("opens Open other on Mod+O and Help on ?", async () => {
      const user = userEvent.setup();
      pick.mockResolvedValue({ cancelled: true });
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      await user.keyboard("{Control>}o{/Control}");
      await waitFor(() => expect(pick).toHaveBeenCalledOnce());
      await user.keyboard("?");
      expect(
        await screen.findByRole("dialog", { name: "Commands and shortcuts" }),
      ).toBeInTheDocument();
    });

    it("leaves the keys to a field", async () => {
      const user = userEvent.setup();
      vi.stubGlobal("location", {
        href: "http://127.0.0.1:8765/?home=1&openOther=1",
        search: "?home=1&openOther=1",
        assign,
      });
      render(<HomeScreen />);
      const field = await screen.findByRole("textbox", {
        name: "Folder of the episode",
      });
      await user.click(field);
      await user.keyboard("r?");
      expect(field).toHaveValue("r?");
      expect(create).not.toHaveBeenCalled();
    });
  });

  describe("the Add to Home Screen card", () => {
    beforeEach(() => {
      for (const [key, value] of Object.entries({
        standalone: false,
        maxTouchPoints: 5,
      }))
        Object.defineProperty(navigator, key, {
          value,
          configurable: true,
        });
      vi.stubGlobal(
        "matchMedia",
        (query: string) =>
          ({
            media: query,
            matches: query === "(display-mode: browser)",
            addEventListener: () => {},
            removeEventListener: () => {},
          }) as unknown as MediaQueryList,
      );
      _resetHomeVisitCountForTests();
    });

    it("stays away on the first visit and shows on the second", async () => {
      const first = render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      expect(
        screen.queryByRole("heading", {
          name: "For full screen, tap Share, then Add to Home Screen.",
        }),
      ).toBeNull();
      first.unmount();
      _resetHomeVisitCountForTests();
      render(<HomeScreen />);
      expect(
        await screen.findByRole("heading", {
          name: "For full screen, tap Share, then Add to Home Screen.",
        }),
      ).toBeInTheDocument();
    });

    it("is dismissed for this device with its close button", async () => {
      const user = userEvent.setup();
      window.localStorage.setItem(HOME_VISITS_KEY, "3");
      render(<HomeScreen />);
      await user.click(
        await screen.findByRole("button", {
          name: "Dismiss: Add to Home Screen hint",
        }),
      );
      expect(
        screen.queryByRole("heading", {
          name: "For full screen, tap Share, then Add to Home Screen.",
        }),
      ).toBeNull();
      expect(window.localStorage.getItem(HOME_SCREEN_HINT_DISMISSED_KEY)).toBe(
        "1",
      );
    });
  });

  describe("command palette on Home", () => {
    it("lists the Home gestures on a touch screen when opened with ?", async () => {
      stubMatchMedia(true);
      try {
        const user = userEvent.setup();
        render(<HomeScreen />);
        await screen.findByRole("list", { name: "Recent episodes" });
        await user.keyboard("?");
        const palette = await screen.findByRole("dialog", {
          name: "Commands and shortcuts",
        });
        const group = within(palette).getByRole("group", { name: "Gestures" });
        expect(within(group).getAllByRole("listitem")[0]).toHaveTextContent(
          "Hold a project: Open its menu",
        );
      } finally {
        vi.unstubAllGlobals();
      }
    });

    it("lists the Home gestures on a touch screen when opened from the Help row", async () => {
      stubMatchMedia(true);
      try {
        const user = userEvent.setup();
        render(<HomeScreen />);
        await screen.findByRole("list", { name: "Recent episodes" });
        await chooseAppMenuRow(user, "Help");
        await user.click(
          await screen.findByRole("button", { name: "Commands and shortcuts" }),
        );
        const palette = await screen.findByRole("dialog", {
          name: "Commands and shortcuts",
        });
        expect(
          within(
            within(palette).getByRole("group", { name: "Gestures" }),
          ).getAllByRole("listitem")[0],
        ).toHaveTextContent("Hold a project: Open its menu");
      } finally {
        vi.unstubAllGlobals();
      }
    });

    it("opens on ? with the Help group first and only the commands that fit Home", async () => {
      const user = userEvent.setup();
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      await user.keyboard("?");
      const palette = await screen.findByRole("dialog", {
        name: "Commands and shortcuts",
      });
      const options = within(palette)
        .getAllByRole("option")
        .map((option) => option.textContent ?? "");
      expect(options[0]).toContain("Report a problem");
      expect(options.some((text) => text.includes("Guides"))).toBe(true);
      expect(options.some((text) => text.includes("Gestures"))).toBe(false);
      expect(
        within(palette).queryByRole("group", { name: "Gestures" }),
      ).toBeNull();
      expect(options.some((text) => text.includes("Manage models"))).toBe(true);
      expect(options.some((text) => text.includes("Connect agent"))).toBe(true);
      expect(options.some((text) => text.includes("Play / pause"))).toBe(false);
      expect(options.some((text) => text.includes("Go to Edit"))).toBe(false);
      expect(
        within(palette).getByRole("combobox", { name: "Search commands" }),
      ).not.toHaveAttribute("aria-activedescendant");
    });

    it("does not run Report a problem when Enter follows ? on Home", async () => {
      const user = userEvent.setup();
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      await user.keyboard("?");
      await screen.findByRole("dialog", { name: "Commands and shortcuts" });
      await user.click(
        screen.getByRole("combobox", { name: "Search commands" }),
      );
      await user.keyboard("{Enter}");
      await new Promise((resolve) => setTimeout(resolve, 50));
      expect(screen.queryByRole("dialog", { name: REPORT_TITLE })).toBeNull();
      expect(
        screen.getByRole("dialog", { name: "Commands and shortcuts" }),
      ).toBeInTheDocument();
    });

    it("publishes the shell, so a dialog on Home rises as a sheet on a phone", async () => {
      vi.stubGlobal(
        "matchMedia",
        (query: string) =>
          ({
            media: query,
            matches: query === PHONE_MQ || query === TABLET_MQ,
            addEventListener: () => {},
            removeEventListener: () => {},
          }) as unknown as MediaQueryList,
      );
      try {
        const user = userEvent.setup();
        const { unmount } = render(<HomeScreen />);
        await screen.findByRole("list", { name: "Recent episodes" });
        expect(document.documentElement.dataset.shell).toBe("phone");
        expect(document.documentElement.dataset.surface).toBe("home");
        await chooseAppMenuRow(user, "Help");
        const sheet = await screen.findByRole("dialog", { name: "Help" });
        expect(sheet).toHaveAttribute("aria-modal", "true");
        expect(sheet).toHaveClass("command-palette-root");
        expect(sheet.querySelector(".help-sheet-panel")).not.toBeNull();
        unmount();
        expect(document.documentElement.dataset.shell).toBeUndefined();
        expect(document.documentElement.dataset.surface).toBeUndefined();
      } finally {
        vi.unstubAllGlobals();
      }
    });

    it("has no Help or More button: the wordmark is the app menu", async () => {
      const user = userEvent.setup();
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      expect(screen.queryByRole("button", { name: /^Help/ })).toBeNull();
      expect(screen.queryByRole("button", { name: "More" })).toBeNull();
      await user.click(
        screen.getByRole("button", { name: "ShareCut app menu" }),
      );
      expect(
        within(screen.getByRole("menu", { name: "App menu" }))
          .getAllByRole("menuitem")
          .map((row) => row.textContent),
      ).toEqual(["Settings", "Connect agent", "Help"]);
    });

    it("opens Settings from the app menu's Settings row and Connect agent from its row", async () => {
      const user = userEvent.setup();
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      await chooseAppMenuRow(user, "Settings");
      expect(useDawStore.getState().chrome.settingsSheetOpen).toBe(true);
      expect(useDawStore.getState().chrome.modelsSheetOpen).toBe(false);
      useDawStore.getState().setSettingsSheetOpen(false);
      await chooseAppMenuRow(user, "Connect agent");
      expect(useDawStore.getState().chrome.hostMcpDialogOpen).toBe(true);
      useDawStore.getState().setHostMcpDialogOpen(false);
    });

    it("opens the Help popover under the app menu with four rows and restores focus on close", async () => {
      const user = userEvent.setup();
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      await chooseAppMenuRow(user, "Help");
      const sheet = await screen.findByRole("dialog", { name: "Help" });
      expect(sheet).toHaveAttribute("aria-modal", "false");
      expect(
        within(within(sheet).getByRole("list", { name: "Help" }))
          .getAllByRole("button")
          .map((button) => button.textContent),
      ).toEqual([
        "Commands and shortcuts",
        "Report a problem",
        "Reports",
        "Guides",
      ]);
      await user.keyboard("{Escape}");
      expect(screen.queryByRole("dialog", { name: "Help" })).toBeNull();
      expect(
        screen.getByRole("button", { name: "ShareCut app menu" }),
      ).toHaveFocus();
    });

    it("names the app menu button for what it opens", async () => {
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      expect(
        screen.getByRole("button", { name: "ShareCut app menu" }),
      ).toHaveAttribute("aria-haspopup");
    });

    it("lines the Help popover's left edge up with the app menu button", async () => {
      const user = userEvent.setup();
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      const trigger = screen.getByRole("button", { name: "ShareCut app menu" });
      vi.spyOn(trigger, "getBoundingClientRect").mockReturnValue({
        x: 120,
        y: 16,
        left: 120,
        top: 16,
        right: 331,
        bottom: 48,
        width: 211,
        height: 32,
        toJSON: () => ({}),
      });
      await chooseAppMenuRow(user, "Help");
      const sheet = await screen.findByRole("dialog", { name: "Help" });
      expect(sheet).toHaveAttribute("aria-modal", "false");
      await waitFor(() =>
        expect(sheet.closest<HTMLElement>(".help-sheet-panel")).toHaveStyle({
          left: "120px",
        }),
      );
    });

    it("focuses the first Help row when it opens from the app menu", async () => {
      const user = userEvent.setup();
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      await chooseAppMenuRow(user, "Help");
      await screen.findByRole("dialog", { name: "Help" });
      await waitFor(() =>
        expect(
          screen.getByRole("button", { name: "Commands and shortcuts" }),
        ).toHaveFocus(),
      );
    });

    it("falls back to a modal sheet when the app menu button is not there", async () => {
      const user = userEvent.setup();
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      screen
        .getByRole("button", { name: "ShareCut app menu" })
        .removeAttribute("data-app-menu");
      await chooseAppMenuRow(user, "Help");
      expect(
        await screen.findByRole("dialog", { name: "Help" }),
      ).toHaveAttribute("aria-modal", "true");
    });

    it("falls back to a modal sheet on a tablet viewport", async () => {
      vi.stubGlobal(
        "matchMedia",
        (query: string) =>
          ({
            media: query,
            matches: query === TABLET_MQ,
            addEventListener: () => {},
            removeEventListener: () => {},
          }) as unknown as MediaQueryList,
      );
      try {
        const user = userEvent.setup();
        render(<HomeScreen />);
        await screen.findByRole("list", { name: "Recent episodes" });
        await chooseAppMenuRow(user, "Help");
        expect(
          await screen.findByRole("dialog", { name: "Help" }),
        ).toHaveAttribute("aria-modal", "true");
      } finally {
        vi.unstubAllGlobals();
      }
    });

    it("opens the palette from the Commands and shortcuts row and returns focus to the app menu", async () => {
      const user = userEvent.setup();
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      const trigger = screen.getByRole("button", { name: "ShareCut app menu" });
      await chooseAppMenuRow(user, "Help");
      await user.click(
        await screen.findByRole("button", { name: "Commands and shortcuts" }),
      );
      const palette = await screen.findByRole("dialog", {
        name: "Commands and shortcuts",
      });
      expect(screen.queryByRole("dialog", { name: "Help" })).toBeNull();
      const search = within(palette).getByRole("combobox", {
        name: "Search commands",
      });
      await waitFor(() => expect(search).toHaveFocus());
      await user.keyboard("{Escape}");
      await waitFor(() => expect(trigger).toHaveFocus());
    });

    it("opens on Close, not Search, after a touch, because Home tracks the pointer itself", async () => {
      stubMatchMedia(false);
      try {
        render(<HomeScreen />);
        await screen.findByRole("list", { name: "Recent episodes" });
        act(() => {
          const event = new Event("pointerdown", { bubbles: true });
          Object.defineProperty(event, "pointerType", { value: "touch" });
          window.dispatchEvent(event);
        });
        act(() => useDawStore.getState().setCommandPaletteOpen(true));
        const palette = await screen.findByRole("dialog", {
          name: "Commands and shortcuts",
        });
        await waitForDialogFocus(palette);
        expect(
          within(palette).getByRole("button", { name: "Close" }),
        ).toHaveFocus();
        expect(
          within(palette).getByRole("combobox", { name: "Search commands" }),
        ).not.toHaveFocus();
      } finally {
        vi.unstubAllGlobals();
        useDawStore.setState({ pointerKind: "fine" });
      }
    });

    it("opens the palette, not the Help sheet, on ?", async () => {
      const user = userEvent.setup();
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      await user.keyboard("?");
      await screen.findByRole("dialog", { name: "Commands and shortcuts" });
      expect(screen.queryByRole("dialog", { name: "Help" })).toBeNull();
    });

    it("steps into Report a problem inside the Help sheet and back", async () => {
      const user = userEvent.setup();
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      await chooseAppMenuRow(user, "Help");
      await user.click(
        await screen.findByRole("button", { name: /Report a problem/ }),
      );
      const report = await screen.findByRole("dialog", {
        name: REPORT_TITLE,
      });
      expect(
        within(report).getByRole("button", {
          name: CREATE_LABEL,
        }),
      ).toBeInTheDocument();
      await user.click(within(report).getByRole("button", { name: "Back" }));
      expect(
        await screen.findByRole("dialog", { name: "Help" }),
      ).toBeInTheDocument();
    });

    it("opens the guides from the Guides row", async () => {
      const user = userEvent.setup();
      const open = vi.spyOn(window, "open").mockReturnValue(null);
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      await chooseAppMenuRow(user, "Help");
      await user.click(await screen.findByRole("button", { name: /Guides/ }));
      expect(open).toHaveBeenCalledWith(
        "https://docs.sharecut.studio/",
        "_blank",
        "noopener,noreferrer",
      );
      open.mockRestore();
    });

    it("opens Report a problem… from the palette Help group straight on the report step", async () => {
      const user = userEvent.setup();
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      await user.keyboard("?");
      await user.click(
        await screen.findByRole("option", { name: /Report a problem/ }),
      );
      expect(
        await screen.findByRole("dialog", { name: REPORT_TITLE }),
      ).toBeInTheDocument();
    });

    it("opens the guides in a new tab from the Help group", async () => {
      const user = userEvent.setup();
      const open = vi.spyOn(window, "open").mockReturnValue(null);
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      await user.keyboard("?");
      await user.click(await screen.findByRole("option", { name: /Guides/ }));
      await waitFor(() =>
        expect(open).toHaveBeenCalledWith(
          "https://docs.sharecut.studio/",
          "_blank",
          "noopener,noreferrer",
        ),
      );
      open.mockRestore();
    });

    it("opens Models and Connect agent from the palette", async () => {
      const user = userEvent.setup();
      render(<HomeScreen />);
      await screen.findByRole("list", { name: "Recent episodes" });
      await user.keyboard("?");
      await user.click(
        await screen.findByRole("option", { name: /Manage models/ }),
      );
      await waitFor(() =>
        expect(useDawStore.getState().chrome.modelsSheetOpen).toBe(true),
      );
      useDawStore.getState().setModelsSheetOpen(false);
      await user.keyboard("?");
      await user.click(
        await screen.findByRole("option", { name: /Connect agent/ }),
      );
      await waitFor(() =>
        expect(useDawStore.getState().chrome.hostMcpDialogOpen).toBe(true),
      );
    });
  });

  it("has no accessibility violations", async () => {
    const { container } = render(<HomeScreen />);
    await screen.findByRole("list", { name: "Recent episodes" });
    await expectNoA11yViolations(container);
  });

  describe("Segment library", () => {
    const listed = [
      {
        id: "intro-9f3a",
        name: "Cold open",
        kind: "intro" as const,
        version: 1,
        versions: [1],
        clips: [{ audio: "intro.flac", offset_sec: 0, duration_sec: 12 }],
      },
    ];

    it("shows the section after Recent with the saved segments", async () => {
      loadSegments.mockResolvedValue(listed);
      render(<HomeScreen />);
      const heading = await screen.findByRole("heading", {
        name: "Segment library",
      });
      expect(
        screen
          .getByRole("heading", { name: "Recent" })
          .compareDocumentPosition(heading) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
      expect(
        await screen.findByRole("button", { name: "Play Cold open" }),
      ).toBeVisible();
    });

    it("shows the Kits section below the segment library when there are kits", async () => {
      loadSegments.mockResolvedValue(listed);
      loadKits.mockResolvedValue([
        {
          id: "show-kit-1a2b3c4d",
          name: "Show Kit",
          version: 1,
          versions: [1],
          entries: 2,
          content_sha256: "a".repeat(64),
          edit_entries: [
            { segment_id: "intro-9f3a", at: "start" },
            { segment_id: "sponsor-21bc", at: "end" },
          ],
          missing: 0,
          usable: true,
          problem: null,
        },
      ]);
      render(<HomeScreen />);
      const kits = await screen.findByRole("heading", { name: "Kits" });
      expect(
        screen
          .getByRole("heading", { name: "Segment library" })
          .compareDocumentPosition(kits) & Node.DOCUMENT_POSITION_FOLLOWING,
      ).toBeTruthy();
      expect(await screen.findByText("Show Kit")).toBeVisible();
    });

    it("never reads the kits for a guest", async () => {
      useDawStore.setState({ guestMode: "viewer" });
      try {
        loadSegments.mockResolvedValue(listed);
        render(<HomeScreen />);
        await screen.findByRole("heading", { name: "Segment library" });
        expect(loadKits).not.toHaveBeenCalled();
        expect(screen.queryByRole("heading", { name: "Kits" })).toBeNull();
      } finally {
        useDawStore.setState({ guestMode: null });
      }
    });

    it("shows the Kits section with New kit when there are segments but no kits", async () => {
      loadSegments.mockResolvedValue(listed);
      render(<HomeScreen />);
      await screen.findByRole("heading", { name: "Kits" });
      expect(screen.getByRole("button", { name: "New kit" })).toBeVisible();
      expect(screen.getByText(/No kits yet/)).toBeVisible();
    });

    it("leaves the Kits section out when there are neither kits nor segments", async () => {
      loadSegments.mockResolvedValue([]);
      render(<HomeScreen />);
      await screen.findByRole("heading", { name: "Segment library" });
      await waitFor(() => expect(loadKits).toHaveBeenCalled());
      expect(screen.queryByRole("heading", { name: "Kits" })).toBeNull();
      expect(screen.queryByRole("button", { name: "New kit" })).toBeNull();
    });

    it("leaves the Kits section out when every segment is damaged and there are no kits", async () => {
      loadSegments.mockResolvedValue([
        {
          id: "old-1",
          version: 1,
          damaged: true,
          problem: "Version 1 has no readable audio.",
          code: "segment_media_invalid",
        },
      ]);
      render(<HomeScreen />);
      await screen.findByRole("heading", { name: "Segment library" });
      await waitFor(() => expect(loadKits).toHaveBeenCalled());
      expect(screen.queryByRole("heading", { name: "Kits" })).toBeNull();
    });

    it("shows its empty state under Recent", async () => {
      render(<HomeScreen />);
      expect(await screen.findByText(/No saved segments yet/)).toBeVisible();
    });

    it("stays out of a first-run Home with no episodes and no segments", async () => {
      list.mockResolvedValue([]);
      render(<HomeScreen />);
      await screen.findByText("Your episodes will appear here.");
      expect(
        screen.queryByRole("heading", { name: "Segment library" }),
      ).toBeNull();
    });

    it("still opens the kit preview for a file dropped while the library is hidden", async () => {
      list.mockResolvedValue([]);
      vi.mocked(kitsApi.previewKitImport).mockResolvedValue(waitingKit());
      vi.mocked(kitsApi.cancelKitImport).mockResolvedValue(undefined);
      render(<HomeScreen />);
      await screen.findByText("Your episodes will appear here.");
      expect(
        screen.queryByRole("heading", { name: "Segment library" }),
      ).toBeNull();
      const drop = new Event("drop", { bubbles: true, cancelable: true });
      Object.assign(drop, {
        dataTransfer: { files: [KIT_FILE()], types: ["Files"] },
      });
      act(() => {
        document.body.dispatchEvent(drop);
      });
      await screen.findByRole("dialog", { name: "Import a kit" });
      expect(drop.defaultPrevented).toBe(true);
    });

    it("says how to start a show from a video that was dropped", async () => {
      list.mockResolvedValue([]);
      const models = modelsApi({ status: modelStatus(registryRows()) });
      render(
        <ModelsContext.Provider value={{ ...models, video: true }}>
          <HomeScreen />
        </ModelsContext.Provider>,
      );
      await screen.findByText("Your episodes will appear here.");
      const drop = new Event("drop", { bubbles: true, cancelable: true });
      const files = [new File(["x"], "Ava.mp4", { type: "video/mp4" })];
      Object.assign(drop, { dataTransfer: { files, types: ["Files"] } });
      act(() => {
        document.body.dispatchEvent(drop);
      });
      expect(
        await screen.findByText(
          "Ava.mp4 is a video. To start a show from it, press Record for a new episode, then add it in Video, Cameras.",
        ),
      ).toBeVisible();
      expect(create).not.toHaveBeenCalled();
      expect(notAudioLine(files, false)).toBe(
        "Ava.mp4 is a video, and ShareCut needs the sound file. For a Zoom recording, that's the M4A in the same folder.",
      );
    });

    it("hands the videos of a mixed drop on, so that the open episode says where they go", async () => {
      list.mockResolvedValue([]);
      create.mockResolvedValue({ project_path: EP, name: "Rosa" });
      ingestInto.mockResolvedValue({ added: 1 });
      loadCfg.mockResolvedValue(freshConfig());
      const models = modelsApi({ status: modelStatus(registryRows()) });
      render(
        <ModelsContext.Provider value={{ ...models, video: true }}>
          <HomeScreen />
        </ModelsContext.Provider>,
      );
      await screen.findByText("Your episodes will appear here.");
      const drop = new Event("drop", { bubbles: true, cancelable: true });
      const rosa = new File(["x"], "Rosa.wav", { type: "audio/wav" });
      const ava = new File(["x"], "Ava.mp4", { type: "video/mp4" });
      const memo = new File(["x"], "memo.amr");
      Object.assign(drop, {
        dataTransfer: { files: [ava, rosa, memo], types: ["Files"] },
      });
      act(() => {
        document.body.dispatchEvent(drop);
      });
      await waitFor(() =>
        expect(takeImportNotes(EP)).toEqual({
          names: ["Ava.mp4"],
          cameras: true,
          fileNotes:
            "memo.amr is a kind of audio file that ShareCut can't open. Save it as WAV, MP3 or M4A, then import that.",
        }),
      );
      expect(ingestInto.mock.calls[0]?.[1]).toEqual([rosa]);
    });

    it("still starts an episode from an audio-only drop, and leaves a bundle drop to the kit import", async () => {
      list.mockResolvedValue([]);
      create.mockResolvedValue({ project_path: EP, name: "Rosa" });
      ingestInto.mockResolvedValue({ added: 1 });
      loadCfg.mockResolvedValue(freshConfig());
      vi.mocked(kitsApi.previewKitImport).mockResolvedValue(waitingKit());
      vi.mocked(kitsApi.cancelKitImport).mockResolvedValue(undefined);
      render(<HomeScreen />);
      await screen.findByText("Your episodes will appear here.");
      const dropOnPage = (files: File[]) => {
        const drop = new Event("drop", { bubbles: true, cancelable: true });
        Object.assign(drop, { dataTransfer: { files, types: ["Files"] } });
        act(() => {
          document.body.dispatchEvent(drop);
        });
        return drop;
      };

      dropOnPage([KIT_FILE()]);
      await screen.findByRole("dialog", { name: "Import a kit" });
      expect(create).not.toHaveBeenCalled();
      expect(ingestInto).not.toHaveBeenCalled();
      await userEvent.click(screen.getByRole("button", { name: "Cancel" }));
      await waitFor(() => expect(screen.queryByRole("dialog")).toBeNull());

      const wav = new File(["x"], "Rosa.wav", { type: "audio/wav" });
      dropOnPage([wav]);
      await waitFor(() =>
        expect(ingestInto).toHaveBeenCalledWith(
          EP,
          [wav],
          expect.objectContaining({
            signal: expect.any(AbortSignal),
            onProgress: expect.any(Function),
            onCommitStart: expect.any(Function),
          }),
        ),
      );
      expect(vi.mocked(kitsApi.previewKitImport)).toHaveBeenCalledTimes(1);
    });

    it("shows the section on a first-run Home that already has segments", async () => {
      list.mockResolvedValue([]);
      loadSegments.mockResolvedValue(listed);
      render(<HomeScreen />);
      expect(
        await screen.findByRole("heading", { name: "Segment library" }),
      ).toBeVisible();
    });

    it("opens the Segment library sheet from the store flag", async () => {
      loadSegments.mockResolvedValue(listed);
      render(<HomeScreen />);
      await screen.findByRole("heading", { name: "Recent" });
      act(() => useDawStore.getState().setSegmentLibraryOpen(true));
      expect(
        await screen.findByRole("dialog", { name: "Segment library" }),
      ).toBeVisible();
    });

    it("drops a segment removed in the sheet from the Home section", async () => {
      removeSegment.mockResolvedValue(undefined);
      loadSegments.mockResolvedValue(listed);
      const user = userEvent.setup();
      render(<HomeScreen />);
      await screen.findByRole("button", { name: "Play Cold open" });
      act(() => useDawStore.getState().setSegmentLibraryOpen(true));
      const dialog = await screen.findByRole("dialog", {
        name: "Segment library",
      });
      loadSegments.mockResolvedValue([]);
      await user.click(
        await within(dialog).findByRole("button", {
          name: "More actions for Cold open",
        }),
      );
      await user.click(
        await screen.findByRole("menuitem", { name: "Remove from library" }),
      );
      await user.click(within(dialog).getByRole("button", { name: "Remove" }));
      await waitFor(() =>
        expect(
          screen.queryAllByRole("button", {
            name: "Play Cold open",
            hidden: true,
          }),
        ).toHaveLength(0),
      );
    });

    it("keeps the section for its status and focus when the last segment goes on a first-run Home", async () => {
      removeSegment.mockResolvedValue(undefined);
      list.mockResolvedValue([]);
      loadSegments.mockResolvedValue(listed);
      const user = userEvent.setup();
      render(<HomeScreen />);
      await user.click(
        await screen.findByRole("button", {
          name: "More actions for Cold open",
        }),
      );
      await user.click(
        await screen.findByRole("menuitem", { name: "Remove from library" }),
      );
      loadSegments.mockResolvedValue([]);
      // Exact name "Remove" is the library dialog's confirm button; a moved card's
      // button is "Remove from list, {name}" and never matches it.
      await user.click(screen.getByRole("button", { name: "Remove" }));
      expect(
        await screen.findByText("Removed Cold open from the library."),
      ).toBeVisible();
      const empty = (await screen.findByText(/No saved segments yet/))
        .parentElement;
      await waitFor(() => expect(empty).toHaveFocus());
    });

    it("keeps Home playback when the sheet closes and announces it once", async () => {
      vi.spyOn(HTMLMediaElement.prototype, "play").mockImplementation(
        async () => {},
      );
      vi.spyOn(HTMLMediaElement.prototype, "pause").mockImplementation(
        () => {},
      );
      vi.spyOn(HTMLMediaElement.prototype, "load").mockImplementation(() => {});
      loadSegments.mockResolvedValue(listed);
      const user = userEvent.setup();
      render(<HomeScreen />);
      await user.click(
        await screen.findByRole("button", { name: "Play Cold open" }),
      );
      act(() => useDawStore.getState().setSegmentLibraryOpen(true));
      await screen.findByRole("dialog", { name: "Segment library" });
      expect(screen.getAllByText("Playing Cold open")).toHaveLength(1);
      act(() => useDawStore.getState().setSegmentLibraryOpen(false));
      await waitFor(() =>
        expect(
          screen.queryByRole("dialog", { name: "Segment library" }),
        ).toBeNull(),
      );
      expect(
        screen.getByRole("button", { name: "Stop Cold open" }),
      ).toBeVisible();
      await user.click(screen.getByRole("button", { name: "Stop Cold open" }));
    });

    it("is axe-clean with the section", async () => {
      loadSegments.mockResolvedValue(listed);
      const { container } = render(<HomeScreen />);
      await screen.findByRole("button", { name: "Play Cold open" });
      await expectNoA11yViolations(container);
    });
  });

  it("Home left open overnight tells the age and the name a card has now", async () => {
    vi.useFakeTimers({ toFake: ["Date"] });
    vi.setSystemTime(new Date("2026-12-28T20:00:00Z"));
    list.mockResolvedValue([recent({ edited_at: "2026-12-28T19:59:50Z" })]);
    rtlRender(
      <ModelsProvider>
        <HomeScreen />
      </ModelsProvider>,
    );
    await waitFor(() =>
      expect(document.body.textContent).toContain("edited just now"),
    );
    // The next day, in another window, the episode was renamed; then this window comes to the front.
    vi.setSystemTime(new Date("2026-12-30T20:00:00Z"));
    list.mockResolvedValue([
      recent({ name: "New name", edited_at: "2026-12-28T19:59:50Z" }),
    ]);
    const reads = list.mock.calls.length;
    await act(async () => {
      window.dispatchEvent(new Event("focus"));
      document.dispatchEvent(new Event("visibilitychange"));
      await new Promise((r) => setTimeout(r, 50));
    });
    const text = document.body.textContent ?? "";
    const reread = list.mock.calls.length > reads;
    vi.useRealTimers();
    expect({
      stillSaysJustNow: text.includes("edited just now"),
      renamed: text.includes("New name"),
      reread,
    }).toEqual({ stillSaysJustNow: false, renamed: true, reread: true });
  });

  it("keeps a removed card away when a list asked for earlier still has it", async () => {
    const user = userEvent.setup();
    const card = recent({ folder_missing: true });
    list.mockResolvedValue([card]);
    render(<HomeScreen />);
    const button = await screen.findByRole("button", {
      name: "Remove from list, Rosa and Maya",
    });
    const early = deferred<(typeof card)[]>();
    list.mockReturnValueOnce(early.promise);
    list.mockResolvedValue([]);
    act(() => {
      window.dispatchEvent(new Event("focus"));
    });
    await user.click(button);
    await screen.findByText("Your episodes will appear here.");
    await act(async () => early.resolve([card]));
    expect(
      screen.queryByRole("button", { name: "Remove from list, Rosa and Maya" }),
    ).toBeNull();
  });

  it("brings a card back when its removal failed, though another was removed meanwhile", async () => {
    const user = userEvent.setup();
    const a = recent({ folder_missing: true });
    const b = recent({
      folder_missing: true,
      path: "/ws/b/episode.sharecut",
      name: "Bee",
    });
    const c = recent({
      folder_missing: true,
      path: "/ws/c/episode.sharecut",
      name: "Cee",
    });
    list.mockResolvedValue([a, b, c]);
    render(<HomeScreen />);
    const btn = (n: string) =>
      screen.findByRole("button", { name: `Remove from list, ${n}` });
    await btn("Rosa and Maya");
    forget.mockRejectedValueOnce(new Error("busy"));
    const restore = deferred<(typeof a)[]>();
    list.mockReturnValueOnce(restore.promise);
    await user.click(await btn("Rosa and Maya"));
    await screen.findByText("That episode is still listed. Try again.");
    forget.mockResolvedValueOnce(undefined as never);
    list.mockResolvedValue([a, c]);
    await user.click(await btn("Bee"));
    await act(async () => {
      restore.resolve([a, b, c]);
      await new Promise((r) => setTimeout(r, 100));
    });
    expect(
      screen.queryByRole("button", { name: "Remove from list, Rosa and Maya" }),
    ).not.toBeNull();
    expect(
      screen.queryByRole("button", { name: "Remove from list, Bee" }),
    ).toBeNull();
  });
});
