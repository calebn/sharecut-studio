import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  onTestFinished,
  vi,
} from "vitest";
import { registerEditComposer } from "../../commands/editComposerMount";
import { clearRegisteredCommands } from "../../commands/execute";
import { executePointerCommand } from "../../commands/pointer";
import { registerDawCommands } from "../../commands/register";
import { AUTO_MIX_PREF_KEY } from "../../hooks/autoMixPref";
import { useDawKeymapListener } from "../../keymap/listener";
import { reviewHear } from "../../review/reviewHear";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import {
  minimalProject,
  pendingEditView,
  sampleTrack,
} from "../../test/fixtures";
import { NO_PREVIEW_ERROR } from "../../utils/audioErrorLabel";
import { FrameAlerts } from "./FrameAlerts";
import { GuestPlayerCard } from "./GuestPlayerCard";
import { PlayerBar } from "./PlayerBar";

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore
    .getState()
    .hydrate("/tmp/player-bar/episode.sharecut", minimalProject());
  useDawStore.setState({
    auditionMode: "mix",
    guestMode: null,
    shareCapabilities: null,
    audioError: null,
    editedAudition: "mix",
  });
});

afterEach(() => {
  vi.restoreAllMocks();
  window.localStorage.removeItem(AUTO_MIX_PREF_KEY);
});

const audition = () => useDawStore.getState().auditionMode;

function PlayerWithTimeline() {
  useDawKeymapListener();
  return (
    <>
      <div role="region" aria-label="Timeline" tabIndex={-1} />
      <PlayerBar />
    </>
  );
}

