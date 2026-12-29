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
import { createRef } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { first } from "../../test/at";
import { blockStorage } from "../../test/blockStorage";
import { expectTip } from "../../test/expectTip";
import {
  minimalProject,
  sampleTrack,
  sessionRoster,
} from "../../test/fixtures";
import { stubMatchMedia } from "../../test/matchMedia";
import { stubViewportShell } from "../../test/viewportShell";
import type { HistoryEntryId } from "../../types/project";
import { _resetCoachTipsForTests } from "../../utils/coachTip";
import {
  raiseEditStakes,
  resetEditStakesForTests,
} from "../../utils/editStakes";
import { StageFrame } from "./StageFrame";
import * as storyModule from "./StageFrame.stories";
import { STAGE_PLAYER_ID, StageFrameView } from "./StageFrameView";

vi.mock("../../services/offlineQueue/offlineStore", async (importOriginal) => ({
  ...(await importOriginal<
    typeof import("../../services/offlineQueue/offlineStore")
  >()),
  loadGuestAttention: vi.fn(async () => ({ pending: 0, conflicts: [] })),
}));

const PROJECT_PATH = "/tmp/stage-frame/episode.sharecut";

function mount() {
  return render(
    <StageFrame>
      {() => (
        <>
          <p>stage body</p>
        </>
      )}
    </StageFrame>,
  );
}

function saveDot(header: HTMLElement) {
  return header.querySelector(".sys-save") as HTMLElement;
}

function bar() {
  return first(screen.getAllByRole("tablist", { name: "Stages" }));
}

function seedTrack() {
  useDawStore
    .getState()
    .hydrate(PROJECT_PATH, minimalProject({ tracks: [sampleTrack()] }));
  useDawStore.setState({ stage: "edit", guestMode: null });
}

beforeEach(() => {
  localStorage.clear();
  _resetCoachTipsForTests();
  resetEditStakesForTests();
  stubMatchMedia(false);
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore.getState().hydrate(PROJECT_PATH, minimalProject());
  useDawStore.setState({ stage: "edit", guestMode: null, audioError: null });
});

describe("StageFrame handheld landscape", () => {
  it("publishes the one handheld value to the store, so commands and the keymap read what the frame renders", () => {
    stubViewportShell("tablet", { handheld: true });
    useDawStore.setState({ handheldLandscape: false });
    mount();
    expect(useDawStore.getState().handheldLandscape).toBe(true);
  });

  it("publishes false when the screen is not a handheld", () => {
    stubViewportShell("tablet", { handheld: false });
    useDawStore.setState({ handheldLandscape: true });
    mount();
    expect(useDawStore.getState().handheldLandscape).toBe(false);
  });
});

describe("StageFrame late word failure", () => {
  const failure = (projectPath: string) => ({
    projectPath,
    trackId: "t1",
    sourceId: null,
    wordIndex: 0,
    originalText: "hello",
    message: "Could not ignore \u201chello\u201d: offline",
  });
  const settle = (projectPath: string) =>
    act(() =>
      useDawStore
        .getState()
        .setTranscriptInlineEditFailure(failure(projectPath)),
    );

  beforeEach(() => {
    useDawStore.setState({
      transcriptInlineEditFailure: null,
      statusAnnouncement: "",
      feedbackToast: null,
    });
  });

  it("shows a failure that settles with no Script mounted as an error toast, once", () => {
    mount();
    settle(PROJECT_PATH);
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      message: "Could not ignore \u201chello\u201d: offline",
      tone: "error",
    });
    expect(useDawStore.getState().transcriptInlineEditFailure).toBeNull();
  });

  it("says a failure that settled before the frame mounted", () => {
    settle(PROJECT_PATH);
    mount();
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      tone: "error",
    });
  });

  it("drops a failure from another project without a toast", () => {
    mount();
    settle("/tmp/other.sharecut");
    expect(useDawStore.getState().feedbackToast).toBeNull();
    expect(useDawStore.getState().transcriptInlineEditFailure).toBeNull();
  });
});

