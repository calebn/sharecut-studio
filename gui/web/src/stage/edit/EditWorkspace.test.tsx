import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import { startPipelineRun } from "../../api";
import {
  clearRegisteredCommands,
  execute,
  registerCommand,
} from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { makeRangeTarget } from "../../edit/rangeSelection";
import { useDawStore } from "../../state/dawStore";
import {
  minimalProject,
  pendingEditView,
  sampleComment,
  sampleTrack,
} from "../../test/fixtures";
import { pipelineConfig } from "../../test/pipelineConfigFixture";
import {
  seedScript,
  TWO_LANE_CLIPS,
  transcribeRun,
} from "../../test/scriptHostKit";
import { stubViewportShell } from "../../test/viewportShell";
import { ApiError } from "../../utils/apiError";
import {
  takeAutoRoom,
  takeAutoRun,
  writeOpenIntent,
} from "../../utils/openIntent";
import { EditWorkspace } from "./EditWorkspace";
import * as workspaceStories from "./EditWorkspace.stories";

vi.mock("../../api", async (original) => ({
  ...(await original<typeof import("../../api")>()),
  loadPipelineConfig: vi.fn(() => Promise.resolve(pipelineConfig())),
  startPipelineRun: vi.fn(),
}));

const start = vi.mocked(startPipelineRun);
const WHISPER_NEEDED = new ApiError("model needed", "model_needed", 409, {
  id: "whisper",
  variant: "large-v3-turbo",
  label: "Whisper",
  purpose: "transcription",
  size: "~1.6 GB",
  sizeBytes: 1_600_000_000,
  state: "missing",
});

const PROJECT_PATH = "/tmp/edit-workspace/episode.sharecut";

function hydrateWithTracks() {
  useDawStore
    .getState()
    .hydrate(PROJECT_PATH, minimalProject({ tracks: [sampleTrack()] }));
  useDawStore.setState({
    stage: "edit",
    guestMode: null,
    scriptCollapsed: false,
    scriptFocus: false,
    editSurface: "lanes",
    openSheet: null,
  });
}

beforeEach(() => {
  stubViewportShell("desktop");
  clearRegisteredCommands();
  registerDawCommands();
  hydrateWithTracks();
});

afterEach(() => {
  vi.unstubAllGlobals();
});

