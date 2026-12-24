import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { RecentProject } from "../../api";
import { listRecentProjects } from "../../api";
import { playPendingPreview } from "../../audio/pendingPreview";
import { COMMANDS } from "../../commands/catalog";
import { registerCommand } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { resetTouchSeenForTests } from "../../hooks/useTouchCapable";
import { matchKeymapCommand } from "../../keymap/registry";
import {
  _resetKeymapOverridesForTests,
  getKeymapOverride,
  setKeymapOverride,
} from "../../keymap/remaps";
import { useRecordHostStore } from "../../record/hostStore";
import { submitHostRecordTransport } from "../../record/hostTransport";
import { shareProjectKey } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { presenceProjectInitial } from "../../state/presenceSlice";
import { emptyProgramSession } from "../../state/programSessionSlice";
import { DawProvider } from "../../state/store";
import { recordAt } from "../../test/at";
import { setChrome } from "../../test/chrome";
import { waitForDialogFocus } from "../../test/dialogFocus";
import {
  minimalProject,
  pendingEditView,
  recordSnapshot,
  sessionClient,
  sessionRoster,
} from "../../test/fixtures";
import { stubMatchMedia } from "../../test/matchMedia";
import { programCamera, programView } from "../../test/programFixtures";
import { stubViewportShell } from "../../test/viewportShell";
import { useShellAttributes } from "../frame/useShellAttributes";
import { CommandPalette } from "./CommandPalette";

vi.mock("../../record/hostTransport", () => ({
  submitHostRecordTransport: vi.fn(),
}));

const ctxOverride = vi.hoisted(() => ({
  value: null as Record<string, unknown> | null,
}));

vi.mock("../../audio/pendingPreview", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../audio/pendingPreview")>()),
  playPendingPreview: vi.fn(async () => ({ status: "ok" })),
}));

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  listRecentProjects: vi.fn(),
}));

// Lets a test close a gate after the palette built its rows, without a re-render.
vi.mock("../../commands/context", async (importOriginal) => {
  const actual =
    await importOriginal<typeof import("../../commands/context")>();
  return {
    ...actual,
    buildCommandContext: (
      ...args: Parameters<typeof actual.buildCommandContext>
    ) => ({
      ...actual.buildCommandContext(...args),
      ...ctxOverride.value,
    }),
  };
});

const recentProject: RecentProject = {
  path: "/p/Gala",
  name: "Gala",
  opened_at: "",
  edited_at: null,
  duration_sec: null,
  stage: "edit",
  chip: { text: "Ready", state: "ready" },
  peaks: [],
  folder_missing: false,
};

function renderPalette(path = "/tmp/p.json", scope?: "home") {
  return render(
    <DawProvider projectPath={path} initialProject={minimalProject()}>
      <CommandPalette scope={scope} />
    </DawProvider>,
  );
}

const STAGE_ROW_LABELS = [
  "Go to Deliver",
  "Go to Edit",
  "Go to Prepare",
  "Go to Record",
  "Go to Review",
  "Take the hand-off",
];