describe("PlayerBar", () => {
  it("hears the original while A is held and goes back to the mode it left", async () => {
    useDawStore.setState({ auditionMode: "fx", editedAudition: "fx" });
    render(<PlayerBar />);
    const a = screen.getByRole("button", { name: "Original" });
    fireEvent.pointerDown(a, { button: 0 });
    await waitFor(() => expect(audition()).toBe("raw"));
    vi.spyOn(performance, "now").mockReturnValue(performance.now() + 600);
    fireEvent.pointerUp(a);
    await waitFor(() => expect(audition()).toBe("fx"));
  });

  it("latches the original on a quick press, and B goes back to the mix", async () => {
    const user = userEvent.setup();
    render(<PlayerBar />);
    await user.click(screen.getByRole("button", { name: "Original" }));
    await waitFor(() => expect(audition()).toBe("raw"));
    await user.click(screen.getByRole("button", { name: "Edited" }));
    await waitFor(() => expect(audition()).toBe("mix"));
  });

  it("B goes back to Without mix processing after Original was picked from the menu", async () => {
    const user = userEvent.setup();
    render(<PlayerBar />);
    const pick = async (name: string) => {
      fireEvent.contextMenu(screen.getByRole("group", { name: "Audition" }));
      await user.click(await screen.findByRole("menuitemradio", { name }));
    };
    await pick("Without mix processing");
    await waitFor(() => expect(audition()).toBe("fx"));
    await pick("Original");
    await waitFor(() => expect(audition()).toBe("raw"));
    await user.click(screen.getByRole("button", { name: "Edited" }));
    await waitFor(() => expect(audition()).toBe("fx"));
  });

  it("picks Without mix processing from the hear menu", async () => {
    const user = userEvent.setup();
    render(<PlayerBar />);
    fireEvent.contextMenu(screen.getByRole("group", { name: "Audition" }));
    await user.click(
      await screen.findByRole("menuitemradio", {
        name: "Without mix processing",
      }),
    );
    await waitFor(() => expect(audition()).toBe("fx"));
  });

  it("keeps the chosen B mix mode in B's title while A is active", async () => {
    useDawStore.setState({ stage: "review" });
    reviewHear.publish({ canHear: true, hear: () => undefined });
    onTestFinished(() => reviewHear.clear());
    const user = userEvent.setup();
    render(<PlayerBar />);
    const bButton = () => screen.getByRole("button", { name: "Edited" });

    expect(bButton()).toHaveAttribute("title", "Hear the edit — Full mix (B)");
    await user.click(screen.getByRole("button", { name: "Original" }));
    await waitFor(() => expect(audition()).toBe("raw"));
    expect(bButton()).toHaveAttribute("title", "Hear the edit — Full mix (B)");

    fireEvent.contextMenu(screen.getByRole("group", { name: "Audition" }));
    await user.click(
      await screen.findByRole("menuitemradio", {
        name: "Without mix processing",
      }),
    );
    await waitFor(() => expect(audition()).toBe("fx"));
    expect(bButton()).toHaveAttribute(
      "title",
      "Hear the edit — Without mix processing (B)",
    );

    await user.click(screen.getByRole("button", { name: "Original" }));
    await waitFor(() => expect(audition()).toBe("raw"));
    expect(bButton()).toHaveAttribute(
      "title",
      "Hear the edit — Without mix processing (B)",
    );
  });

  it("waits on the project: Play says it is loading", () => {
    useDawStore.setState({ project: null });
    render(<PlayerBar />);
    const play = screen.getByRole("button", { name: "Play" });
    expect(play).toHaveAttribute("aria-disabled", "true");
    expect(play).toHaveAccessibleDescription("Loading…");
    expect(screen.getByText("Loading…")).toBeVisible();
  });

  it("waits on the project: the dock's Comment is disabled, not silently dead", () => {
    useDawStore.setState({
      project: null,
      shellBreakpoint: "phone",
      projectPath: "share:tok",
      guestMode: "comment",
      shareCapabilities: ["comment"],
    });
    render(<PlayerBar placement="dock" />);
    const comment = screen.getByRole("button", { name: /^Comment at/ });
    expect(comment).toHaveAttribute("aria-disabled", "true");
    expect(comment).toHaveAccessibleDescription("Loading…");
  });

  it("gives a guest the mix only: no A/B and no hear menu", () => {
    useDawStore.setState({ guestMode: "edit" });
    render(<PlayerBar />);
    expect(screen.queryByRole("group", { name: "Audition" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Hear options" })).toBeNull();
  });

  describe("source preview", () => {
    const inputs = ["Player", "Space", "palette"] as const;
    const previewAt = (episodePlaying: boolean, hasTrack = true) => {
      useDawStore
        .getState()
        .hydrate(
          "share:player-preview-test",
          minimalProject({ tracks: hasTrack ? [sampleTrack()] : [] }),
        );
      const transport = useDawStore.getState();
      transport.setPlayheadSec(12);
      transport.setIsPlaying(episodePlaying);
      transport.beginSourcePreview({
        ownerId: "selected-range",
        media: { kind: "rendered", url: "blob:range" },
        startSec: 0,
        endSec: 3,
      });
      transport.setTimelineFocused(true);
      return useDawStore.getState().sourcePreview!;
    };
    const press = async (input: (typeof inputs)[number], label: string) => {
      if (input === "Player") {
        await userEvent.click(screen.getByRole("button", { name: label }));
      } else if (input === "Space") {
        screen.getByRole("region", { name: "Timeline" }).focus();
        await userEvent.keyboard(" ");
      } else {
        await act(async () => {
          await executePointerCommand("transport.togglePlay");
        });
      }
    };

    it.each(inputs)(
      "pauses a preview with %s and leaves the episode paused",
      async (input) => {
        previewAt(false);
        render(<PlayerWithTimeline />);
        expect(screen.getByRole("button", { name: "Pause" })).toBeVisible();
        await press(input, "Pause");

        expect(screen.getByRole("button", { name: "Play" })).toBeVisible();
        expect(useDawStore.getState()).toMatchObject({
          sourcePreview: null,
          isPlaying: false,
          playheadSec: 12,
        });
      },
    );

    it.each(inputs)(
      "resumes the episode with %s after a preview ends",
      async (input) => {
        const preview = previewAt(true);
        useDawStore
          .getState()
          .updateSourcePreview(preview.ownerId, preview.generation, 3, true);
        render(<PlayerWithTimeline />);
        expect(screen.getByRole("button", { name: "Play" })).toBeVisible();
        await press(input, "Play");

        expect(screen.getByRole("button", { name: "Pause" })).toBeVisible();
        expect(useDawStore.getState()).toMatchObject({
          sourcePreview: null,
          isPlaying: true,
          playheadSec: 12,
        });
      },
    );

    it("can pause a playing preview even when the episode has no tracks", async () => {
      previewAt(false, false);
      render(<PlayerBar />);
      const pause = screen.getByRole("button", { name: "Pause" });
      expect(pause).not.toHaveAttribute("aria-disabled");
      await userEvent.click(pause);

      expect(
        screen.getByRole("button", { name: "Play" }),
      ).toHaveAccessibleDescription("Import audio to play.");
      expect(useDawStore.getState()).toMatchObject({
        sourcePreview: null,
        isPlaying: false,
        playheadSec: 12,
      });
    });

    it.each([false, true])(
      "plays the episode from its held position after a preview ends (episode was playing: %s)",
      async (episodePlaying) => {
        const preview = previewAt(episodePlaying);
        useDawStore
          .getState()
          .updateSourcePreview(preview.ownerId, preview.generation, 3, true);
        render(<PlayerBar />);
        await userEvent.click(screen.getByRole("button", { name: "Play" }));

        expect(screen.getByRole("button", { name: "Pause" })).toBeVisible();
        expect(useDawStore.getState()).toMatchObject({
          sourcePreview: null,
          isPlaying: true,
          playheadSec: 12,
        });
      },
    );

    it("retries episode audio while a source preview is held", async () => {
      previewAt(false);
      useDawStore.getState().setAudioError("Audio playback failed");
      render(<PlayerBar />);
      await userEvent.click(screen.getByRole("button", { name: "Retry" }));

      expect(useDawStore.getState()).toMatchObject({
        sourcePreview: null,
        audioError: null,
        isPlaying: true,
        playheadSec: 12,
      });
    });
  });

  describe("Comment", () => {
    const comment = () => screen.queryByRole("button", { name: "Comment" });

    it("shows for the host", () => {
      render(<PlayerBar />);
      expect(comment()).toBeInTheDocument();
    });

    it.each([
      ["edit", ["comment"], true],
      ["comment", ["comment"], true],
      ["comment", ["reply"], false],
      ["edit", [], false],
      ["view", [], false],
    ] as const)(
      "on a %s link with %j: shown is %s",
      (guestMode, caps, shown) => {
        useDawStore
          .getState()
          .hydrate("share:player-bar-token", minimalProject());
        useDawStore.setState({
          guestMode,
          shareCapabilities: [...caps],
        });
        render(<PlayerBar />);
        expect(comment() !== null).toBe(shown);
      },
    );

    it("starts a draft at the playhead and stays on Edit", async () => {
      const user = userEvent.setup();
      onTestFinished(registerEditComposer());
      useDawStore.setState({ stage: "edit", playheadSec: 3 });
      render(<PlayerBar />);
      await user.click(comment() as HTMLElement);
      await waitFor(() =>
        expect(useDawStore.getState().commentDraft).toMatchObject({
          startSec: 3,
        }),
      );
      expect(useDawStore.getState().stage).toBe("edit");
    });
  });

  describe("suggestion ticks", () => {
    const edits = [
      pendingEditView({ id: "a", timeline_start: 15 }),
      pendingEditView({ id: "b", timeline_start: 15 }),
      pendingEditView({ id: "c", timeline_start: 30 }),
      pendingEditView({ id: "d", timeline_start: 45, applied: true }),
      pendingEditView({ id: "e", timeline_start: 50, review_required: false }),
      pendingEditView({
        id: "f",
        timeline_start: 55,
        unsure_words: [
          {
            track_id: "host",
            source_id: null,
            word_index: 0,
            text: "um",
            confidence: 0.3,
          },
        ],
      }),
      pendingEditView({ id: "g", timeline_start: null }),
    ];
    const ticks = async () => {
      const user = userEvent.setup();
      useDawStore.setState({ shellBreakpoint: "phone" });
      const { container } = render(<PlayerBar />);
      await user.click(screen.getByRole("button", { name: /Expand player/ }));
      return container.ownerDocument.querySelectorAll(
        ".sys-overview-tick--suggestion",
      );
    };
    const open = (
      key: string,
      guestMode: "edit" | "comment",
      caps: string[],
    ) => {
      useDawStore
        .getState()
        .hydrate(key, minimalProject({ pending_edits: edits }));
      useDawStore.setState({ guestMode, shareCapabilities: caps });
    };

    it("shows an Editor guest a tick per distinct qualifying edit", async () => {
      open("share:player-bar-token", "edit", ["comment", "edit"]);
      expect(await ticks()).toHaveLength(2);
    });

    it("shows a Commenter guest none", async () => {
      open("share:player-bar-token", "comment", ["comment"]);
      expect(await ticks()).toHaveLength(0);
    });

    it("shows the host none", async () => {
      open("/tmp/player-bar/episode.sharecut", "edit", ["comment", "edit"]);
      useDawStore.setState({ guestMode: null });
      expect(await ticks()).toHaveLength(0);
    });
  });

  describe("go to time", () => {
    const withAudio = () => {
      useDawStore.getState().hydrate(
        "/tmp/player-bar/episode.sharecut",
        minimalProject({
          tracks: [sampleTrack()],
          timeline_duration_sec: 3130,
        }),
      );
      useDawStore.setState({ playheadSec: 0, isPlaying: false });
    };

    it.each(["desktop", "tablet"] as const)(
      "types a time into the bar at %s and seeks through the transport",
      async (breakpoint) => {
        withAudio();
        useDawStore.setState({ shellBreakpoint: breakpoint });
        const user = userEvent.setup();
        render(<PlayerBar />);
        expect(
          screen.getByRole("button", { name: "Expand player" }),
        ).toHaveClass("sys-player-expand");
        await user.click(screen.getByRole("button", { name: /Go to time/ }));
        await user.keyboard("12m4s{Enter}");
        await waitFor(() =>
          expect(useDawStore.getState().playheadSec).toBe(724),
        );
        expect(document.querySelector(".sys-player--expanded")).toBeNull();
        await user.click(screen.getByRole("button", { name: /Go to time/ }));
        await user.keyboard("12:04{Enter}");
        expect(useDawStore.getState().playheadSec).toBe(724);
      },
    );

    it("clamps a time past the end to the end of the episode", async () => {
      withAudio();
      useDawStore.setState({ shellBreakpoint: "desktop" });
      const user = userEvent.setup();
      render(<PlayerBar />);
      await user.click(screen.getByRole("button", { name: /Go to time/ }));
      await user.keyboard("2h{Enter}");
      await waitFor(() =>
        expect(useDawStore.getState().playheadSec).toBe(3130),
      );
    });

    it("leaves the playhead alone on Escape and keeps playing on a seek", async () => {
      withAudio();
      useDawStore.setState({
        shellBreakpoint: "desktop",
        playheadSec: 5,
        isPlaying: true,
      });
      const user = userEvent.setup();
      render(<PlayerBar />);
      await user.click(screen.getByRole("button", { name: /Go to time/ }));
      await user.keyboard("{Escape}");
      expect(useDawStore.getState().playheadSec).toBe(5);
      await user.click(screen.getByRole("button", { name: /Go to time/ }));
      await user.keyboard("20{Enter}");
      expect(useDawStore.getState().playheadSec).toBe(20);
      expect(useDawStore.getState().isPlaying).toBe(true);
    });

    it("lets a guest on an Editor link seek too", async () => {
      withAudio();
      useDawStore.getState().hydrate(
        "share:player-bar-token",
        minimalProject({
          tracks: [sampleTrack()],
          timeline_duration_sec: 3130,
        }),
        "edit",
        ["view", "play", "comment", "edit"],
      );
      useDawStore.setState({ shellBreakpoint: "desktop", playheadSec: 0 });
      const user = userEvent.setup();
      render(<PlayerBar />);
      await user.click(screen.getByRole("button", { name: /Go to time/ }));
      await user.keyboard("30{Enter}");
      expect(useDawStore.getState().playheadSec).toBe(30);
    });

    it("expands the card from the time on a phone, and the card has the field", async () => {
      withAudio();
      useDawStore.setState({ shellBreakpoint: "phone" });
      const user = userEvent.setup();
      render(<PlayerBar />);
      await user.click(screen.getByRole("button", { name: /Expand player/ }));
      expect(document.querySelector(".sys-player--expanded")).not.toBeNull();
      await user.click(screen.getByRole("button", { name: /Go to time/ }));
      await user.keyboard("12:04{Enter}");
      expect(useDawStore.getState().playheadSec).toBe(724);
    });

    it.each(["desktop", "tablet"] as const)(
      "expands from the chevron at %s, collapses from the card, and keeps the field in both",
      async (breakpoint) => {
        withAudio();
        useDawStore.setState({ shellBreakpoint: breakpoint });
        const user = userEvent.setup();
        render(<PlayerBar />);
        await user.click(screen.getByRole("button", { name: "Expand player" }));
        expect(document.querySelector(".sys-player--expanded")).not.toBeNull();
        await user.click(
          screen.getByRole("button", { name: "Collapse player" }),
        );
        expect(document.querySelector(".sys-player--expanded")).toBeNull();
        expect(
          screen.getByRole("button", { name: /Go to time/ }),
        ).toBeInTheDocument();
      },
    );

    it("keeps the card open when the shell grows from phone to desktop, and it still collapses", async () => {
      withAudio();
      useDawStore.setState({ shellBreakpoint: "phone" });
      const user = userEvent.setup();
      render(<PlayerBar />);
      await user.click(screen.getByRole("button", { name: /Expand player/ }));
      act(() => useDawStore.setState({ shellBreakpoint: "desktop" }));
      expect(document.querySelector(".sys-player--expanded")).not.toBeNull();
      await user.click(screen.getByRole("button", { name: "Collapse player" }));
      expect(
        screen.getByRole("button", { name: /Go to time/ }),
      ).toBeInTheDocument();
      act(() => useDawStore.setState({ shellBreakpoint: "phone" }));
      expect(document.querySelector(".sys-player--expanded")).toBeNull();
      expect(
        screen.getByRole("button", { name: /Expand player/ }),
      ).toBeInTheDocument();
      expect(document.querySelector(".sys-player-expand")).toBeNull();
    });

    it("gives the phone dock neither Expand player nor a time field", () => {
      withAudio();
      useDawStore.setState({ shellBreakpoint: "phone" });
      render(<PlayerBar placement="dock" />);
      expect(
        screen.queryByRole("button", { name: /Expand player|Go to time/ }),
      ).toBeNull();
    });
  });

  describe("status", () => {
    it.each(["dock", "card"] as const)(
      "puts shared audio recovery and its Retry in the alert slot for the %s",
      async (placement) => {
        const message =
          "Shared audio unavailable. Ask the host to check the link.";
        useDawStore
          .getState()
          .hydrate(
            "share:damaged-audio",
            minimalProject({ tracks: [sampleTrack()] }),
          );
        useDawStore.getState().setAudioError(message);
        const { container } = render(
          <FrameAlerts>
            {placement === "dock" ? (
              <PlayerBar placement="dock" />
            ) : (
              <GuestPlayerCard />
            )}
          </FrameAlerts>,
        );
        const alert = screen.getByText(message);
        expect(alert).toBeVisible();
        expect(alert.closest('[role="status"]')).not.toBeNull();
        const status = alert.closest<HTMLElement>('[role="status"]')!;
        expect(
          within(status).getByRole("button", { name: "Retry audio" }),
        ).toBeVisible();
        expect(screen.getAllByRole("button", { name: /retry/i })).toHaveLength(
          1,
        );
        expect(screen.queryByText("Audio error")).toBeNull();
        await expectNoA11yViolations(container);

        act(() => useDawStore.getState().setAudioError("Failed to load audio"));
        expect(screen.queryByText(message)).toBeNull();
        expect(screen.getByText("Audio failed to load")).toBeVisible();
        expect(within(status).queryByRole("button")).toBeNull();
        expect(screen.getAllByRole("button", { name: /retry/i })).toHaveLength(
          1,
        );

        act(() => useDawStore.getState().setAudioError("Reconnect for audio"));
        expect(screen.getByText("Reconnect for audio")).toBeVisible();
        expect(
          within(status).queryAllByRole("button", { name: "Retry audio" }),
        ).toHaveLength(placement === "dock" ? 1 : 0);
        expect(screen.getAllByRole("button", { name: /retry/i })).toHaveLength(
          1,
        );
      },
    );

    it("says No mix yet when Play found no mix to play", () => {
      useDawStore
        .getState()
        .setProject(
          minimalProject({ tracks: [sampleTrack({ stem_is_fresh: true })] }),
        );
      useDawStore.setState({ audioError: NO_PREVIEW_ERROR });
      render(<PlayerBar />);
      expect(screen.getByText("No mix yet")).toBeVisible();
      expect(screen.queryByText("Audio error")).toBeNull();
    });

    it("says Updating mix, not a stale label, while the automatic rebuild is on its way", () => {
      useDawStore.getState().setProject(
        minimalProject({
          tracks: [sampleTrack({ stem_is_fresh: true })],
          render_status: {
            needs_rerender: true,
            reconciliation: { stale: false },
            premix: { exists: true },
          },
        }),
      );
      render(<PlayerBar />);
      expect(screen.getByText("Updating mix")).toBeVisible();
      expect(screen.queryByText("Mix out of date")).toBeNull();
      expect(
        screen.queryByRole("button", { name: "Refresh mix now" }),
      ).toBeNull();
    });

    it("says No mix yet for a project whose mix was never rendered", () => {
      window.localStorage.setItem(AUTO_MIX_PREF_KEY, "off");
      useDawStore.getState().setProject(
        minimalProject({
          tracks: [sampleTrack()],
          render_status: {
            needs_rerender: false,
            reconciliation: { stale: false },
            premix: { exists: false },
          },
        }),
      );
      render(<PlayerBar />);
      expect(screen.getByText("No mix yet")).toBeVisible();
    });

    it("says Mix out of date for an old mix with Refresh when auto mix is paused, and nothing for a fresh one", () => {
      window.localStorage.setItem(AUTO_MIX_PREF_KEY, "off");
      useDawStore.getState().setProject(
        minimalProject({
          tracks: [sampleTrack({ stem_is_fresh: true })],
          render_status: {
            needs_rerender: true,
            reconciliation: { stale: false },
            premix: { exists: true },
          },
        }),
      );
      const { unmount } = render(<PlayerBar />);
      expect(screen.getByText("Mix out of date")).toBeVisible();
      expect(
        screen.getByRole("button", { name: "Refresh mix now" }),
      ).toBeVisible();
      unmount();
      useDawStore.getState().setProject(
        minimalProject({
          tracks: [sampleTrack({ stem_is_fresh: true })],
          render_status: {
            needs_rerender: false,
            reconciliation: { stale: false },
            premix: { exists: true },
          },
        }),
      );
      render(<PlayerBar />);
      expect(screen.queryByText(/Mix out of date|No mix yet/)).toBeNull();
    });

    it("gives an empty project's Play its reason as a description and a status line", () => {
      render(<PlayerBar />);
      const play = screen.getByRole("button", { name: "Play" });
      expect(play).toHaveAttribute("aria-disabled", "true");
      expect(play).toHaveAccessibleDescription("Import audio to play.");
      expect(screen.getByText("Import audio to play.")).toBeVisible();
    });

    it("leaves Play enabled when the mix is only stale", () => {
      useDawStore.getState().setProject(
        minimalProject({
          tracks: [sampleTrack({ stem_is_fresh: true })],
          render_status: {
            needs_rerender: true,
            reconciliation: { stale: false },
            premix: { exists: true },
          },
        }),
      );
      render(<PlayerBar />);
      expect(screen.getByRole("button", { name: "Play" })).not.toHaveAttribute(
        "aria-disabled",
      );
    });
  });
});

describe("PlayerBar A and B keys on Review", () => {
  const hear = vi.fn();
  beforeEach(() => {
    hear.mockClear();
    useDawStore.setState({ stage: "review" });
  });
  afterEach(() => reviewHear.clear());

  it.each([
    ["a", "Original", "A"],
    ["b", "Edited", "B"],
  ] as const)("sends %s pressed on %s to the stage", (key, name, side) => {
    reviewHear.publish({ canHear: true, hear });
    render(<PlayerBar />);
    const button = screen.getByRole("button", { name });
    const allowed = fireEvent.keyDown(button, { key });
    expect(hear).toHaveBeenCalledWith(side);
    expect(allowed).toBe(false);
  });

  it("leaves the key alone when the stage cannot hear a side", () => {
    reviewHear.publish({ canHear: false, hear });
    render(<PlayerBar />);
    const allowed = fireEvent.keyDown(
      screen.getByRole("button", { name: "Original" }),
      { key: "a" },
    );
    expect(hear).not.toHaveBeenCalled();
    expect(allowed).toBe(true);
  });

  it("leaves a chord with a modifier alone", () => {
    reviewHear.publish({ canHear: true, hear });
    render(<PlayerBar />);
    fireEvent.keyDown(screen.getByRole("button", { name: "Original" }), {
      key: "a",
      ctrlKey: true,
    });
    expect(hear).not.toHaveBeenCalled();
  });

  it("also works on the expanded Player", async () => {
    reviewHear.publish({ canHear: true, hear });
    render(<PlayerBar />);
    await userEvent.click(
      screen.getByRole("button", { name: /Expand player/ }),
    );
    fireEvent.keyDown(screen.getByRole("button", { name: "Edited" }), {
      key: "b",
    });
    expect(hear).toHaveBeenCalledWith("B");
  });
});