describe("EditWorkspace regions", () => {
  it("announces pending range progress in an already mounted live region", () => {
    render(<EditWorkspace />);
    const status = screen.getByRole("status", { name: "Range action" });
    expect(status).toHaveClass("sr-only");
    expect(status).toBeEmptyDOMElement();
    act(() => useDawStore.getState().setRangeBusy(true));
    expect(screen.getByRole("status", { name: "Range action" })).toBe(status);
    expect(status).toHaveTextContent("Preparing range action…");
    act(() => useDawStore.getState().setRangeBusy(false));
    expect(screen.getByRole("status", { name: "Range action" })).toBe(status);
    expect(status).toBeEmptyDOMElement();
  });

  it("dismisses View when Script focus hides its eye", async () => {
    const user = userEvent.setup();
    render(<EditWorkspace />);
    await user.click(screen.getByRole("button", { name: "View options" }));
    expect(screen.getByRole("dialog", { name: "View options" })).toBeVisible();
    await act(async () => {
      await execute("view.scriptFocus");
    });
    expect(document.querySelector(".edit-timeline-col")).toHaveAttribute(
      "hidden",
    );
    expect(screen.queryByRole("dialog", { name: "View options" })).toBeNull();
    expect(document.querySelector(".edit-script")).toHaveFocus();
    await act(async () => {
      await execute("view.scriptFocus");
    });
    expect(
      screen.getByRole("button", { name: "View options" }),
    ).toHaveAttribute("aria-expanded", "false");
    expect(screen.queryByRole("dialog", { name: "View options" })).toBeNull();
  });

  it("returns focus to the visible loading Script region", async () => {
    useDawStore.setState({ project: null });
    const user = userEvent.setup();
    render(<EditWorkspace />);
    await user.click(screen.getByRole("button", { name: "View options" }));
    await act(async () => {
      useDawStore.setState({ scriptFocus: true });
    });
    expect(screen.queryByRole("dialog", { name: "View options" })).toBeNull();
    expect(document.querySelector(".edit-script")).toHaveFocus();
  });

  it("has no Script region to focus while the project has no tracks", async () => {
    useDawStore
      .getState()
      .hydrate(PROJECT_PATH, minimalProject({ tracks: [] }));
    render(<EditWorkspace />);
    let result: Awaited<ReturnType<typeof execute>> | undefined;
    await act(async () => {
      result = await execute("view.scriptFocus");
    });
    expect(result).toEqual({
      status: "disabled",
      reason: "Import audio first.",
    });
    expect(useDawStore.getState().scriptFocus).toBe(false);
    expect(document.querySelector(".edit-script")).toBeNull();
    expect(screen.queryByRole("region", { name: "Script" })).toBeNull();
    expect(screen.getByRole("button", { name: /^Import audio/ })).toBeVisible();
  });

  it("hosts the timeline with its headers and the Script pane beside it", () => {
    render(<EditWorkspace />);
    expect(screen.getByRole("group", { name: "Tracks" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Script" })).toBeInTheDocument();
    expect(
      screen.getByRole("separator", { name: "Resize Script" }),
    ).toBeInTheDocument();
  });

  it("has no Select, Blade or Comment tool modes anywhere on the stage", () => {
    render(<EditWorkspace />);
    expect(screen.queryByRole("group", { name: "Editing tools" })).toBeNull();
    for (const name of ["Select tool", "Blade tool", "Toggle comment mode"])
      expect(screen.queryByRole("button", { name })).toBeNull();
  });

  it("keeps the range toggle out of the track header corner and in the lane corner on touch only", () => {
    useDawStore.setState({ pointerKind: "coarse" });
    render(<EditWorkspace />);
    const headers = screen.getByRole("group", { name: "Tracks" });
    expect(
      within(headers).queryByRole("button", { name: "Select range" }),
    ).toBeNull();
    const corner = screen.getByRole("group", { name: "Timeline view" });
    expect(
      within(corner).getByRole("button", { name: "Select range" }),
    ).toBeInTheDocument();
    useDawStore.setState({ pointerKind: "fine" });
  });

  it("hides the Script pane and its divider while Script is collapsed", () => {
    useDawStore.setState({ scriptCollapsed: true });
    render(<EditWorkspace />);
    expect(screen.queryByRole("region", { name: "Script" })).toBeNull();
    expect(
      screen.queryByRole("separator", { name: "Resize Script" }),
    ).toBeNull();
  });

  it("gives the Script the whole stage in Script focus and keeps the timeline mounted", () => {
    useDawStore.setState({ scriptFocus: true });
    render(<EditWorkspace />);
    expect(screen.getByRole("region", { name: "Script" })).toBeInTheDocument();
    const column = document.querySelector<HTMLElement>(".edit-timeline-col");
    expect(column?.hidden).toBe(true);
    expect(
      screen.getByRole("group", { name: "Tracks", hidden: true }),
    ).toBeInTheDocument();
  });

  it("opens the Inspector card on Inspect, never because something is selected", () => {
    render(<EditWorkspace />);
    const card = () => screen.queryByRole("dialog", { name: "Inspector" });
    expect(card()).toBeNull();
    act(() =>
      useDawStore
        .getState()
        .setSelection({ kind: "track", trackId: "host" }, null),
    );
    expect(card()).toBeNull();
    act(() => useDawStore.getState().setInspectorOpen(true));
    expect(card()).not.toBeNull();
    act(() =>
      useDawStore
        .getState()
        .setSelection({ kind: "track", trackId: "guest" }, null),
    );
    expect(card()).toBeNull();
    act(() => useDawStore.getState().setInspectorOpen(true));
    fireEvent.click(screen.getByRole("button", { name: "Close" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(useDawStore.getState().selection).toMatchObject({
      kind: "track",
      trackId: "guest",
    });
  });
});

describe("EditWorkspace states", () => {
  it("shows the Import and Record Start tiles when there are no tracks", () => {
    useDawStore.getState().hydrate(PROJECT_PATH, minimalProject());
    render(<EditWorkspace />);
    expect(
      screen.getByRole("button", { name: /^Import audio/ }),
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /^Record/ })).toBeInTheDocument();
    expect(screen.queryByText(/Got it/)).toBeNull();
  });

  it("keeps the headers and a skeleton while the project loads", () => {
    useDawStore.setState({ project: null });
    render(<EditWorkspace />);
    expect(screen.getByRole("group", { name: "Tracks" })).toHaveAttribute(
      "aria-busy",
      "true",
    );
    expect(
      document.querySelector("[aria-busy='true'].sys-skeleton"),
    ).not.toBeNull();
  });

  const shellFailure = (
    onRetry: () => void,
    extra: { trying?: boolean } = {},
  ) => ({
    source: "shell" as const,
    cause: { audience: "host", kind: "not-answering" } as const,
    name: "Rosa",
    onRetry,
    ...extra,
  });

  it("says the project could not load in the stage body, even with the Script collapsed", async () => {
    useDawStore.setState({ project: null, scriptCollapsed: true });
    const onRetry = vi.fn();
    render(<EditWorkspace loadFailure={shellFailure(onRetry)} />);
    const alert = screen.getByRole("alert");
    expect(
      within(alert).getByRole("heading", {
        name: "Could not load the project",
      }),
    ).toBeInTheDocument();
    expect(alert).toHaveTextContent(
      "ShareCut isn't answering. Check that it is still running on this computer.",
    );
    await userEvent.click(
      within(alert).getByRole("button", { name: "Try again" }),
    );
    expect(onRetry).toHaveBeenCalledOnce();
  });

  it("covers a loaded project whose transcript and history failed, with the Script collapsed", () => {
    useDawStore.setState({ scriptCollapsed: true });
    render(<EditWorkspace loadFailure={shellFailure(vi.fn())} />);
    expect(
      within(screen.getByRole("alert")).getByRole("button", {
        name: "Try again",
      }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("group", { name: "Tracks" })).toBeNull();
  });

  it("keeps the same Try again button, focused, and the sentence while the retry runs", async () => {
    useDawStore.setState({ project: null });
    const failure = shellFailure(vi.fn());
    const { rerender } = render(<EditWorkspace loadFailure={failure} />);
    const retry = screen.getByRole("button", { name: "Try again" });
    const before = screen
      .getByRole("alert")
      .querySelector(".sys-cover-text")?.textContent;
    retry.focus();
    await userEvent.click(retry);
    rerender(<EditWorkspace loadFailure={{ ...failure, trying: true }} />);
    expect(screen.getByRole("button", { name: "Trying…" })).toBe(retry);
    expect(retry).toHaveFocus();
    expect(retry).toHaveAttribute("aria-busy", "true");
    expect(screen.getByRole("status")).toHaveTextContent("Trying again…");
    expect(
      screen.getByRole("alert").querySelector(".sys-cover-text")?.textContent,
    ).toBe(before);
  });

  it("hides the plus menu from a link that cannot add audio", () => {
    useDawStore.setState({ guestMode: "comment", projectPath: "share:abc" });
    render(<EditWorkspace guestShare />);
    expect(screen.queryByRole("button", { name: "+" })).toBeNull();
  });
});

describe("EditWorkspace arrangements", () => {
  it("stacks the Script under the timeline on a narrow tablet, without a divider", () => {
    stubViewportShell("tablet", { wide: false });
    const { container } = render(<EditWorkspace />);
    expect(container.querySelector(".edit-workspace--stacked")).not.toBeNull();
    expect(screen.getByRole("region", { name: "Script" })).toBeInTheDocument();
    expect(
      screen.queryByRole("separator", { name: "Resize Script" }),
    ).toBeNull();
  });

  it("keeps the phone's two surfaces apart and carries the playhead between them", async () => {
    stubViewportShell("phone");
    useDawStore.setState({ playheadSec: 12 });
    const user = userEvent.setup();
    render(<EditWorkspace />);
    expect(screen.queryByRole("region", { name: "Script" })).toBeNull();
    expect(
      screen.getByRole("group", { name: "Timeline view" }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Script" }));
    expect(useDawStore.getState().editSurface).toBe("text");
    expect(screen.queryByRole("group", { name: "Tracks" })).toBeNull();
    expect(screen.queryByRole("group", { name: "Timeline view" })).toBeNull();
    await user.click(screen.getByRole("button", { name: "Timeline" }));
    expect(useDawStore.getState().editSurface).toBe("lanes");
    expect(useDawStore.getState().playheadSec).toBe(12);
  });

  describe("overview strip", () => {
    const strip = () =>
      screen.queryByRole("slider", { name: "Episode overview" });

    it("shows on both phone surfaces with its ticks", async () => {
      stubViewportShell("phone");
      useDawStore.setState({
        project: minimalProject({
          tracks: [sampleTrack()],
          comments: [sampleComment({ timeline_start: 15 })],
        }),
      });
      const user = userEvent.setup();
      render(<EditWorkspace />);
      const lanes = strip();
      expect(lanes).toHaveClass("sys-overview--16");
      expect(lanes?.querySelectorAll(".sys-overview-dot")).toHaveLength(1);
      await user.click(screen.getByRole("button", { name: "Script" }));
      expect(strip()).toHaveClass("sys-overview--16");
    });

    it("mounts inside the bar with the surface switch", () => {
      stubViewportShell("phone");
      useDawStore.setState({
        project: minimalProject({ tracks: [sampleTrack()] }),
      });
      render(<EditWorkspace />);
      expect(strip()?.closest(".phone-edit-bar")).toContainElement(
        screen.getByRole("group", { name: "Edit surface" }),
      );
    });

    it("shows in Script focus at 32 px and not on the side by side stage", () => {
      const { unmount } = render(<EditWorkspace />);
      expect(strip()).toBeNull();
      unmount();
      useDawStore.setState({ scriptFocus: true });
      render(<EditWorkspace />);
      expect(strip()).toHaveClass("sys-overview--32");
    });

    it("shows suggestion ticks to the host and hides unsure ones on a guest share", () => {
      const project = minimalProject({
        tracks: [sampleTrack()],
        pending_edits: [
          pendingEditView({ id: "a", timeline_start: 6 }),
          pendingEditView({
            id: "b",
            timeline_start: 30,
            unsure_words: [{} as never],
          }),
        ],
      });
      useDawStore.setState({ project, scriptFocus: true });
      const host = render(<EditWorkspace />);
      expect(
        strip()?.querySelectorAll("line.sys-overview-tick--suggestion"),
      ).toHaveLength(2);
      host.unmount();
      render(<EditWorkspace guestShare />);
      expect(
        strip()?.querySelectorAll("line.sys-overview-tick--suggestion"),
      ).toHaveLength(1);
    });

    it("draws no strip for an episode with no length", () => {
      useDawStore.setState({
        project: minimalProject({
          tracks: [sampleTrack()],
          timeline_duration_sec: 0,
        }),
        scriptFocus: true,
      });
      render(<EditWorkspace />);
      expect(strip()).toBeNull();
    });

    it("moves the playhead when tapped", () => {
      useDawStore.setState({ scriptFocus: true });
      render(<EditWorkspace />);
      const el = strip() as HTMLElement;
      el.getBoundingClientRect = () =>
        ({ left: 0, width: 100, top: 0, height: 32 }) as DOMRect;
      fireEvent.click(el, { clientX: 50 });
      expect(useDawStore.getState().playheadSec).toBe(30);
    });
  });

  it("keeps timeline keys on the phone's lanes and off its Script", async () => {
    stubViewportShell("phone");
    const user = userEvent.setup();
    render(<EditWorkspace />);
    const lanes = document.querySelector<HTMLElement>(".phone-edit-timeline");
    act(() => useDawStore.getState().setTimelineFocused(false));
    fireEvent.mouseDown(lanes as HTMLElement);
    expect(useDawStore.getState().timelineFocused).toBe(true);
    await user.click(screen.getByRole("button", { name: "Script" }));
    act(() => useDawStore.getState().setTimelineFocused(true));
    fireEvent.mouseDown(screen.getByRole("region", { name: "Script" }));
    expect(useDawStore.getState().timelineFocused).toBe(false);
  });

  it("opens the Mix sheet from the phone bar", async () => {
    stubViewportShell("phone");
    const user = userEvent.setup();
    render(<EditWorkspace />);
    const mix = screen.getByRole("button", { name: "Mix" });
    expect(mix.querySelector("svg.lucide-sliders-vertical")).not.toBeNull();
    await user.click(mix);
    expect(useDawStore.getState().openSheet).toBe("mix");
  });

  it("offers no Mix to a link that cannot change the mix", () => {
    stubViewportShell("phone");
    useDawStore.setState({ guestMode: "comment", projectPath: "share:abc" });
    render(<EditWorkspace guestShare />);
    expect(screen.queryByRole("button", { name: "Mix" })).toBeNull();
  });
});

describe("EditWorkspace focus regions", () => {
  it("sets timelineFocused for the timeline column and clears it for the Script pane", () => {
    render(<EditWorkspace />);
    const column = document.querySelector<HTMLElement>(".edit-timeline-col");
    const script = screen.getByRole("region", { name: "Script" });
    act(() => useDawStore.getState().setTimelineFocused(false));
    fireEvent.mouseDown(column as HTMLElement);
    expect(useDawStore.getState().timelineFocused).toBe(true);
    fireEvent.mouseDown(script);
    expect(useDawStore.getState().timelineFocused).toBe(false);
  });

  it("treats the divider and the Inspector as outside the timeline", () => {
    act(() => {
      useDawStore
        .getState()
        .setSelection({ kind: "track", trackId: "host" }, null);
      useDawStore.getState().setInspectorOpen(true);
    });
    render(<EditWorkspace />);
    for (const target of [
      screen.getByRole("separator", { name: "Resize Script" }),
      screen.getByRole("dialog", { name: "Inspector" }),
    ]) {
      act(() => useDawStore.getState().setTimelineFocused(true));
      fireEvent.mouseDown(target as HTMLElement);
      expect(useDawStore.getState().timelineFocused).toBe(false);
    }
  });
});

describe("EditWorkspace Transcribe", () => {
  const open = (tracks = [sampleTrack()]) => {
    useDawStore.getState().hydrate(PROJECT_PATH, minimalProject({ tracks }));
    useDawStore.setState({
      stage: "edit",
      pipelineJob: null,
      setupWaitingProject: null,
      statusAnnouncement: "",
    });
    sessionStorage.clear();
    start.mockReset().mockResolvedValue(transcribeRun());
    render(<EditWorkspace />);
  };
  const transcribeButton = () =>
    screen.queryByRole("button", { name: "Transcribe this episode" });

  it("starts the run in place, staying in Edit with Transcribing in the Script", async () => {
    open();
    await userEvent.setup().click(transcribeButton()!);
    expect(start).toHaveBeenCalledOnce();
    expect(start).toHaveBeenCalledWith(
      PROJECT_PATH,
      expect.objectContaining({ useWorkingSet: true }),
    );
    expect(useDawStore.getState().stage).toBe("edit");
    expect(useDawStore.getState().pipelineJob?.id).toBe("run-1");
    expect(takeAutoRun(PROJECT_PATH)).toBe(false);
    expect(transcribeButton()).toBeNull();
    expect(screen.getByText("Transcribing")).toBeInTheDocument();
  });

  it("sends one run when the button is pressed twice before the first answer", async () => {
    open();
    const button = transcribeButton()!;
    fireEvent.click(button);
    fireEvent.click(button);
    await waitFor(() => expect(start).toHaveBeenCalledOnce());
    expect(useDawStore.getState().statusAnnouncement).not.toBe(
      "Another job is running. Try again when it finishes.",
    );
  });

  it("falls back to Prepare, which offers the model, when whisper is not installed", async () => {
    open();
    start.mockRejectedValueOnce(WHISPER_NEEDED);
    registerCommand("stage.prepare", () => {
      useDawStore.setState({ stage: "prepare" });
      return { status: "ok" };
    });
    await userEvent.setup().click(transcribeButton()!);
    expect(useDawStore.getState().stage).toBe("prepare");
    expect(takeAutoRun(PROJECT_PATH)).toBe(true);
  });

  it("says the run could not start and stays in Edit", async () => {
    open();
    start.mockRejectedValueOnce(new Error("disk full"));
    await userEvent.setup().click(transcribeButton()!);
    expect(useDawStore.getState().stage).toBe("edit");
    expect(takeAutoRun(PROJECT_PATH)).toBe(false);
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Could not start: disk full",
    );
  });

  it("sends the person to Prepare, where Get lives, while setup is still waiting", async () => {
    open();
    useDawStore.setState({ setupWaitingProject: PROJECT_PATH });
    registerCommand("stage.prepare", () => {
      useDawStore.setState({ stage: "prepare" });
      return { status: "ok" };
    });
    await userEvent.setup().click(transcribeButton()!);
    expect(start).not.toHaveBeenCalled();
    expect(useDawStore.getState().stage).toBe("prepare");
    expect(useDawStore.getState().statusAnnouncement).not.toMatch(
      /Could not start/,
    );
  });

  it("explains a setup refusal in plain words with a Get ready action, and clears it on leaving Edit", async () => {
    open();
    start.mockRejectedValueOnce(
      new ApiError("Waiting for setup", "pipeline_setup_waiting", 409, null),
    );
    registerCommand("stage.prepare", () => {
      useDawStore.setState({ stage: "prepare" });
      return { status: "ok" };
    });
    await userEvent.setup().click(transcribeButton()!);
    const toast = useDawStore.getState().feedbackToast;
    expect(toast?.message).toBe(
      "ShareCut is still getting ready. Get the transcription model, then this episode transcribes by itself.",
    );
    expect(toast?.message).not.toContain("Could not start");
    expect(toast?.action?.label).toBe("Get ready");
    act(() => useDawStore.setState({ stage: "review" }));
    expect(useDawStore.getState().feedbackToast).toBeNull();
  });

  it("says another job is running when the server refuses the slot", async () => {
    open();
    start.mockRejectedValueOnce(
      new ApiError("busy", "pipeline_busy", 409, null),
    );
    await userEvent.setup().click(transcribeButton()!);
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Another job is running. Try again when it finishes.",
    );
  });

  it("stays in Edit and says so when another job holds the slot", async () => {
    open();
    useDawStore.setState({
      pipelineJob: {
        id: "bounce-1",
        kind: "bounce",
        project_path: PROJECT_PATH,
        from_step: null,
        only_step: null,
        status: "running",
        current: null,
        total: null,
        message: null,
        error: null,
        elapsed_sec: 0,
        steps: [],
      },
    });
    await userEvent.setup().click(transcribeButton()!);
    expect(start).not.toHaveBeenCalled();
    expect(useDawStore.getState().stage).toBe("edit");
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Another job is running. Try again when it finishes.",
    );
  });

  it("drops only the run when Prepare refuses, keeping the room request", async () => {
    open();
    start.mockRejectedValueOnce(WHISPER_NEEDED);
    writeOpenIntent(PROJECT_PATH, { autoRoom: true });
    registerCommand("stage.prepare", () => ({
      status: "disabled",
      reason: "no",
    }));
    await userEvent.setup().click(transcribeButton()!);
    expect(useDawStore.getState().stage).toBe("edit");
    expect(takeAutoRun(PROJECT_PATH)).toBe(false);
    expect(takeAutoRoom(PROJECT_PATH)).toBe(true);
  });

  it("drops the run request when Prepare says ok but the stage never switches", async () => {
    open();
    start.mockRejectedValueOnce(WHISPER_NEEDED);
    writeOpenIntent(PROJECT_PATH, { autoRoom: true });
    registerCommand("stage.prepare", () => ({ status: "ok" }));
    await userEvent.setup().click(transcribeButton()!);
    expect(useDawStore.getState().stage).toBe("edit");
    expect(takeAutoRun(PROJECT_PATH)).toBe(false);
    expect(takeAutoRoom(PROJECT_PATH)).toBe(true);
  });

  it("drops the run request when the switch to Prepare throws", async () => {
    open();
    start.mockRejectedValueOnce(WHISPER_NEEDED);
    const unhandled = vi.fn();
    process.on("unhandledRejection", unhandled);
    registerCommand("stage.prepare", () => {
      throw new Error("boom");
    });
    await userEvent.setup().click(transcribeButton()!);
    await act(async () => {});
    process.off("unhandledRejection", unhandled);
    expect(takeAutoRun(PROJECT_PATH)).toBe(false);
  });

  it("offers no Transcribe when no track has source audio", () => {
    open([sampleTrack({ media_path: undefined })]);
    expect(screen.getByText("No transcript yet")).toBeInTheDocument();
    expect(transcribeButton()).toBeNull();
  });

  it("shows Transcribing, not the button, while a run makes the transcript", () => {
    open();
    act(() => useDawStore.setState({ pipelineJob: transcribeRun() }));
    expect(transcribeButton()).toBeNull();
    expect(screen.getByText("Transcribing")).toBeInTheDocument();
    expect(screen.queryByText(/%/)).toBeNull();
  });
});

describe("EditWorkspace Clear selection", () => {
  const words = {
    kind: "transcriptRange",
    trackId: "host",
    startWordIndex: 1,
    endWordIndex: 2,
  } as const;

  function seeded(over: Record<string, unknown> = {}) {
    seedScript({ project: { clips: TWO_LANE_CLIPS } });
    useDawStore.setState({
      stage: "edit",
      scriptCollapsed: false,
      scriptFocus: false,
      editSurface: "lanes",
      openSheet: null,
      ...over,
    });
  }

  const clears = () =>
    screen.queryAllByRole("button", { name: "Clear selection" });
  const inBar = (name: string) =>
    clears().filter((button) => button.closest(`[aria-label="${name}"]`));

  it("leaves a words selection to the Script header when the Script is shown", () => {
    seeded();
    render(<EditWorkspace />);
    act(() => useDawStore.getState().setSelection(words, null));
    expect(
      within(screen.getByRole("region", { name: "Script" })).getAllByRole(
        "button",
        { name: "Clear selection" },
      ),
    ).toHaveLength(1);
    expect(clears()).toHaveLength(1);
    expect(inBar("Selection actions")).toHaveLength(0);
    expect(inBar("Edit actions")).toHaveLength(0);
  });

  it("keeps Clear out of the bar while Fix text hides the header's", async () => {
    seeded();
    render(<EditWorkspace />);
    act(() => useDawStore.getState().setSelection(words, null));
    const word = screen.getByRole("button", { name: /^back \(selected\)$/ });
    word.focus();
    await userEvent.keyboard("{F2}");
    expect(screen.getByRole("textbox", { name: /^Fix text/ })).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Cancel fix" }),
    ).toBeInTheDocument();
    expect(clears()).toHaveLength(0);
  });

  it("gives words on the phone Lanes surface a Clear in the dock", () => {
    stubViewportShell("phone");
    seeded();
    render(<EditWorkspace />);
    act(() => useDawStore.getState().setSelection(words, null));
    expect(screen.queryByRole("region", { name: "Script" })).toBeNull();
    expect(inBar("Edit actions")).toHaveLength(1);
    expect(clears()).toHaveLength(1);
  });

  it("shows exactly one Clear for a cross-track range drawn as words", () => {
    seeded();
    render(<EditWorkspace />);
    const project = useDawStore.getState().project;
    const target = project
      ? makeRangeTarget(project, [{ start: 10, end: 15.6 }], ["host", "guest"])
      : null;
    expect(target).not.toBeNull();
    act(() =>
      useDawStore.getState().setSelection(
        {
          kind: "range",
          target: target as NonNullable<typeof target>,
        },
        null,
      ),
    );
    expect(
      within(screen.getByRole("region", { name: "Script" })).getAllByRole(
        "button",
        { name: "Clear selection" },
      ),
    ).toHaveLength(1);
    expect(inBar("Selection actions")).toHaveLength(0);
    expect(clears()).toHaveLength(1);
  });

  it("puts Clear in the bar for a desktop range once the Script is collapsed", () => {
    seeded({ scriptCollapsed: true });
    render(<EditWorkspace />);
    const project = useDawStore.getState().project;
    const target = project
      ? makeRangeTarget(project, [{ start: 10, end: 15.6 }], ["host", "guest"])
      : null;
    act(() =>
      useDawStore.getState().setSelection(
        {
          kind: "range",
          target: target as NonNullable<typeof target>,
        },
        null,
      ),
    );
    expect(inBar("Selection actions")).toHaveLength(1);
    expect(clears()).toHaveLength(1);
  });
});

describe("EditWorkspace with no tracks", () => {
  const SHELLS = ["desktop", "tablet", "phone"] as const;

  function hydrateEmpty(flags: Record<string, unknown> = {}) {
    useDawStore
      .getState()
      .hydrate(PROJECT_PATH, minimalProject({ tracks: [] }));
    useDawStore.setState({
      stage: "edit",
      guestMode: null,
      scriptCollapsed: false,
      scriptFocus: false,
      editSurface: "lanes",
      openSheet: null,
      ...flags,
    });
  }

  function buttonNames() {
    return screen
      .queryAllByRole("button")
      .map((b) => (b.getAttribute("aria-label") ?? b.textContent ?? "").trim());
  }

  function expectOnlyTheDropTarget() {
    const names = buttonNames();
    expect(names).toHaveLength(2);
    expect(names[0]).toMatch(/^Import audio/);
    expect(names[1]).toMatch(/^Record/);
    expect(screen.queryByRole("group", { name: "Tracks" })).toBeNull();
    expect(screen.queryByRole("group", { name: "Timeline view" })).toBeNull();
    expect(screen.queryByRole("region", { name: "Script" })).toBeNull();
    expect(
      screen.queryByRole("separator", { name: "Resize Script" }),
    ).toBeNull();
    expect(screen.queryByRole("toolbar", { name: "Edit actions" })).toBeNull();
    expect(screen.queryByRole("group", { name: "Edit surface" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Mix" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Timeline" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Script" })).toBeNull();
    expect(screen.queryByRole("button", { name: "+" })).toBeNull();
    expect(screen.queryByText(/No transcript yet/)).toBeNull();
    expect(document.querySelector(".edit-script")).toBeNull();
    expect(document.querySelector(".edit-dock")).toBeNull();
    expect(document.querySelector(".track-add-row")).toBeNull();
    expect(screen.getByRole("region", { name: "Start" })).toBeVisible();
  }

  it.each(SHELLS)("renders only the drop target on a %s shell", (shell) => {
    stubViewportShell(shell);
    hydrateEmpty();
    render(<EditWorkspace />);
    expectOnlyTheDropTarget();
  });

  it.each(SHELLS)("ignores a persisted scriptFocus on a %s shell", (shell) => {
    stubViewportShell(shell);
    hydrateEmpty({ scriptFocus: true });
    render(<EditWorkspace />);
    expectOnlyTheDropTarget();
    const column = document.querySelector(".edit-timeline-col");
    expect(column).not.toHaveAttribute("hidden");
    expect(column?.querySelector(".empty-session-target")).not.toBeNull();
    expect(document.querySelector(".edit-workspace--script-focus")).toBeNull();
    expect(document.querySelector(".edit-workspace")).toHaveAttribute(
      "data-state",
      "ingest",
    );
  });

  it.each(SHELLS)(
    "ignores persisted scriptCollapsed and the text surface on a %s shell",
    (shell) => {
      stubViewportShell(shell);
      hydrateEmpty({ scriptCollapsed: true, editSurface: "text" });
      render(<EditWorkspace />);
      expectOnlyTheDropTarget();
    },
  );

  it("shows no stale sheet over the drop target", () => {
    stubViewportShell("phone");
    hydrateEmpty({ openSheet: "tools" });
    render(<EditWorkspace />);
    expectOnlyTheDropTarget();
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("brings the timeline, headers and Script back when the first track lands", () => {
    stubViewportShell("desktop");
    hydrateEmpty();
    render(<EditWorkspace />);
    expectOnlyTheDropTarget();
    act(() => {
      useDawStore
        .getState()
        .hydrate(PROJECT_PATH, minimalProject({ tracks: [sampleTrack()] }));
      useDawStore.setState({ stage: "edit", scriptFocus: false });
    });
    expect(screen.getByRole("group", { name: "Tracks" })).toBeInTheDocument();
    expect(screen.getByRole("region", { name: "Script" })).toBeInTheDocument();
    expect(screen.queryByRole("region", { name: "Start" })).toBeNull();
  });

  it("moves focus to the Edit body when the first track lands", () => {
    stubViewportShell("desktop");
    hydrateEmpty();
    render(
      <main id="stage-body" tabIndex={-1}>
        <EditWorkspace />
      </main>,
    );
    screen.getByRole("button", { name: /^Import audio/ }).focus();
    act(() => {
      useDawStore
        .getState()
        .hydrate(PROJECT_PATH, minimalProject({ tracks: [sampleTrack()] }));
      useDawStore.setState({ stage: "edit", scriptFocus: false });
    });
    expect(document.getElementById("stage-body")).toHaveFocus();
  });

  it("returns focus to Import audio when the last track is removed", () => {
    stubViewportShell("desktop");
    hydrateWithTracks();
    render(<EditWorkspace />);
    screen.getByRole("button", { name: "Deselect all tracks" }).focus();
    act(() => {
      useDawStore
        .getState()
        .hydrate(PROJECT_PATH, minimalProject({ tracks: [] }));
      useDawStore.setState({ stage: "edit" });
    });
    expect(screen.getByRole("button", { name: /^Import audio/ })).toHaveFocus();
  });

  it("returns focus to Import audio when the last track is removed on a phone", () => {
    stubViewportShell("phone");
    hydrateWithTracks();
    render(<EditWorkspace />);
    const owner = document.querySelector<HTMLElement>(
      ".edit-workspace--phone button",
    );
    if (!owner) throw new Error("no phone control to focus");
    owner.focus();
    expect(owner).toHaveFocus();
    act(() => {
      useDawStore
        .getState()
        .hydrate(PROJECT_PATH, minimalProject({ tracks: [] }));
      useDawStore.setState({ stage: "edit" });
    });
    expect(screen.getByRole("button", { name: /^Import audio/ })).toHaveFocus();
  });

  it("leaves focus alone when it sits outside the workspace", () => {
    stubViewportShell("desktop");
    hydrateEmpty();
    render(
      <>
        <button type="button">Elsewhere</button>
        <EditWorkspace />
      </>,
    );
    screen.getByRole("button", { name: "Elsewhere" }).focus();
    act(() => {
      useDawStore
        .getState()
        .hydrate(PROJECT_PATH, minimalProject({ tracks: [sampleTrack()] }));
      useDawStore.setState({ stage: "edit", scriptFocus: false });
    });
    expect(screen.getByRole("button", { name: "Elsewhere" })).toHaveFocus();
  });

  it.each(SHELLS)(
    "disables Record with its reason for a guest Editor on a %s shell",
    (shell) => {
      stubViewportShell(shell);
      useDawStore
        .getState()
        .hydrate("share:review-token", minimalProject({ tracks: [] }));
      useDawStore.setState({
        stage: "edit",
        guestMode: "edit",
        shareCapabilities: ["edit"],
      });
      render(<EditWorkspace />);
      const record = screen.getByRole("button", { name: /^Record/ });
      expect(record).toHaveAttribute("aria-disabled", "true");
      expect(record).toHaveTextContent("Not available on this link");
      expect(
        screen.getByRole("button", { name: /^Import audio/ }),
      ).toBeVisible();
    },
  );

  it("keeps Record live for the host", () => {
    stubViewportShell("desktop");
    hydrateEmpty();
    render(<EditWorkspace />);
    expect(screen.getByRole("button", { name: /^Record/ })).not.toHaveAttribute(
      "aria-disabled",
    );
  });

  it("resets a persisted text surface to lanes on a phone", () => {
    stubViewportShell("phone");
    hydrateEmpty({ editSurface: "text" });
    render(<EditWorkspace />);
    expect(useDawStore.getState().editSurface).toBe("lanes");
  });
});

setProjectAnnotations(preview);

const mounted: HTMLElement[] = [];
afterEach(() => {
  for (const el of mounted.splice(0)) el.remove();
});

async function show(story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  mounted.push(canvasElement);
  await story.run({ canvasElement });
  return { canvasElement, canvas: within(canvasElement) };
}

const S = composeStories(workspaceStories);

describe("EditWorkspace stories", { timeout: 20_000 }, () => {
  it("keeps the zoom across a visit to another stage", async () => {
    const { canvas, canvasElement } = await show(S.Desktop);
    await userEvent.click(canvas.getByRole("button", { name: "Zoom in" }));
    const zoomed = useDawStore.getState().zoomPxPerSec;
    const stages = canvas.getAllByRole("tablist", { name: "Stages" })[0];
    if (!stages) throw new Error("Expected Stages tablist");
    await userEvent.click(within(stages).getByRole("tab", { name: /Review/ }));
    await waitFor(() =>
      expect(canvasElement.querySelector(".timeline-scroll")).toBeNull(),
    );
    await userEvent.click(within(stages).getByRole("tab", { name: /Edit/ }));
    await waitFor(() =>
      expect(canvasElement.querySelector(".timeline-scroll")).not.toBeNull(),
    );
    expect(useDawStore.getState().zoomPxPerSec).toBe(zoomed);
    expect(useDawStore.getState().userZoomed).toBe(true);
  });

  it("opens the View popover in place, not as a sheet", async () => {
    await show(S.EyePopover);
    const popover = await screen.findByRole("dialog", {
      name: "View options",
    });
    expect(useDawStore.getState().openSheet).toBeNull();
    for (const name of ["Display options", "Waveform scale"])
      await waitFor(() =>
        expect(within(popover).getByRole("group", { name })).toBeVisible(),
      );
  });

  it("titles the Inspector card with the clip's track and span", async () => {
    const { canvas } = await show(S.InspectorOnClip);
    const card = canvas.getByRole("dialog", { name: "Inspector" });
    expect(card).toBeVisible();
    expect(
      within(card).getByRole("heading", {
        name: /^Mira · \d\d:\d\d\.\d{3} to \d\d:\d\d\.\d{3}$/,
        level: 2,
      }),
    ).toBeVisible();
    expect(within(card).getByRole("button", { name: "Close" })).toBeVisible();
  });

  it("offers Cut on a range without opening the Inspector", async () => {
    const { canvas } = await show(S.WithActionBar);
    const bar = canvas.getByRole("toolbar", { name: "Selection actions" });
    expect(bar).toBeVisible();
    expect(within(bar).getByRole("button", { name: "Cut" })).toBeVisible();
    expect(canvas.queryByRole("dialog")).toBeNull();
  });

  it("says why a seam cannot be kept", async () => {
    const { canvas } = await show(S.SeamKeepBlocked);
    const bar = canvas.getByRole("toolbar", { name: "Selection actions" });
    expect(
      within(bar).getByRole("button", { name: "Keep" }),
    ).toHaveAccessibleDescription("Restore the later cut first");
    expect(within(bar).getByText("Restore the later cut first")).toBeVisible();
  });

  it("leaves the Script toggle unpressed while collapsed", async () => {
    const { canvas } = await show(S.ScriptCollapsed);
    expect(
      canvas.getByRole("button", { name: "Show or hide Script" }),
    ).toHaveAttribute("aria-pressed", "false");
  });

  it("lets an Editor guest fit the session width", async () => {
    const { canvas } = await show(S.GuestEditor);
    expect(
      canvas.getByRole("button", { name: "Fit session width" }),
    ).toBeEnabled();
  });
});