describe("StageFrame header", () => {
  it("shows the title, the Stage bar, Invite and search around the stage body", () => {
    mount();
    expect(
      screen.getByRole("button", { name: /Test Episode/ }),
    ).toBeInTheDocument();
    expect(within(bar()).getAllByRole("tab")).toHaveLength(5);
    expect(screen.getByRole("button", { name: "Invite" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Undo" })).toBeInTheDocument();
    expect(screen.getByRole("main", { name: "Edit" }).textContent).toBe(
      "stage body",
    );
  });

  it.each([
    ["record", "Record"],
    ["prepare", "Prepare"],
    ["edit", "Edit"],
    ["review", "Review"],
    ["deliver", "Deliver"],
  ] as const)(
    "names the %s stage and the episode in the page's one h1",
    (stage, label) => {
      useDawStore.setState({ stage });
      mount();
      const headings = screen.getAllByRole("heading", { level: 1 });
      expect(headings).toHaveLength(1);
      expect(headings[0]).toHaveTextContent(
        new RegExp(`^${label} - Test Episode$`),
      );
      expect(headings[0]).toHaveClass("sr-only");
    },
  );

  it("names the stage for a link with no Stage bar", () => {
    useDawStore.setState({ guestMode: "view", stage: "review" });
    mount();
    expect(screen.getByRole("heading", { level: 1 })).toHaveTextContent(
      /^Review - /,
    );
  });

  it("opens Commands and shortcuts from the search button", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(
      screen.getByRole("button", { name: "Commands and shortcuts" }),
    );
    await waitFor(() =>
      expect(useDawStore.getState().chrome.commandPaletteOpen).toBe(true),
    );
  });

  it("keeps Undo and Redo focusable with their reason when the history has nothing to move", async () => {
    const user = userEvent.setup();
    mount();
    const before = useDawStore.getState().project;
    for (const name of ["Undo", "Redo"]) {
      const button = screen.getByRole("button", { name });
      expect(button).toHaveAttribute("aria-disabled", "true");
      expect(button).not.toBeDisabled();
      expect(button).toHaveAccessibleDescription(/\S/);
      button.focus();
      expect(button).toHaveFocus();
      await user.click(button);
    }
    expect(useDawStore.getState().project).toBe(before);
  });

  it.each([
    ["edit", "a live link", ["edit"], /^Saved$/],
    ["view", "a saved copy", null, /Saved copy.*read-only/],
    ["comment", "a saved copy", null, /Saved copy.*read-only/],
    ["edit", "a saved copy", null, /Saved copy.*read-only/],
  ] as const)(
    "shows the Save dot to a %s guest on %s",
    async (guestMode, _name, caps, text) => {
      useDawStore.getState().hydrate("share:tok-s5", minimalProject(), null);
      useDawStore.setState({
        guestMode,
        stage: "review",
        shareCapabilities: caps ? [...caps] : null,
      });
      mount();
      const header = first(screen.getAllByRole("banner"));
      await waitFor(() => expect(saveDot(header)).toHaveTextContent(text));
    },
  );

  it.each([
    ["view", ["view"]],
    ["comment", ["comment"]],
  ] as const)(
    "leaves the Save dot out for a %s guest while saved",
    async (guestMode, caps) => {
      useDawStore.getState().hydrate("share:tok-s5", minimalProject(), null);
      useDawStore.setState({
        guestMode,
        stage: "review",
        shareCapabilities: [...caps],
      });
      mount();
      const header = first(screen.getAllByRole("banner"));
      await waitFor(() =>
        expect(within(header).getAllByRole("button").length).toBeGreaterThan(0),
      );
      expect(header.querySelector(".sys-save-btn")).toBeNull();
    },
  );

  it("keeps the Save dot in the phone header for an editing guest", async () => {
    stubMatchMedia(true);
    useDawStore.getState().hydrate("share:tok-s5", minimalProject(), null);
    useDawStore.setState({
      guestMode: "edit",
      stage: "review",
      shareCapabilities: ["edit"],
    });
    mount();
    expect(document.querySelector(".stage-frame--phone")).not.toBeNull();
    const header = first(screen.getAllByRole("banner"));
    await waitFor(() => expect(saveDot(header)).toHaveTextContent(/^Saved$/));
  });
});

describe("StageFrame stage switching", () => {
  it("switches stage through the Stage bar", async () => {
    const user = userEvent.setup();
    mount();
    await user.click(within(bar()).getByRole("tab", { name: /Review/ }));
    expect(useDawStore.getState().stage).toBe("review");
    expect(within(bar()).getByRole("tab", { name: /Review/ })).toHaveAttribute(
      "aria-selected",
      "true",
    );
    expect(screen.getByRole("main", { name: "Review" })).toBeInTheDocument();
  });

  it("calls openStage with the chosen stage", async () => {
    const user = userEvent.setup();
    const openStage = vi.fn(useDawStore.getState().openStage);
    useDawStore.setState({ openStage });
    mount();
    await user.click(within(bar()).getByRole("tab", { name: /Prepare/ }));
    expect(openStage).toHaveBeenCalledWith("prepare", {});
  });

  it("hides the Player on Record and shows it elsewhere", async () => {
    seedTrack();
    const user = userEvent.setup();
    mount();
    expect(screen.getByRole("group", { name: "Player" })).toBeInTheDocument();
    await user.click(within(bar()).getByRole("tab", { name: /Record/ }));
    expect(screen.queryByRole("group", { name: "Player" })).toBeNull();
    await user.click(within(bar()).getByRole("tab", { name: /Deliver/ }));
    expect(screen.getByRole("group", { name: "Player" })).toBeInTheDocument();
  });

  it("badges Review with the decisions waiting", () => {
    useDawStore.getState().hydrate(
      PROJECT_PATH,
      minimalProject({
        edit_impact: {
          pending_review_count: 2,
          total_removed_sec: 0,
          by_track_sec: {},
        },
      }),
    );
    useDawStore.setState({ stage: "edit", guestMode: null });
    mount();
    expect(
      within(bar()).getByRole("tab", { name: /Review.*2, Needs you/ }),
    ).toBeInTheDocument();
  });
});

describe("StageFrame roles", () => {
  afterEach(() => {
    for (const role of ["viewer", "commenter", "editor"]) {
      localStorage.removeItem(`sharecut.roleHintSeen.${role}`);
    }
  });

  it("shows an Editor link Edit, Review and Deliver", () => {
    useDawStore.setState({ guestMode: "edit" });
    mount();
    expect(
      within(bar())
        .getAllByRole("tab")
        .map((tab) => tab.getAttribute("data-tip")),
    ).toEqual(["Edit (Ctrl+3)", "Review (Ctrl+4)", "Deliver (Ctrl+5)"]);
  });

  it("gives an Editor link no Invite: only the host shares", () => {
    useDawStore.setState({ guestMode: "edit" });
    mount();
    expect(screen.queryByRole("button", { name: "Invite" })).toBeNull();
    expect(screen.getByRole("button", { name: "Undo" })).toBeInTheDocument();
  });

  it("gives a Viewer link no Stage bar at all", () => {
    useDawStore.setState({ guestMode: "view", stage: "review" });
    mount();
    expect(screen.queryByRole("tablist", { name: "Stages" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Invite" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Undo" })).toBeNull();
  });

  it("drops A/B for a guest, who hears the mix only", () => {
    useDawStore.setState({ guestMode: "comment", stage: "review" });
    mount();
    expect(screen.queryByRole("button", { name: "Original" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Hear options" })).toBeNull();
  });

  it.each([
    ["view", "Viewer: can listen"],
    ["comment", "Commenter: can comment"],
    ["edit", "Editor: can edit"],
  ])("states a %s link's role in the header", (guestMode, name) => {
    useDawStore.setState({ guestMode, stage: "review" });
    mount();
    expect(screen.getByRole("img", { name })).toBeInTheDocument();
  });

  describe("on a phone", () => {
    afterEach(() => {
      vi.unstubAllGlobals();
      delete document.documentElement.dataset.player;
    });

    it.each([
      ["view", "Viewer: can listen"],
      ["comment", "Commenter: can comment"],
      ["edit", "Editor: can edit"],
    ])(
      "shows a %s link's Role chip as an icon with its name",
      (guestMode, name) => {
        stubViewportShell("phone");
        useDawStore.setState({ guestMode, stage: "review" });
        mount();
        const chip = screen.getByRole("img", { name });
        expect(chip).toHaveTextContent("");
      },
    );

    it.each([
      ["view", "dock"],
      ["comment", "dock"],
      ["edit", undefined],
    ])("marks the Listen dock for a %s link: %s", (guestMode, player) => {
      stubViewportShell("phone");
      useDawStore.setState({ guestMode, stage: "review" });
      mount();
      expect(document.documentElement.dataset.player).toBe(player);
    });

    it("draws the Listen dock instead of the bar for a Commenter", () => {
      stubViewportShell("phone");
      useDawStore.setState({ guestMode: "comment", stage: "review" });
      mount();
      expect(
        screen.getByRole("slider", { name: "Episode overview" }),
      ).toBeVisible();
      expect(
        screen.queryByRole("button", { name: /Expand player/ }),
      ).toBeNull();
    });

    it("moves the Editor's Undo and Redo together into the Player", async () => {
      stubViewportShell("phone");
      useDawStore
        .getState()
        .hydrate(
          "share:phone-editor-history",
          minimalProject({ tracks: [sampleTrack()] }),
          null,
        );
      useDawStore.setState({ guestMode: "edit", shareCapabilities: ["edit"] });
      mount();
      const header = screen.getAllByRole("banner")[0]!;
      const player = screen.getByRole("group", { name: "Player" });
      for (const name of ["Undo", "Redo"]) {
        expect(within(header).queryByRole("button", { name })).toBeNull();
        expect(within(player).getByRole("button", { name })).toHaveAttribute(
          "aria-disabled",
          "true",
        );
      }
      expectTip(
        within(player).getByRole("button", { name: "Undo" }),
        "There is nothing of yours to undo.",
      );
      expectTip(
        within(player).getByRole("button", { name: "Redo" }),
        "There is nothing of yours to redo.",
      );
      await userEvent.click(
        within(player).getByRole("button", { name: /Expand player/ }),
      );
      for (const name of ["Undo", "Redo"]) {
        expect(screen.getByRole("button", { name })).toHaveAttribute(
          "aria-disabled",
          "true",
        );
      }
    });
  });

  it("explains a guest's role once, until it is dismissed in this browser", async () => {
    localStorage.removeItem("sharecut.roleHintSeen.commenter");
    useDawStore.setState({ guestMode: "comment", stage: "review" });
    const first = mount();
    expect(screen.getByRole("note")).toHaveTextContent(
      "You can comment and suggest cuts. The host decides.",
    );
    await userEvent.click(screen.getByRole("button", { name: /dismiss/i }));
    expect(screen.queryByRole("note")).toBeNull();
    first.unmount();
    mount();
    expect(screen.queryByRole("note")).toBeNull();
    localStorage.removeItem("sharecut.roleHintSeen.commenter");
  });

  it("defers the automatic role hint while shared audio needs recovery", async () => {
    const key = "sharecut.roleHintSeen.commenter";
    const message = "Shared audio unavailable. Ask the host to check the link.";
    localStorage.removeItem(key);
    useDawStore.setState({ guestMode: "comment", stage: "review" });
    mount();
    expect(screen.getByRole("note")).toBeVisible();

    act(() => useDawStore.getState().setAudioError(message));
    expect(screen.queryByRole("note")).toBeNull();
    expect(localStorage.getItem(key)).toBeNull();

    act(() => useDawStore.getState().setAudioError(null));
    expect(screen.getByRole("note")).toBeVisible();

    act(() => useDawStore.getState().setAudioError(message));
    await userEvent.click(
      screen.getByRole("button", { name: "Explain Commenter role" }),
    );
    expect(
      screen.getByRole("dialog", { name: "Commenter role" }),
    ).toBeVisible();
    await userEvent.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Commenter role" })).toBeNull();
    expect(localStorage.getItem(key)).toBeNull();

    act(() => useDawStore.getState().setAudioError(null));
    expect(screen.getByRole("note")).toBeVisible();
    expect(localStorage.getItem(key)).toBeNull();
  });

  it("says the first-visit sentence once through the status region, and not to a returning guest", () => {
    const SENTENCE = "You can comment and suggest cuts. The host decides.";
    localStorage.removeItem("sharecut.roleHintSeen.commenter");
    useDawStore.getState().announceStatus("");
    useDawStore.setState({ guestMode: "comment", stage: "review" });
    const seq = useDawStore.getState().statusAnnouncementSeq;
    const first = mount();
    const spoken = () =>
      screen
        .getAllByRole("status")
        .filter((region) => region.textContent === SENTENCE);
    expect(spoken()).toHaveLength(1);
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(seq + 1);
    expect(useDawStore.getState().feedbackToast).toBeNull();
    first.unmount();
    localStorage.setItem("sharecut.roleHintSeen.commenter", "1");
    useDawStore.getState().announceStatus("");
    const quiet = useDawStore.getState().statusAnnouncementSeq;
    mount();
    expect(spoken()).toHaveLength(0);
    expect(screen.queryByText(/The host decides/)).toBeNull();
    expect(useDawStore.getState().statusAnnouncementSeq).toBe(quiet);
    localStorage.removeItem("sharecut.roleHintSeen.commenter");
  });

  it("raises the Editor's reminder after the first sentence is dismissed, and says it once", async () => {
    const STAKES =
      "You changed the host's episode, and everyone sees it. Undo takes back only your own step.";
    localStorage.removeItem("sharecut.roleHintSeen.editor");
    useDawStore.setState({
      projectPath: "share:alpha",
      guestMode: "edit",
      shareCapabilities: ["view", "play", "comment", "edit"],
      stage: "edit",
    });
    mount();
    act(() => raiseEditStakes("alpha"));
    expect(screen.getByRole("note")).toHaveTextContent(
      "Edit and comment. The host publishes.",
    );
    await userEvent.click(screen.getByRole("button", { name: /dismiss/i }));
    expect(screen.getByRole("note")).toHaveTextContent(STAKES);
    act(() => {
      useDawStore.getState().announceStatus('Cut "uncle"', { toast: false });
    });
    await act(async () => {});
    const spoken = screen
      .getAllByRole("status")
      .filter((region) => region.textContent === STAKES);
    expect(spoken).toHaveLength(1);
    expect(useDawStore.getState().feedbackToast).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /dismiss/i }));
    expect(screen.queryByRole("note")).toBeNull();
    expect(localStorage.getItem("sharecut.editStakesSeen.11419wyk0bk")).toBe(
      "1",
    );
    act(() => raiseEditStakes("alpha"));
    expect(screen.queryByRole("note")).toBeNull();
    localStorage.removeItem("sharecut.roleHintSeen.editor");
    localStorage.removeItem("sharecut.editStakesSeen.11419wyk0bk");
    useDawStore.setState({ shareCapabilities: null });
  });

  it("still raises the Editor's reminder after the first sentence is dismissed in a browser that cannot store it", async () => {
    // Nothing is written, so only this visit's own memory keeps the first
    // sentence down and lets the reminder take its place.
    blockStorage();
    try {
      useDawStore.setState({
        projectPath: "share:alpha",
        guestMode: "edit",
        shareCapabilities: ["view", "play", "comment", "edit"],
        stage: "edit",
      });
      mount();
      act(() => raiseEditStakes("alpha"));
      expect(screen.getByRole("note")).toHaveTextContent(
        "Edit and comment. The host publishes.",
      );
      await userEvent.click(screen.getByRole("button", { name: /dismiss/i }));
      expect(screen.getByRole("note")).toHaveTextContent(
        "You changed the host's episode, and everyone sees it. Undo takes back only your own step.",
      );
    } finally {
      vi.restoreAllMocks();
      useDawStore.setState({ shareCapabilities: null });
    }
  });

  it("explains the Editor's role in its dialog once the first-visit sentence is gone and no edit was made", async () => {
    localStorage.setItem("sharecut.roleHintSeen.editor", "1");
    useDawStore.setState({
      projectPath: "share:alpha",
      guestMode: "edit",
      shareCapabilities: ["view", "play", "comment", "edit"],
      stage: "edit",
    });
    mount();
    await userEvent.click(
      screen.getByRole("button", { name: "Explain Editor role" }),
    );
    expect(
      screen.getByRole("dialog", { name: "Editor role" }),
    ).toHaveTextContent("Edit and comment. The host publishes.");
    localStorage.removeItem("sharecut.roleHintSeen.editor");
    useDawStore.setState({ shareCapabilities: null });
  });

  it("leaves the bubble up for the Escape that closes a toast, and closes it on the next", () => {
    localStorage.removeItem("sharecut.roleHintSeen.commenter");
    useDawStore.setState({ guestMode: "comment", stage: "review" });
    mount();
    act(() => {
      useDawStore.getState().announceStatus("Range suggestion sent");
    });
    const toast = useDawStore.getState().feedbackToast;
    expect(toast).not.toBeNull();
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(screen.getByRole("note")).toBeVisible();
    act(() => useDawStore.getState().dismissFeedbackToast(toast!.id));
    fireEvent.keyDown(document.body, { key: "Escape" });
    expect(screen.queryByRole("note")).toBeNull();
    localStorage.removeItem("sharecut.roleHintSeen.commenter");
  });

  it("shows a guest reading the saved copy no hint, and writes no flag", async () => {
    localStorage.clear();
    useDawStore.setState({
      projectPath: "share:tok",
      guestMode: "view",
      shareCapabilities: null,
      stage: "review",
    });
    mount();
    expect(screen.queryByRole("note")).toBeNull();
    expect(localStorage.length).toBe(0);
  });

  it("explains a Viewer link and remembers only the viewer role", async () => {
    useDawStore.setState({ guestMode: "view", stage: "review" });
    mount();
    expect(screen.getByRole("note")).toHaveTextContent(
      "You can listen along. The host decides.",
    );
    await userEvent.click(screen.getByRole("button", { name: /dismiss/i }));
    expect(localStorage.getItem("sharecut.roleHintSeen.viewer")).toBe("1");
    expect(localStorage.getItem("sharecut.roleHintSeen.commenter")).toBeNull();
    expect(localStorage.getItem("sharecut.roleHintSeen.editor")).toBeNull();
  });

  it("shows the hint when the guest role arrives after the first render", () => {
    localStorage.removeItem("sharecut.roleHintSeen.editor");
    useDawStore.setState({ guestMode: null, stage: "edit" });
    mount();
    expect(screen.queryByRole("note")).toBeNull();
    act(() => useDawStore.setState({ guestMode: "edit" }));
    expect(screen.getByRole("note")).toHaveTextContent(
      "Edit and comment. The host publishes.",
    );
    localStorage.removeItem("sharecut.roleHintSeen.editor");
  });

  it("names a guest's role in words on a desktop, and by its icon alone on a phone", () => {
    localStorage.setItem("sharecut.roleHintSeen.commenter", "1");
    useDawStore.setState({ guestMode: "comment", stage: "review" });
    const desktop = mount();
    expect(
      screen.getByRole("img", { name: "Commenter: can comment" }),
    ).toHaveTextContent("Commenter");
    desktop.unmount();
    stubMatchMedia(true);
    mount();
    expect(
      screen.getByRole("img", { name: "Commenter: can comment" }),
    ).not.toHaveTextContent("Commenter");
  });

  it("shows a host no role hint", () => {
    mount();
    expect(screen.queryByRole("note")).toBeNull();
    expect(screen.queryByText(/The host decides/)).toBeNull();
  });

  it("names the player and the stage tabs as landmarks", () => {
    stubMatchMedia(true);
    useDawStore
      .getState()
      .hydrate(PROJECT_PATH, minimalProject({ tracks: [sampleTrack()] }));
    useDawStore.setState({ stage: "edit", guestMode: null });
    mount();
    expect(
      screen.getByRole("region", { name: "Playback controls" }),
    ).toBeInTheDocument();
    const stages = screen.getByRole("navigation", { name: "Stages" });
    expect(
      within(stages).getByRole("tablist", { name: "Stages" }),
    ).toBeVisible();
  });

  it("puts the phone tab bar under the stage on a phone", () => {
    stubMatchMedia(true);
    mount();
    expect(document.querySelector(".stage-frame--phone")).not.toBeNull();
    expect(document.querySelectorAll(".sys-stage-bar--tabs")).toHaveLength(1);
  });
});

describe("StageFrame while following", () => {
  const follow = () =>
    act(() => {
      useDawStore.setState({
        localClientId: "me",
        followingClientId: "ada",
        sessionClients: sessionRoster([
          { client_id: "me", role: "host", meta: { display_name: "Me" } },
          {
            client_id: "ada",
            role: "viewer",
            meta: { display_name: "Ada", color_index: 2 },
          },
        ]),
      });
    });

  afterEach(() => {
    useDawStore.setState({
      localClientId: null,
      followingClientId: null,
      followDegraded: {},
      sessionClients: sessionRoster([]),
    });
  });

  it("draws no frame round the stage, only the header pill and the ring", () => {
    mount();
    follow();
    const frame = document.querySelector<HTMLElement>(".stage-frame");
    expect(frame?.classList.contains("stage-frame--following")).toBe(false);
    expect(frame?.style.getPropertyValue("--stage-follow")).toBe("");
    expect(
      screen
        .getByRole("button", { name: "Stop following Ada" })
        .closest(".avatar-follow"),
    ).toHaveTextContent("Following Ada");
    expect(screen.getByRole("button", { name: /^Ada/ })).toHaveAttribute(
      "data-following",
    );
  });

  it("puts a partial follow's reason on the Player pill for a guest", () => {
    seedTrack();
    useDawStore.setState({ guestMode: "view" });
    mount();
    follow();
    act(() =>
      useDawStore.setState({
        followDegraded: { tab: "pipeline", audition: "fx" },
      }),
    );
    const pill = screen
      .getAllByText(/^Following Ada$/)
      .map((el) => el.closest<HTMLElement>(".sys-player-pill"))
      .find(Boolean);
    expect(pill?.getAttribute("data-tip")).toBe(
      "Following Ada · Listening in Mix · in Pipeline (host-only) · auditioning FX",
    );
    expect(
      screen.getByText(
        "Listening in Mix · in Pipeline (host-only) · auditioning FX",
        { selector: "[aria-live]" },
      ),
    ).toBeInTheDocument();
    expect(pill).toHaveTextContent("· Listening in Mix");
  });

  it("shows the Player pill only for a partial follow", () => {
    mount();
    follow();
    expect(
      Array.from(document.querySelectorAll(".sys-player-pill")).filter((pill) =>
        pill.textContent?.startsWith("Following"),
      ),
    ).toEqual([]);
  });

  it("stops following from the header pill", async () => {
    mount();
    follow();
    await userEvent.click(
      screen.getByRole("button", { name: "Stop following Ada" }),
    );
    await waitFor(() =>
      expect(useDawStore.getState().followingClientId).toBeNull(),
    );
  });
});

describe("StageFrame undo tip", () => {
  const head = "h1" as HistoryEntryId;
  const cut = (
    options: Parameters<
      ReturnType<typeof useDawStore.getState>["announceStatus"]
    >[1],
  ) =>
    act(() =>
      useDawStore.getState().announceStatus("Cut to clipboard", options),
    );

  beforeEach(() => {
    useDawStore.setState({ pointerKind: "coarse", feedbackToast: null });
  });

  it("points at the header Undo after an undoable edit on a phone", () => {
    stubMatchMedia(true);
    mount();
    expect(screen.queryByRole("note")).toBeNull();
    cut({ undo: head });
    const note = screen.getByRole("note");
    expect(note).toHaveTextContent("Two-finger tap to undo");
    const header = first(screen.getAllByRole("banner"));
    expect(header).toContainElement(note);
    expect(note.closest(".sys-coach")).toContainElement(
      within(header).getByRole("button", { name: "Undo" }),
    );
  });

  it("says nothing on a tablet, where two-finger tap does not undo", () => {
    vi.stubGlobal("matchMedia", (query: string) => ({
      matches: query.includes("1194"),
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    }));
    mount();
    cut({ undo: head });
    expect(document.querySelector(".stage-frame--tablet")).not.toBeNull();
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("says nothing for a gesture toast or a change that only has reverse", () => {
    stubMatchMedia(true);
    mount();
    cut({ undo: head, gesture: true });
    expect(screen.queryByRole("note")).toBeNull();
    cut({ reverse: { run: async () => true, done: "Reverted" } });
    expect(screen.queryByRole("note")).toBeNull();
  });

  it("leaves the header's edge to the Role chip hint for a guest editor", () => {
    stubMatchMedia(true);
    useDawStore.getState().hydrate("share:tok-u2", minimalProject(), null);
    useDawStore.setState({
      guestMode: "edit",
      shareCapabilities: ["edit"],
      pointerKind: "coarse",
    });
    mount();
    cut({ undo: head });
    const notes = screen.getAllByRole("note");
    expect(notes).toHaveLength(1);
    expect(notes[0]).toHaveTextContent("Edit and comment");
    expect(screen.queryByText("Two-finger tap to undo")).toBeNull();
  });

  it("moves an active Undo tip out of the way of guest audio recovery", async () => {
    const message = "Shared audio unavailable. Ask the host to check the link.";
    const undoTip = "Two-finger tap to undo";
    const seenKey = "sharecut.coachTipSeen.undo";
    stubViewportShell("phone");
    localStorage.setItem("sharecut.roleHintSeen.editor", "1");
    useDawStore
      .getState()
      .hydrate(
        "share:undo-tip-editor",
        minimalProject({ tracks: [sampleTrack()] }),
      );
    useDawStore.setState({
      guestMode: "edit",
      stage: "review",
      shareCapabilities: ["view", "play", "edit"],
    });
    mount();
    cut({ undo: head });
    expect(screen.getByText(undoTip)).toBeVisible();

    act(() => useDawStore.getState().setAudioError(message));
    expect(screen.queryByText(undoTip)).toBeNull();
    expect(screen.getByText(message)).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Retry audio" }));
    expect(localStorage.getItem(seenKey)).toBeNull();

    act(() => useDawStore.getState().setAudioError(null));
    expect(screen.getByText(undoTip)).toBeVisible();
  });

  it("says nothing to a guest who cannot edit", () => {
    stubMatchMedia(true);
    useDawStore.getState().hydrate("share:tok-u", minimalProject(), null);
    useDawStore.setState({
      guestMode: "comment",
      shareCapabilities: ["comment"],
      pointerKind: "coarse",
    });
    mount();
    cut({ undo: head });
    expect(screen.queryByText("Two-finger tap to undo")).toBeNull();
  });
});

describe("StageFrame player bar with nothing to play", () => {
  const playback = () =>
    screen.queryByRole("region", { name: "Playback controls" });

  it.each(["edit", "prepare"] as const)(
    "has no player bar on %s while the project has no tracks",
    (stage) => {
      useDawStore.setState({ stage });
      mount();
      expect(playback()).toBeNull();
      expect(document.querySelector(".stage-frame-player")).toBeNull();
      expect(screen.queryByRole("button", { name: "Play" })).toBeNull();
    },
  );

  it("mounts the player bar when the first track lands and drops it when the last one goes", () => {
    mount();
    expect(playback()).toBeNull();
    act(() => {
      useDawStore
        .getState()
        .hydrate(PROJECT_PATH, minimalProject({ tracks: [sampleTrack()] }));
      useDawStore.setState({ stage: "edit" });
    });
    expect(playback()).toBeInTheDocument();
    act(() => {
      useDawStore
        .getState()
        .hydrate(PROJECT_PATH, minimalProject({ tracks: [] }));
      useDawStore.setState({ stage: "edit" });
    });
    expect(playback()).toBeNull();
  });

  it("marks the page data-player none while there is no bar, so sheets rest on the tab bar, and drops the mark with the first track", () => {
    mount();
    expect(document.documentElement.dataset.player).toBe("none");
    act(() => {
      useDawStore
        .getState()
        .hydrate(PROJECT_PATH, minimalProject({ tracks: [sampleTrack()] }));
      useDawStore.setState({ stage: "edit" });
    });
    expect(document.documentElement.dataset.player).toBeUndefined();
  });

  it("keeps the bar on Prepare while a source preview plays with no tracks", () => {
    useDawStore.setState({ stage: "prepare" });
    mount();
    expect(playback()).toBeNull();
    act(() => {
      useDawStore.getState().beginSourcePreview({
        ownerId: "prepare-source",
        media: { kind: "rendered", url: "blob:source" },
        startSec: 0,
        endSec: 3,
      });
    });
    expect(playback()).toBeInTheDocument();
  });

  it("keeps the bar while the project is still loading", () => {
    useDawStore.setState({ project: null, stage: "edit" });
    mount();
    expect(playback()).toBeInTheDocument();
  });

  it("keeps the bar while the transport is playing with no tracks", () => {
    mount();
    act(() => useDawStore.getState().setIsPlaying(true));
    expect(playback()).toBeInTheDocument();
  });
});

describe("StageFrame skip to player", () => {
  const skipLinkQuery = () =>
    screen.queryByRole("link", { name: "Skip to player" });

  it.each(["edit", "prepare", "review", "deliver"] as const)(
    "renders Skip to player as the first focusable element on %s when Player is shown",
    async (stage) => {
      seedTrack();
      useDawStore.setState({ stage });
      const user = userEvent.setup();
      const { container } = mount();
      const link = screen.getByRole("link", { name: "Skip to player" });
      expect(link).toHaveAttribute("href", `#${STAGE_PLAYER_ID}`);
      const firstFocusable = container.querySelector(
        '.stage-frame a[href], .stage-frame button, .stage-frame input, .stage-frame select, .stage-frame textarea, .stage-frame [tabindex]:not([tabindex="-1"])',
      );
      expect(firstFocusable).toBe(link);
      await user.tab();
      expect(link).toHaveFocus();
    },
  );

  it("omits Skip to player on Record even when tracks exist", () => {
    seedTrack();
    useDawStore.setState({ stage: "record" });
    mount();
    expect(skipLinkQuery()).toBeNull();
  });

  it("omits Skip to player when no audio hides Player", () => {
    useDawStore.setState({
      stage: "edit",
      isPlaying: false,
      sourcePreview: null,
    });
    mount();
    expect(skipLinkQuery()).toBeNull();
  });

  it("focuses #stage-player, sets timelineFocused, and preserves location.hash when activated", async () => {
    seedTrack();
    useDawStore.setState({ timelineFocused: false });
    window.history.replaceState(null, "", window.location.pathname);
    const user = userEvent.setup();
    mount();
    await user.tab();
    const link = screen.getByRole("link", { name: "Skip to player" });
    expect(link).toHaveFocus();
    await user.click(link);
    const playerRegion = screen.getByRole("region", {
      name: "Playback controls",
    });
    expect(playerRegion).toHaveAttribute("id", STAGE_PLAYER_ID);
    expect(playerRegion).toHaveAttribute("tabindex", "-1");
    expect(playerRegion).toHaveFocus();
    expect(useDawStore.getState().timelineFocused).toBe(true);
    expect(window.location.hash).toBe("");
  });

  it("passes a RefObject player binding through StageFrameView while keeping skip focus working", async () => {
    const playerRef = createRef<HTMLDivElement>();
    const user = userEvent.setup();
    render(
      <StageFrameView
        shell="desktop"
        stage="edit"
        stageLabel="Edit"
        header={<button type="button">Header</button>}
        player={<button type="button">Play</button>}
        bindings={{ player: playerRef }}
      >
        <p>body</p>
      </StageFrameView>,
    );
    const playerRegion = screen.getByRole("region", {
      name: "Playback controls",
    });
    expect(playerRef.current).toBe(playerRegion);
    await user.click(screen.getByRole("link", { name: "Skip to player" }));
    expect(playerRegion).toHaveFocus();
  });

  it("passes axe checks in default, skip-link-focused, and player-focused states", async () => {
    seedTrack();
    const user = userEvent.setup();
    const { container } = mount();
    await expectNoA11yViolations(container);

    const link = screen.getByRole("link", { name: "Skip to player" });
    await user.tab();
    expect(link).toHaveFocus();
    await expectNoA11yViolations(container);

    await user.click(link);
    expect(
      screen.getByRole("region", { name: "Playback controls" }),
    ).toHaveFocus();
    await expectNoA11yViolations(container);
  });
});

setProjectAnnotations(preview);
const composed = composeStories(storyModule);

async function runStory(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return canvasElement;
}

describe("StageFrame stories", () => {
  it("holds Play and marks the page busy while loading", async () => {
    const canvasElement = await runStory(composed.Loading);
    const canvas = within(canvasElement);
    expect(await canvas.findByRole("main", { name: "Edit" })).toBeVisible();
    expect(
      canvas.getByRole("button", { name: "Play" }),
    ).toHaveAccessibleDescription("Loading…");
    expect(canvasElement.querySelector("[aria-busy='true']")).not.toBeNull();
  });

  it("badges the Record tab Live while a take records", async () => {
    const canvas = within(await runStory(composed.RecordingLive));
    const [tabs] = canvas.getAllByRole("tablist", { name: "Stages" });
    expect(
      await within(tabs as HTMLElement).findByRole("tab", {
        name: /Record.*Live/,
      }),
    ).toBeVisible();
  });
});