describe("CommandPalette", () => {
  beforeEach(() => {
    ctxOverride.value = null;
    vi.mocked(listRecentProjects).mockReset();
    vi.mocked(listRecentProjects).mockResolvedValue([]);
    localStorage.clear();
    registerDawCommands();
    useDawStore.getState().hydrate("/tmp/p.json", minimalProject());
    useDawStore.getState().setCommandPaletteOpen(true);
    setChrome({ exportRequested: false });
    resetTouchSeenForTests();
    useDawStore.setState({
      stage: "edit",
      pointerKind: "fine",
      statusAnnouncement: "",
      ...presenceProjectInitial(),
    });
  });

  afterEach(() => {
    useDawStore.setState(presenceProjectInitial());
    vi.unstubAllGlobals();
  });

  describe("focus on open by pointer kind", () => {
    it("focuses Close, not Search, when the last pointer was touch", async () => {
      useDawStore.setState({ pointerKind: "coarse" });
      useDawStore.getState().setCommandPaletteOpen(false);
      renderPalette();
      act(() => useDawStore.getState().setCommandPaletteOpen(true));
      await waitForDialogFocus();
      expect(screen.getByRole("button", { name: "Close" })).toHaveFocus();
      expect(
        screen.getByRole("combobox", { name: "Search commands" }),
      ).not.toHaveFocus();
    });

    it("focuses Search when the last pointer was fine", async () => {
      useDawStore.setState({ pointerKind: "fine" });
      useDawStore.getState().setCommandPaletteOpen(false);
      renderPalette();
      act(() => useDawStore.getState().setCommandPaletteOpen(true));
      await waitForDialogFocus();
      expect(
        screen.getByRole("combobox", { name: "Search commands" }),
      ).toHaveFocus();
    });
  });

  it("draws key hints for a fine pointer and none for a coarse one", () => {
    const { unmount } = renderPalette();
    expect(
      screen
        .getByRole("dialog", { name: "Commands and shortcuts" })
        .querySelector("kbd"),
    ).not.toBeNull();
    unmount();
    useDawStore.setState({ pointerKind: "coarse" });
    renderPalette();
    expect(
      screen
        .getByRole("dialog", { name: "Commands and shortcuts" })
        .querySelector("kbd"),
    ).toBeNull();
  });

  it("lists keyed and keyless catalog commands together", () => {
    renderPalette();
    expect(
      screen.getByRole("dialog", { name: "Commands and shortcuts" }),
    ).toBeTruthy();
    expect(
      screen.getByRole("option", { name: /^Fit session width \\/ }),
    ).toBeTruthy();
    expect(screen.getByRole("option", { name: /^Show cut away/ })).toBeTruthy();
  });

  it("omits argument-only and context-only commands", () => {
    renderPalette();
    for (const label of [
      "Seek playhead",
      recordAt(COMMANDS, "transport.audition").label,
      "Follow",
      "Resolve comment",
      "Reorder track",
      "Move clips",
      "Switch editor tab",
      "Switch phone mode",
      "Correct transcript",
      "Select transcript range",
      "Trim clip edge",
      "Roll clip join",
      "Set clip fade",
      "Focus edit boundary",
      "Focus cut-away word",
    ]) {
      expect(
        screen.queryByRole("option", {
          name: (name) => name === label || name.startsWith(`${label} `),
        }),
      ).toBeNull();
    }
  });

  it("finds a command by search, closes, and runs it", async () => {
    const user = userEvent.setup();
    renderPalette();
    await waitForDialogFocus();
    await user.keyboard("show cut away{Enter}");
    expect(useDawStore.getState().chrome.commandPaletteOpen).toBe(false);
    await waitFor(() =>
      expect(useDawStore.getState().showCutAwayUtterances).toBe(true),
    );
  });

  it("closes the palette and goes to Deliver to export, never stacked", async () => {
    const user = userEvent.setup();
    renderPalette();
    await waitForDialogFocus();
    await user.keyboard("export deliv");
    await user.click(
      screen.getByRole("option", { name: /^Export deliverables…/ }),
    );
    expect(useDawStore.getState().chrome.commandPaletteOpen).toBe(false);
    await waitFor(() =>
      expect(useDawStore.getState().chrome.exportRequested).toBe(true),
    );
    expect(useDawStore.getState().stage).toBe("deliver");
  });

  it("remaps a key with Tab and Enter, shows it in the row, and restores the default when emptied", async () => {
    const user = userEvent.setup();
    renderPalette();
    await waitForDialogFocus();
    await user.type(screen.getByRole("combobox"), "Fit session width");
    await user.keyboard("{Tab}Q{Enter}");
    expect(getKeymapOverride("view.fit")).toEqual(["Q"]);
    expect(
      screen.getByRole("option", { name: /^Fit session width/ }),
    ).toHaveTextContent(/Q/);
    await user.keyboard("{Tab}{Enter}");
    expect(getKeymapOverride("view.fit")).toEqual(["Q"]);
    await user.keyboard("{Tab}Q{Backspace}{Enter}");
    expect(getKeymapOverride("view.fit")).toBeUndefined();
  });

  describe("a remap typed as a chord", () => {
    beforeEach(() => _resetKeymapOverridesForTests());
    afterEach(() => _resetKeymapOverridesForTests());

    async function remap(row: string, typed: string) {
      const user = userEvent.setup();
      renderPalette();
      await waitForDialogFocus();
      await user.type(screen.getByRole("combobox"), row);
      const name = new RegExp(`^${row} (Edit|Transport)`);
      for (
        let i = 0;
        i < 8 &&
        !screen.getByRole("option", { name }).matches('[aria-selected="true"]');
        i++
      ) {
        await user.keyboard("{ArrowDown}");
      }
      await user.keyboard("{Tab}");
      await user.type(
        screen.getByRole("textbox", { name: `Remap ${row}` }),
        `${typed}{Enter}`,
      );
    }

    it.each([
      ["Split", "edit.split", "z", "z", "view.zoomToSelection"],
      ["Split", "edit.split", "Shift+Z", "Z", "view.zoomToSelection"],
      ["Split", "edit.split", " shift + z ", "z", "view.zoomToSelection"],
      ["Split", "edit.split", "Mod+Shift+Z", "Z", "view.zoomToSelection"],
      ["Split", "edit.split", "Shift+space", "space", "transport.togglePlay"],
      ["Split", "edit.split", "Mod++", "+", "view.zoomIn"],
      ["Split at playhead", "edit.bladeCut", "e", "e", "export.deliverables"],
      ["Split at playhead", "edit.bladeCut", "Ctrl+C", "C", "edit.copy"],
    ])(
      "refuses a taken chord: %s (%s) typed %j",
      async (row, id, typed, key, holder) => {
        await remap(row, typed);
        expect(getKeymapOverride(id)).toBeUndefined();
        expect(useDawStore.getState().statusAnnouncement).toBe(
          `${key} is already ${COMMANDS[holder]?.label}`,
        );
      },
    );

    it.each([
      ["Split at playhead", "edit.bladeCut", "r", "r"],
      ["Split", "edit.split", "v", "v"],
      ["Split", "edit.split", "Shift+Q", "Q"],
    ])(
      "accepts a free chord: %s (%s) typed %j",
      async (row, id, typed, key) => {
        await remap(row, typed);
        expect(getKeymapOverride(id)).toEqual([key]);
      },
    );
  });

  function expectNotice(text: string) {
    expect(within(screen.getByRole("dialog")).getByText(text)).toHaveAttribute(
      "aria-live",
      "polite",
    );
  }

  describe("restoring a default key", () => {
    beforeEach(() => _resetKeymapOverridesForTests());
    afterEach(() => _resetKeymapOverridesForTests());

    async function restore(row: string) {
      const user = userEvent.setup();
      renderPalette();
      await waitForDialogFocus();
      await user.type(screen.getByRole("combobox"), row);
      const name = new RegExp(`^${row} (Edit|View|Interface|App)`);
      for (
        let i = 0;
        i < 8 &&
        !screen.getByRole("option", { name }).matches('[aria-selected="true"]');
        i++
      ) {
        await user.keyboard("{ArrowDown}");
      }
      await user.keyboard("{Tab}");
      const field = screen.getByRole("textbox", { name: `Remap ${row}` });
      await user.type(field, "x");
      await user.clear(field);
      await user.keyboard("{Enter}");
    }

    it("refuses while another command holds the default, and names it", async () => {
      setKeymapOverride("edit.split", ["Q"]);
      setKeymapOverride("view.zoomToSelection", ["S"]);
      await restore("Split");
      expect(getKeymapOverride("edit.split")).toEqual(["Q"]);
      expectNotice(
        "S is already Zoom to selection. Change that key first, then restore",
      );
    });

    it("lets the named command be remapped while it is unavailable", async () => {
      setKeymapOverride("edit.split", ["Q"]);
      setKeymapOverride("edit.hearBefore", ["S"]);
      await restore("Split");
      const search = screen.getByRole("combobox");
      await userEvent.clear(search);
      await userEvent.type(search, "Hear before");
      expect(
        screen.getByRole("option", { name: /^Hear before/ }),
      ).toHaveAttribute("aria-disabled", "true");
      await userEvent.keyboard("{Tab}Y{Enter}");
      expect(getKeymapOverride("edit.hearBefore")).toEqual(["Y"]);
    });

    it("says where to change the key when the named command is not listed", async () => {
      setKeymapOverride("edit.split", ["Q"]);
      setKeymapOverride("video.grid", ["S"]);
      await restore("Split");
      expectNotice(
        "S is already Switch to a grid. Open a project that lists that command, change its key, then restore",
      );
    });

    it("refuses More's default once Playback speed was moved onto it without Shift", async () => {
      setKeymapOverride("edit.more", ["Q"]);
      setKeymapOverride("transport.cyclePlaybackSpeed", ["."]);
      await restore("More");
      expect(getKeymapOverride("edit.more")).toEqual(["Q"]);
      expectNotice(
        ". is already Playback speed. Change that key first, then restore",
      );
    });

    it.each([
      ["Split", "edit.split"],
      ["Mute", "edit.mute"],
    ])("restores %s when its default is free", async (row, id) => {
      setKeymapOverride(id, ["Q"]);
      await restore(row);
      expect(getKeymapOverride(id)).toBeUndefined();
    });
  });

  describe("a typed remap", () => {
    beforeEach(() => _resetKeymapOverridesForTests());
    afterEach(() => _resetKeymapOverridesForTests());

    async function typeRemap(typed: string) {
      const user = userEvent.setup();
      renderPalette();
      await waitForDialogFocus();
      await user.type(screen.getByRole("combobox"), "Deselect all tracks");
      await user.keyboard("{Tab}");
      await user.type(
        screen.getByRole("textbox", { name: "Remap Deselect all tracks" }),
        `${typed}{Enter}`,
      );
    }

    const fires = (key: string) =>
      matchKeymapCommand(
        {
          key,
          code: "",
          ctrlKey: true,
          metaKey: false,
          altKey: false,
          shiftKey: true,
        },
        false,
      )?.id;
    const row = () =>
      screen.getByRole("option", { name: /^Deselect all tracks/ });

    it("replaces the key on an ordinary remap, with no warning", async () => {
      await typeRemap("Y");
      expect(getKeymapOverride("track.deselectAll")).toEqual(["Y"]);
      expect(useDawStore.getState().statusAnnouncement).toBeFalsy();
      expect(fires("Y")).toBe("track.deselectAll");
      expect(fires("A")).toBeUndefined();
    });

    it("keeps the working key beside one that Shift may keep from firing", async () => {
      await typeRemap("1");
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Deselect all tracks keeps Ctrl+Shift+A, also takes Ctrl+Shift+1, which may not fire with its Shift rule on this keyboard",
      );
      expect(row()).toHaveTextContent("Ctrl+Shift+A or Ctrl+Shift+1");
      expect(fires("A")).toBe("track.deselectAll");
      expect(fires("1")).toBe("track.deselectAll");

      vi.resetModules();
      const reloaded = await import("../../keymap/remaps");
      expect(reloaded.getKeymapOverride("track.deselectAll")).toEqual([
        "A",
        "1",
      ]);

      await userEvent.keyboard("{Tab}Y{Enter}");
      expect(getKeymapOverride("track.deselectAll")).toEqual(["Y"]);
      expect(fires("A")).toBeUndefined();
      expect(fires("1")).toBeUndefined();
    });

    it("keeps a remapped key, and swaps out the earlier doubtful one", async () => {
      setKeymapOverride("track.deselectAll", ["Y", "2"]);
      await typeRemap("1");
      expect(getKeymapOverride("track.deselectAll")).toEqual(["Y", "1"]);
    });

    it("falls back to the default beside a lone doubtful key", async () => {
      setKeymapOverride("track.deselectAll", ["2"]);
      await typeRemap("1");
      expect(getKeymapOverride("track.deselectAll")).toEqual(["A", "1"]);
    });

    it("leaves the key as it is on a half-typed chord and says why", async () => {
      setKeymapOverride("track.deselectAll", ["Y"]);
      await typeRemap("Shift+");
      expect(getKeymapOverride("track.deselectAll")).toEqual(["Y"]);
      expectNotice("Shift+ has no key, so nothing changed");
    });

    it("leaves a default another command took with that command", async () => {
      setKeymapOverride("track.deselectAll", ["2"]);
      setKeymapOverride("history.redo", ["A"]);
      await typeRemap("1");
      expect(getKeymapOverride("track.deselectAll")).toEqual(["1"]);
      expect(fires("A")).toBe("history.redo");
      expectNotice(
        "Deselect all tracks takes Ctrl+Shift+1, which may not fire with its Shift rule on this keyboard. A is already Redo",
      );
    });

    it("says in the dialog what it did about a doubtful key", async () => {
      await typeRemap("1");
      expectNotice(
        "Deselect all tracks keeps Ctrl+Shift+A, also takes Ctrl+Shift+1, which may not fire with its Shift rule on this keyboard",
      );
    });
  });

  describe("on a project with cameras", () => {
    function renderVideoPalette() {
      const video = programView({
        mode: "manual",
        cameras: [programCamera("cam-1"), programCamera("cam-2")],
        shots: [],
      });
      render(
        <DawProvider
          projectPath="/tmp/p.json"
          initialProject={minimalProject({ video })}
        >
          <CommandPalette />
        </DawProvider>,
      );
      act(() =>
        useDawStore
          .getState()
          .setProgramSession(emptyProgramSession("/tmp/p.json")),
      );
    }

    it("lists a Video group with Switch to camera", async () => {
      renderVideoPalette();
      await waitForDialogFocus();
      await userEvent.type(screen.getByRole("combobox"), "Switch to camera");
      expect(
        screen.getByRole("option", { name: /^Switch to camera/ }),
      ).toBeInTheDocument();
    });

    it("says the 1-9 keys are fixed in place of a remap field", async () => {
      const user = userEvent.setup();
      renderVideoPalette();
      await waitForDialogFocus();
      await user.type(screen.getByRole("combobox"), "Switch to camera");
      await user.keyboard("{Tab}");
      expect(
        screen.getByDisplayValue(
          "Follows the camera order and can't be changed",
        ),
      ).toHaveAttribute("readonly");
      expect(screen.queryByRole("textbox", { name: /^Remap/ })).toBeNull();
      expect(getKeymapOverride("video.switchAngle")).toBeUndefined();
      await user.keyboard("{Enter}");
      expect(
        screen.queryByDisplayValue(
          "Follows the camera order and can't be changed",
        ),
      ).toBeNull();
    });
  });

  it("closes on Escape", async () => {
    renderPalette();
    await waitForDialogFocus();
    await userEvent.keyboard("{Escape}");
    expect(useDawStore.getState().chrome.commandPaletteOpen).toBe(false);
  });

  it("keeps Tab focus inside the panel", async () => {
    const user = userEvent.setup();
    render(
      <div>
        <div data-daw-app-chrome>
          <button type="button">Chrome target</button>
        </div>
        <DawProvider
          projectPath="/tmp/p.json"
          initialProject={minimalProject()}
        >
          <CommandPalette />
        </DawProvider>
      </div>,
    );
    await waitForDialogFocus();
    await user.tab();
    expect(
      document.activeElement?.closest(".command-palette-panel"),
    ).toBeTruthy();
    expect(
      screen.queryByRole("button", { name: "Chrome target" }),
    ).not.toHaveFocus();
  });

  it("does not repeat a refusal the command already announced", async () => {
    const raw = "Reorder failed: set PODCAST_MCP_FFMPEG to its bin executable.";
    registerCommand("view.fit", async () => {
      useDawStore.getState().announceStatus(raw, { tone: "error" });
      return { status: "disabled", reason: raw, told: true };
    });
    const before = useDawStore.getState().statusAnnouncementSeq;
    renderPalette();
    await userEvent
      .setup()
      .click(screen.getByRole("option", { name: /^Fit session width \\/ }));
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncementSeq).toBe(before + 1),
    );
    await new Promise((r) => setTimeout(r, 20));
    const state = useDawStore.getState();
    expect(state.statusAnnouncementSeq).toBe(before + 1);
    expect(state.feedbackToast).toMatchObject({
      tone: "error",
      message:
        "Reorder failed. Try again, or report a problem from Commands and shortcuts.",
    });
  });

  async function runFit(
    handler: Parameters<typeof registerCommand>[1],
  ): Promise<void> {
    registerCommand("view.fit", handler);
    renderPalette();
    await userEvent
      .setup()
      .click(screen.getByRole("option", { name: /^Fit session width \\/ }));
    await new Promise((r) => setTimeout(r, 20));
  }

  it("tells a command that throws instead of leaving the rejection unhandled", async () => {
    registerCommand("view.fit", async () => {
      throw new Error("server is down");
    });
    renderPalette();
    await userEvent
      .setup()
      .click(screen.getByRole("option", { name: /^Fit session width \\/ }));
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toBe(
        "Fit session width failed: server is down",
      ),
    );
  });

  it("shows the refusal a command returns even when it announced something else", async () => {
    await runFit(async () => {
      useDawStore.getState().announceStatus("first");
      return { status: "disabled", reason: "SECOND never spoken" };
    });
    expect(useDawStore.getState().feedbackToast?.message).toBe(
      "SECOND never spoken",
    );
  });

  it("says B's hint calmly when run from the palette", async () => {
    renderPalette();
    await userEvent
      .setup()
      .click(screen.getByRole("option", { name: /^Hear after/ }));
    await waitFor(() =>
      expect(useDawStore.getState().feedbackToast?.message).toBe(
        "Select a suggestion to hear it applied.",
      ),
    );
    expect(useDawStore.getState().feedbackToast?.tone).toBe("status");
  });

  it("keeps a failed preview of B red when run from the palette", async () => {
    useDawStore.setState({
      project: {
        ...minimalProject(),
        pending_edits: [pendingEditView({ id: "pending-1" })],
      },
      selection: { kind: "pending", id: "pending-1", trackId: "mira-voice" },
    });
    vi.mocked(playPendingPreview).mockResolvedValueOnce({
      status: "disabled",
      reason: "This share cannot play audio",
    });
    renderPalette();
    await userEvent
      .setup()
      .click(screen.getByRole("option", { name: /^Hear after/ }));
    await waitFor(() =>
      expect(useDawStore.getState().feedbackToast?.message).toBe(
        "This share cannot play audio",
      ),
    );
    expect(useDawStore.getState().feedbackToast?.tone).toBe("error");
  });

  it("keeps the words of a failure the command told itself", async () => {
    await runFit(async () => {
      useDawStore
        .getState()
        .announceStatus("Fit failed: no tracks", { tone: "error" });
      return { status: "disabled", reason: "no tracks", told: true };
    });
    expect(useDawStore.getState().feedbackToast?.message).toBe(
      "Fit failed: no tracks",
    );
    expect(useDawStore.getState().feedbackToast?.tone).toBe("error");
  });

  it("shows the refusal of a silent command when an unrelated announcement lands meanwhile", async () => {
    await runFit(async () => {
      await Promise.resolve();
      useDawStore
        .getState()
        .announceStatus("Export: running", { toast: false });
      return { status: "disabled", reason: "Nothing selected" };
    });
    expect(useDawStore.getState().feedbackToast?.message).toBe(
      "Nothing selected",
    );
  });

  it("keeps a standing Undo toast when a refusal was already spoken without a toast", async () => {
    useDawStore
      .getState()
      .announceStatus("Moved clips", { undo: "h-1" as never });
    const standing = useDawStore.getState().feedbackToast;
    const before = useDawStore.getState().statusAnnouncementSeq;
    await runFit(async () => {
      useDawStore.getState().announceStatus("Can't undo: it changed.", {
        toast: false,
        tone: "error",
      });
      return {
        status: "disabled",
        reason: "Can't undo: it changed.",
        told: true,
      };
    });
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(before + 1);
    expect(useDawStore.getState().feedbackToast).toBe(standing);
  });

  it("lists chapters and a click seeks there through the registry", async () => {
    const seen: unknown[] = [];
    registerCommand("transport.seek", (args) => {
      seen.push(args);
      return { status: "ok" };
    });
    renderPalette();
    act(() =>
      useDawStore.setState({
        project: {
          ...minimalProject(),
          chapters: [{ time: 12, title: "Cold open" }],
        },
      }),
    );
    expect(screen.getByRole("group", { name: "Chapters" })).toBeTruthy();
    await userEvent
      .setup()
      .click(screen.getByRole("option", { name: /^Cold open/ }));
    expect(seen).toEqual([{ sec: 12 }]);
    expect(useDawStore.getState().chrome.commandPaletteOpen).toBe(false);
  });

  it("lists Stages and Help as groups, and a stage row switches stage through the registry", async () => {
    renderPalette();
    expect(
      within(screen.getByRole("group", { name: "Stages" }))
        .getAllByRole("option")
        .map((o) => o.textContent?.match(/^(Go to \w+|Take the hand-off)/)?.[0])
        .sort(),
    ).toEqual(STAGE_ROW_LABELS);
    expect(
      within(screen.getByRole("group", { name: "Help" })).getByRole("option", {
        name: /^Report a problem…/,
      }),
    ).toBeTruthy();
    expect(
      within(screen.getByRole("group", { name: "Navigation" })).queryByRole(
        "option",
        { name: /Go to Deliver/ },
      ),
    ).toBeNull();
    await userEvent
      .setup()
      .click(screen.getByRole("option", { name: /^Go to Deliver/ }));
    expect(useDawStore.getState().chrome.commandPaletteOpen).toBe(false);
    await waitFor(() => expect(useDawStore.getState().stage).toBe("deliver"));
  });

  describe("Gestures group", () => {
    const rowNames = () =>
      within(screen.getByRole("group", { name: "Gestures" }))
        .getAllByRole("listitem")
        .map(
          (row) =>
            row.querySelector(".command-palette-gesture-name")?.textContent,
        );
    const touchPointerdown = () =>
      act(() => {
        const event = new Event("pointerdown", { bubbles: true });
        Object.defineProperty(event, "pointerType", { value: "touch" });
        window.dispatchEvent(event);
      });
    beforeEach(() => {
      resetTouchSeenForTests();
      useDawStore.setState({ shellBreakpoint: "phone" });
    });

    it("shows on a coarse device whatever the last pointer was", () => {
      stubMatchMedia(true);
      useDawStore.setState({ pointerKind: "fine" });
      renderPalette();
      expect(rowNames()).toContain("Two-finger tap");
    });

    it("ignores the last pointer on a device that is not touch", () => {
      stubMatchMedia(false);
      useDawStore.setState({ pointerKind: "coarse" });
      renderPalette();
      expect(screen.queryByRole("group", { name: "Gestures" })).toBeNull();
    });

    it("appears after a touch pointerdown on a device that reports no touch", () => {
      stubMatchMedia(false);
      renderPalette();
      expect(screen.queryByRole("group", { name: "Gestures" })).toBeNull();
      touchPointerdown();
      expect(rowNames()).toContain("Pinch");
    });

    it("lists the Home gestures on Home, the row-layout swipe only on that layout", () => {
      stubMatchMedia(true);
      const { unmount } = render(
        <DawProvider
          projectPath="/tmp/p.json"
          initialProject={minimalProject()}
        >
          <CommandPalette scope="home" />
        </DawProvider>,
      );
      expect(rowNames()).toEqual(["Hold a project"]);
      unmount();
      render(
        <DawProvider
          projectPath="/tmp/p.json"
          initialProject={minimalProject()}
        >
          <CommandPalette scope="home" homeRowLayout />
        </DawProvider>,
      );
      expect(rowNames()).toEqual(["Hold a project", "Swipe left on a project"]);
    });

    it("lists Two-finger tap on a phone host and not on a tablet", () => {
      stubMatchMedia(true);
      const { unmount } = renderPalette();
      expect(rowNames()).toContain("Two-finger tap");
      unmount();
      act(() => useDawStore.setState({ shellBreakpoint: "tablet" }));
      renderPalette();
      expect(rowNames()).not.toContain("Two-finger tap");
      expect(rowNames()).not.toContain("Swipe up on a Review card");
    });

    it("leaves Swipe right on a comment out for an Editor link", () => {
      stubMatchMedia(true);
      render(
        <DawProvider
          projectPath={shareProjectKey("tok")}
          initialProject={minimalProject()}
          guestMode="edit"
          shareCapabilities={[
            "play",
            "view",
            "comment",
            "reply",
            "action",
            "suggest",
            "edit",
          ]}
        >
          <CommandPalette />
        </DawProvider>,
      );
      act(() => useDawStore.setState({ shellBreakpoint: "phone" }));
      expect(rowNames()).toContain("Double-tap a word");
      expect(rowNames()).not.toContain("Swipe right on a comment");
    });
  });

  it("hides Projects, People and Chapters when there is no data", () => {
    renderPalette();
    for (const name of ["Projects", "People", "Chapters", "Recent"]) {
      expect(screen.queryByRole("group", { name })).toBeNull();
    }
  });

  it("remembers what ran and shows it as Recent on the next open", async () => {
    registerCommand("view.fit", () => ({ status: "ok" }));
    const user = userEvent.setup();
    renderPalette();
    await user.click(
      screen.getByRole("option", { name: /^Fit session width \\/ }),
    );
    expect(
      JSON.parse(localStorage.getItem("sharecut.palette.recent.v1") ?? "[]"),
    ).toEqual(["view.fit"]);
    useDawStore.getState().setCommandPaletteOpen(true);
    const recent = await screen.findByRole("group", { name: "Recent" });
    expect(
      within(recent).getByRole("option", { name: /^Fit session width \\/ }),
    ).toBeTruthy();
  });

  it("remembers a stage command as Recent without repeating it in Stages", async () => {
    const user = userEvent.setup();
    renderPalette();
    await user.click(screen.getByRole("option", { name: /^Go to Edit/ }));
    expect(
      JSON.parse(localStorage.getItem("sharecut.palette.recent.v1") ?? "[]"),
    ).toEqual(["stage.edit"]);
    act(() => useDawStore.getState().setCommandPaletteOpen(true));
    const recent = await screen.findByRole("group", { name: "Recent" });
    expect(
      within(recent).getAllByRole("option", { name: /^Go to Edit/ }),
    ).toHaveLength(1);
    expect(
      within(screen.getByRole("group", { name: "Stages" }))
        .getAllByRole("option")
        .map((o) => o.textContent?.match(/^(Go to \w+|Take the hand-off)/)?.[0])
        .sort(),
    ).toEqual(STAGE_ROW_LABELS);
    const ids = screen.getAllByRole("option").map((o) => o.id);
    expect(new Set(ids).size).toBe(ids.length);
  });

  it("shows the Help row enabled for the host and disabled with its reason on a review link", () => {
    const { unmount } = renderPalette();
    expect(
      screen.getByRole("option", { name: /^Report a problem…/ }),
    ).not.toHaveAttribute("aria-disabled");
    unmount();
    useDawStore
      .getState()
      .hydrate("share:tok", minimalProject(), "view", ["play"]);
    useDawStore.getState().setCommandPaletteOpen(true);
    renderPalette("share:tok");
    const row = screen.getByRole("option", { name: /^Report a problem…/ });
    expect(row).toHaveAttribute("aria-disabled", "true");
    expect(row.textContent).toMatch(/host/i);
  });

  describe("record room commands", () => {
    const lobby = recordSnapshot({ session_id: "room1", state: "lobby" });

    beforeEach(() => {
      useRecordHostStore.setState({
        connected: true,
        recordSettled: true,
        snapshot: null,
        recordAttachFailed: false,
        micLive: false,
      });
    });

    afterEach(() => {
      useRecordHostStore.setState({
        connected: false,
        snapshot: null,
        recordAttachFailed: false,
        endedSessionId: null,
      });
    });

    it("greys Pause recording with no room, enables it live when a room arrives and greys it again when the room ends", async () => {
      const user = userEvent.setup();
      renderPalette();
      await waitForDialogFocus();
      await user.keyboard("pause recording");
      const row = () =>
        screen.getByRole("option", { name: /^Pause recording/ });
      expect(row()).toHaveAttribute("aria-disabled", "true");
      expect(row().textContent).toMatch(/Create a record room first\./);
      await user.keyboard("{Enter}");
      expect(submitHostRecordTransport).not.toHaveBeenCalled();
      expect(useDawStore.getState().chrome.commandPaletteOpen).toBe(true);
      expect(useRecordHostStore.getState().snapshot).toBeNull();
      expect(useRecordHostStore.getState().micLive).toBe(false);

      act(() => useRecordHostStore.getState().setSnapshot(lobby));
      expect(row()).not.toHaveAttribute("aria-disabled");

      act(() => useRecordHostStore.getState().markEnded("room1"));
      expect(row()).toHaveAttribute("aria-disabled", "true");
    });

    it("runs Pause recording while the host socket is down and never writes the room or opens the mic", async () => {
      useRecordHostStore.setState({ connected: false });
      const user = userEvent.setup();
      renderPalette();
      await waitForDialogFocus();
      await user.keyboard("pause recording");
      const row = screen.getByRole("option", { name: /^Pause recording/ });
      expect(row).not.toHaveAttribute("aria-disabled");
      await user.keyboard("{Enter}");
      expect(submitHostRecordTransport).toHaveBeenCalledTimes(1);
      expect(useRecordHostStore.getState().snapshot).toBeNull();
      expect(useRecordHostStore.getState().micLive).toBe(false);
    });
  });

  it("finds the Stage rows by typing stages and the Help row by typing help", async () => {
    const user = userEvent.setup();
    renderPalette();
    await waitForDialogFocus();
    await user.keyboard("stages");
    expect(
      screen
        .getAllByRole("option")
        .filter((o) => /^Go to /.test(o.textContent ?? "")),
    ).toHaveLength(5);
    await user.clear(screen.getByRole("combobox"));
    await user.keyboard("help");
    expect(
      screen.getByRole("option", { name: /^Report a problem…/ }),
    ).toBeTruthy();
  });

  it("fetches the host's recent projects on a host link and lists them", async () => {
    vi.mocked(listRecentProjects).mockResolvedValue([recentProject]);
    renderPalette();
    const projects = await screen.findByRole("group", { name: "Projects" });
    expect(
      within(projects).getByRole("option", { name: /^Gala/ }),
    ).toBeTruthy();
    expect(listRecentProjects).toHaveBeenCalledTimes(1);
  });

  it("leaves the Projects group out when the fetch fails", async () => {
    vi.mocked(listRecentProjects).mockRejectedValue(new Error("offline"));
    renderPalette();
    await waitFor(() => expect(listRecentProjects).toHaveBeenCalled());
    await act(async () => {});
    expect(screen.queryByRole("group", { name: "Projects" })).toBeNull();
    expect(screen.getByRole("option", { name: /^Show cut away/ })).toBeTruthy();
  });

  it("never fetches projects on a guest link", async () => {
    useDawStore.getState().hydrate("share:tok", minimalProject());
    vi.mocked(listRecentProjects).mockResolvedValue([recentProject]);
    renderPalette("share:tok");
    await act(async () => {});
    expect(listRecentProjects).not.toHaveBeenCalled();
    expect(screen.queryByRole("group", { name: "Projects" })).toBeNull();
  });

  it("aborts the projects fetch when the palette closes", async () => {
    vi.mocked(listRecentProjects).mockReturnValue(new Promise(() => {}));
    renderPalette();
    await waitFor(() => expect(listRecentProjects).toHaveBeenCalled());
    const signal = vi.mocked(listRecentProjects).mock.calls[0]?.[0];
    expect(signal?.aborted).toBe(false);
    act(() => useDawStore.getState().setCommandPaletteOpen(false));
    expect(signal?.aborted).toBe(true);
  });

  it("lists live remote clients as People and follows one on click", async () => {
    renderPalette();
    act(() =>
      useDawStore.setState({
        localClientId: "me",
        sessionClients: sessionRoster([
          {
            client_id: "me",
            role: "owner",
            last_seen_ns: Date.now() * 1e6,
          },
          {
            client_id: "ana-1",
            label: "Ana",
            role: "editor",
            last_seen_ns: Date.now() * 1e6,
          },
        ]),
      }),
    );
    const people = screen.getByRole("group", { name: "People" });
    expect(within(people).getAllByRole("option")).toHaveLength(1);
    await userEvent
      .setup()
      .click(within(people).getByRole("option", { name: /^Ana/ }));
    expect(useDawStore.getState().followingClientId).toBe("ana-1");
    expect(useDawStore.getState().chrome.commandPaletteOpen).toBe(false);
  });

  it("names People by the link role and tells Guests apart by number", async () => {
    renderPalette();
    const guest = (
      id: string,
      joined: number,
      link_role: "editor" | "viewer",
    ) => ({
      client_id: id,
      role: "viewer",
      label: "Guest",
      seat: { base: "Guest", n: joined },
      access: { kind: "guest" as const, link_role },
      last_seen_ns: Date.now() * 1e6,
      meta: { display_name: "Guest" },
    });
    act(() =>
      useDawStore.setState({
        localClientId: "me",
        sessionClients: sessionRoster([
          { client_id: "me", role: "viewer", last_seen_ns: Date.now() * 1e6 },
          guest("g1", 1, "editor"),
          guest("g2", 2, "viewer"),
        ]),
      }),
    );
    const people = within(screen.getByRole("group", { name: "People" }));
    const options = people.getAllByRole("option");
    expect(options.map((o) => o.textContent)).toEqual([
      expect.stringContaining("Guest"),
      expect.stringContaining("Guest ·2"),
    ]);
    expect(
      people.getByRole("option", { name: /Guest 2.*Viewer/ }),
    ).toBeTruthy();
    expect(people.getByRole("option", { name: /Editor/ })).toBeTruthy();
  });

  it("speaks the Enter status line with the number and no middot", async () => {
    renderPalette();
    const guest = (id: string, n: number) => ({
      client_id: id,
      role: "viewer",
      label: "Guest",
      seat: { base: "Guest", n },
      access: { kind: "guest" as const, link_role: "viewer" as const },
      last_seen_ns: Date.now() * 1e6,
      meta: { display_name: "Guest" },
    });
    act(() =>
      useDawStore.setState({
        localClientId: "me",
        sessionClients: sessionRoster([
          { client_id: "me", role: "viewer", last_seen_ns: Date.now() * 1e6 },
          guest("g3", 3),
        ]),
      }),
    );
    const user = userEvent.setup();
    await user.keyboard("Guest 3");
    const status = screen.getByRole("status");
    expect(status.textContent).toContain("Guest 3");
    expect(status.textContent).not.toContain("·");
  });

  function seedPalettePerson(playhead: number | null = null) {
    useDawStore.setState({
      localClientId: "me",
      guestMode: "edit",
      shellBreakpoint: "desktop",
      stage: "edit",
      sessionClients: sessionRoster([
        sessionClient({
          client_id: "ana-1",
          role: "viewer",
          label: "Ana",
          last_seen_ns: Date.now() * 1e6,
          playhead_sec: playhead,
          meta: {
            display_name: "Ana",
            following: "leader",
            ui: { tab: "transcript", mobile_mode: "text" },
          },
        }),
      ]),
    });
  }

  function peopleOptions() {
    return within(screen.getByRole("group", { name: "People" })).getAllByRole(
      "option",
    );
  }

  function ShellBridge() {
    useShellAttributes();
    return null;
  }

  function resizePalette(shell: "desktop" | "phone") {
    act(() => {
      stubViewportShell(shell);
      window.dispatchEvent(new Event("resize"));
    });
    expect(useDawStore.getState().shellBreakpoint).toBe(shell);
    expect(useDawStore.getState().chrome.commandPaletteOpen).toBe(true);
  }

  it.each([null, 12])(
    "updates People actions across an open-palette resize with playhead %s",
    async (playhead) => {
      seedPalettePerson(playhead);
      stubViewportShell("desktop");
      render(
        <DawProvider
          projectPath="/tmp/p.json"
          initialProject={minimalProject()}
        >
          <ShellBridge />
          <CommandPalette />
        </DawProvider>,
      );
      const roster = useDawStore.getState().sessionClients;
      const project = useDawStore.getState().project;
      expect(peopleOptions()).toHaveLength(playhead === null ? 1 : 2);
      resizePalette("phone");
      expect(peopleOptions()).toHaveLength(2);
      const user = userEvent.setup();
      await waitForDialogFocus();
      await user.type(screen.getByRole("combobox"), "People Ana");
      await user.keyboard("{ArrowDown}");
      expect(screen.getByText(/Enter: Go to Ana/)).toBeTruthy();
      resizePalette("desktop");
      expect(peopleOptions()).toHaveLength(playhead === null ? 1 : 2);
      expect(useDawStore.getState().sessionClients).toBe(roster);
      expect(useDawStore.getState().project).toBe(project);
    },
  );

  it("updates People actions when the current stage changes without a roster frame", () => {
    seedPalettePerson();
    renderPalette();
    expect(peopleOptions()).toHaveLength(1);
    act(() => useDawStore.setState({ stage: "review" }));
    expect(peopleOptions()).toHaveLength(2);
    act(() => useDawStore.setState({ stage: "edit" }));
    expect(peopleOptions()).toHaveLength(1);
  });

  it("removes an unreachable People destination when the viewer role changes", () => {
    seedPalettePerson();
    useDawStore.setState({ stage: "review" });
    renderPalette();
    expect(peopleOptions()).toHaveLength(2);
    act(() => useDawStore.setState({ guestMode: "view" }));
    expect(peopleOptions()).toHaveLength(1);
    act(() => useDawStore.setState({ guestMode: "edit" }));
    expect(peopleOptions()).toHaveLength(2);
  });

  it("uses the current People context when reopened after a closed context change", () => {
    seedPalettePerson();
    renderPalette();
    expect(peopleOptions()).toHaveLength(1);
    act(() => useDawStore.getState().setCommandPaletteOpen(false));
    act(() => useDawStore.setState({ shellBreakpoint: "phone" }));
    act(() => useDawStore.getState().setCommandPaletteOpen(true));
    expect(peopleOptions()).toHaveLength(2);
  });

  it("keeps the searched and selected People action through a parent render and dispatches Go to", async () => {
    seedPalettePerson();
    useDawStore.setState({ shellBreakpoint: "phone" });
    const goTo = vi.fn(() => ({ status: "ok" as const }));
    registerCommand("presence.goTo", goTo);
    renderPalette();
    const user = userEvent.setup();
    await waitForDialogFocus();
    const search = screen.getByRole("combobox");
    await user.type(search, "People Ana");
    await user.keyboard("{ArrowDown}");
    expect(screen.getByText(/Enter: Go to Ana/)).toBeTruthy();
    const selected = search.getAttribute("aria-activedescendant");
    act(() => {
      const event = new Event("pointerdown", { bubbles: true });
      Object.defineProperty(event, "pointerType", { value: "touch" });
      window.dispatchEvent(event);
    });
    expect(search).toHaveValue("People Ana");
    expect(search).toHaveAttribute("aria-activedescendant", selected);
    expect(screen.getByText(/Enter: Go to Ana/)).toBeTruthy();
    await user.keyboard("{Enter}");
    expect(goTo).toHaveBeenCalledExactlyOnceWith(
      { clientId: "ana-1" },
      expect.objectContaining({ shellBreakpoint: "phone", stage: "edit" }),
    );
    expect(useDawStore.getState().chrome.commandPaletteOpen).toBe(false);
  });

  it("runs nothing and says why when an entry's gate closed after open", async () => {
    vi.mocked(listRecentProjects).mockResolvedValue([recentProject]);
    const open = vi.fn(() => ({ status: "ok" as const }));
    registerCommand("project.open", open);
    const user = userEvent.setup();
    renderPalette();
    await screen.findByRole("group", { name: "Projects" });
    await waitForDialogFocus();
    await user.keyboard("gala");
    ctxOverride.value = { canManageProjects: false };
    await user.keyboard("{Enter}");
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).not.toBe(""),
    );
    expect(open).not.toHaveBeenCalled();
    expect(useDawStore.getState().statusAnnouncement).toMatch(/host-only/i);
    expect(useDawStore.getState().chrome.commandPaletteOpen).toBe(false);
  });
});
