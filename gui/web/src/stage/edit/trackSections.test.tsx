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
import {
  applyDuckingCommand,
  clearExtractedRoomToneBedCommand,
  type DuckingPlan,
  extractRoomToneBedCommand,
  loadHostRecordSessions,
  previewDucking,
  replaceRoomToneBedCommand,
  setEffectBypass,
} from "../../api";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { shareProjectKey } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { expectNoA11yViolations } from "../../test/a11y";
import { expectTip } from "../../test/expectTip";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import { SAVED_MUTE_READ_ONLY_NOTE } from "../../tracks/trackMuteCopy";
import type { ProjectView, TrackView } from "../../types/project";
import { ApiError } from "../../utils/apiError";
import { inspectorHeading } from "./inspectorHeading";
import { SectionsBody } from "./SectionsBody";

const setTrackMetaCommand = vi.fn();
const setTrackFaderCommand = vi.fn(async (..._args: unknown[]) => ({}));

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  setTrackMetaCommand: (...args: unknown[]) => setTrackMetaCommand(...args),
  setTrackFaderCommand: (...args: unknown[]) => setTrackFaderCommand(...args),
  setEffectBypass: vi.fn(async () => undefined),
  previewDucking: vi.fn(),
  applyDuckingCommand: vi.fn(),
  extractRoomToneBedCommand: vi.fn(async () => ({
    done: true,
    historyHead: null,
  })),
  clearExtractedRoomToneBedCommand: vi.fn(async () => ({
    done: true,
    historyHead: null,
  })),
  replaceRoomToneBedCommand: vi.fn(async () => ({
    done: true,
    historyHead: null,
  })),
  loadHostRecordSessions: vi.fn(async () => []),
}));

const hostTrack: TrackView = sampleTrack({
  id: "host",
  label: "Host",
  media_path: null,
});
const withAudio: TrackView = { ...hostTrack, media_path: "raw/host.wav" };

type Effects = ProjectView["effects_by_track"][string];

function open(
  track: TrackView = hostTrack,
  effects: Effects = [],
  access?: "view" | "edit",
  kind: "track" | "envelope" = "track",
  others: readonly TrackView[] = [],
) {
  const project = minimalProject({
    tracks: [track, ...others],
    effects_by_track: { [track.id]: effects },
  });
  if (access)
    useDawStore.getState().hydrate(shareProjectKey("tok"), project, access);
  else useDawStore.getState().hydrate("/tmp/ep.json", project);
  useDawStore.setState({
    selection: { kind, trackId: track.id },
    prepareFocusTrackId: null,
  });
  return render(<SectionsBody withRange={false} />);
}

beforeEach(() => {
  vi.mocked(previewDucking).mockReset();
  vi.mocked(previewDucking).mockReturnValue(new Promise(() => {}));
  vi.mocked(applyDuckingCommand).mockReset();
  setTrackMetaCommand.mockReset();
  setTrackFaderCommand.mockClear();
  vi.mocked(setEffectBypass).mockClear();
  clearRegisteredCommands();
  registerDawCommands();
  useDawStore.getState().setLayerVisible("showLevels", false);
  useDawStore.setState({ knownPeople: [] });
});

afterEach(() => {
  clearRegisteredCommands();
});

describe("track content", () => {
  it("heads the sheet by the track label and names its native fields", async () => {
    const { container } = open();
    expect(
      inspectorHeading(
        { kind: "track", trackId: "host" },
        useDawStore.getState().project,
      ).name,
    ).toBe("Host");
    expect(screen.getByRole("group", { name: "Kind" })).toBeVisible();
    expect(screen.getByRole("spinbutton", { name: "Level" })).toBeVisible();
    await expectNoA11yViolations(container);
  });

  it("shows Kind as a group with Voice pressed on a dialogue track and sends the role for Music", async () => {
    const user = userEvent.setup();
    setTrackMetaCommand.mockResolvedValue({});
    open();
    const group = screen.getByRole("group", { name: "Kind" });
    expect(
      within(group).getByRole("button", { name: "Voice" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      within(group).getByRole("button", { name: "Music" }),
    ).toHaveAttribute("aria-pressed", "false");
    await user.click(within(group).getByRole("button", { name: "Music" }));
    expect(setTrackMetaCommand).toHaveBeenCalledExactlyOnceWith(
      "/tmp/ep.json",
      "host",
      { role: "music" },
      undefined,
    );
  });

  it("lists the episode's people with this track's speaker checked and sends the picked name", async () => {
    const user = userEvent.setup();
    setTrackMetaCommand.mockResolvedValue({});
    const { container } = open(
      { ...hostTrack, speaker: "Mira" },
      [],
      undefined,
      "track",
      [sampleTrack({ id: "guest", label: "Guest", speaker: "Tomas" })],
    );
    await expectNoA11yViolations(container);
    const people = screen.getByRole("radiogroup", {
      name: "Person",
    });
    expect(
      within(people)
        .getAllByRole("radio")
        .map((radio) => [
          radio.querySelector(".sys-picker-name")?.textContent,
          radio.getAttribute("aria-checked"),
        ]),
    ).toEqual([
      ["Mira", "true"],
      ["Tomas", "false"],
    ]);
    await user.click(within(people).getByRole("radio", { name: /Tomas/ }));
    expect(setTrackMetaCommand).toHaveBeenCalledExactlyOnceWith(
      "/tmp/ep.json",
      "host",
      { speaker: "Tomas" },
      { speaker: expect.any(String) },
    );
    await user.click(within(people).getByRole("radio", { name: /Mira/ }));
    expect(setTrackMetaCommand).toHaveBeenCalledTimes(1);
  });

  describe("a person whose only track went to someone else", () => {
    const names = () =>
      within(screen.getByRole("radiogroup", { name: "Person" }))
        .getAllByRole("radio")
        .map((radio) => radio.querySelector(".sys-picker-name")?.textContent);
    const setHostSpeaker = (speaker: string) =>
      act(() => {
        const project = useDawStore.getState().project;
        if (!project) throw new Error("no project");
        useDawStore.setState({
          project: {
            ...project,
            tracks: project.tracks.map((t) =>
              t.id === "host" ? { ...t, speaker } : t,
            ),
          },
        });
      });

    it("stays in the list after you pick someone else for the track", async () => {
      const user = userEvent.setup();
      setTrackMetaCommand.mockResolvedValue({});
      open({ ...hostTrack, speaker: "Mira" }, [], undefined, "track", [
        sampleTrack({ id: "guest", label: "Guest", speaker: "Tomas" }),
      ]);
      expect(names()).toEqual(["Mira", "Tomas"]);
      await user.click(
        within(screen.getByRole("radiogroup", { name: "Person" })).getByRole(
          "radio",
          { name: /Tomas/ },
        ),
      );
      setHostSpeaker("Tomas");
      expect(names()).toEqual(["Tomas", "Mira"]);
    });

    it("is not kept when the save is refused", async () => {
      const user = userEvent.setup();
      setTrackMetaCommand.mockRejectedValue(new Error("no"));
      open({ ...hostTrack, speaker: "Mira" }, [], undefined, "track", [
        sampleTrack({ id: "guest", label: "Guest", speaker: "Tomas" }),
      ]);
      await user.click(
        within(screen.getByRole("radiogroup", { name: "Person" })).getByRole(
          "radio",
          { name: /Tomas/ },
        ),
      );
      await waitFor(() => expect(setTrackMetaCommand).toHaveBeenCalled());
      await act(async () => {});
      setHostSpeaker("Mria");
      expect(names()).toEqual(["Mria", "Tomas"]);
    });

    it("is not kept when the person still has another track", async () => {
      const user = userEvent.setup();
      setTrackMetaCommand.mockResolvedValue({});
      open({ ...hostTrack, speaker: "Mira" }, [], undefined, "track", [
        sampleTrack({ id: "guest", label: "Guest", speaker: "Tomas" }),
        sampleTrack({ id: "other", label: "Other", speaker: "Mira" }),
      ]);
      await user.click(
        within(screen.getByRole("radiogroup", { name: "Person" })).getByRole(
          "radio",
          { name: /Tomas/ },
        ),
      );
      setHostSpeaker("Tomas");
      expect(useDawStore.getState().knownPeople).toEqual([]);
    });

    it("is gone when the name was changed some other way", () => {
      open({ ...hostTrack, speaker: "Mria" }, [], undefined, "track", [
        sampleTrack({ id: "guest", label: "Guest", speaker: "Tomas" }),
      ]);
      setHostSpeaker("Mira");
      expect(names()).toEqual(["Mira", "Tomas"]);
    });
  });

  it("adds a new person from Add person on Enter", async () => {
    const user = userEvent.setup();
    setTrackMetaCommand.mockResolvedValue({});
    open({ ...hostTrack, speaker: "Mira" });
    await user.click(screen.getByRole("button", { name: "Add person" }));
    await user.type(
      screen.getByRole("textbox", { name: "Name of the new person" }),
      "Priya{Enter}",
    );
    expect(setTrackMetaCommand).toHaveBeenCalledExactlyOnceWith(
      "/tmp/ep.json",
      "host",
      { speaker: "Priya" },
      { speaker: expect.any(String) },
    );
    expect(screen.getByRole("button", { name: "Add person" })).toHaveFocus();
  });

  it("keeps the typed name open with the reason when the host refuses Add person", async () => {
    const user = userEvent.setup();
    setTrackMetaCommand.mockRejectedValue(
      new Error("Only the host can do that"),
    );
    open({ ...hostTrack, speaker: "Mira" });
    await user.click(screen.getByRole("button", { name: "Add person" }));
    const field = screen.getByRole("textbox", {
      name: "Name of the new person",
    });
    await user.type(field, "Priya{Enter}");
    expect(
      await screen.findAllByText("Only the host can do that"),
    ).not.toHaveLength(0);
    expect(field).toHaveValue("Priya");
    expect(screen.queryByRole("button", { name: "Add person" })).toBeNull();
  });

  it("explains the metadata wait locally and keeps one live announcement with Effects", async () => {
    const user = userEvent.setup();
    let finish!: () => void;
    setTrackMetaCommand.mockReturnValueOnce(
      new Promise((resolve) => {
        finish = () => resolve({});
      }),
    );
    const { container } = open(hostTrack, [
      { effect: "acompressor", params: {} },
    ]);
    const kind = screen.getByRole("group", { name: "Kind" });
    const metadata = container.querySelector(
      '.track-meta-kind [role="status"]',
    )!;
    const effect = screen.getByRole("switch", { name: "acompressor" });
    expect(metadata).toBeEmptyDOMElement();
    await user.click(within(kind).getByRole("button", { name: "Other" }));
    const reason = "Wait for the current action to finish.";
    expect(metadata).toHaveTextContent(reason);
    expect(
      screen
        .getAllByRole("status")
        .filter((status) => status.textContent === reason),
    ).toEqual([metadata]);
    for (const button of within(kind).getAllByRole("button")) {
      expect(button).toBeGated();
      expect(button).toHaveAccessibleDescription(reason);
    }
    const localEffect = document.getElementById(
      effect.getAttribute("aria-describedby")!,
    );
    expect(localEffect).toBeVisible();
    expect(localEffect).toHaveTextContent(reason);
    expect(localEffect).toHaveClass("track-effect-wait");
    expect(effect).toBeDisabled();
    await act(async () => finish());
    expect(metadata).toBeEmptyDOMElement();
    for (const button of within(kind).getAllByRole("button")) {
      expect(button).toBeEnabled();
      expect(button).toHaveAccessibleDescription(
        button.getAttribute("aria-label")!,
      );
    }
    expect(effect).toBeEnabled();
    expect(effect).not.toHaveAttribute("aria-describedby");
    expect(setTrackMetaCommand).toHaveBeenCalledTimes(1);
  });

  it("sends one speaker write while the first is still saving", async () => {
    const user = userEvent.setup();
    let settle: (value: object) => void = () => undefined;
    setTrackMetaCommand.mockReturnValue(
      new Promise((resolve) => {
        settle = resolve;
      }),
    );
    open({ ...hostTrack, speaker: "Mira" }, [], undefined, "track", [
      sampleTrack({ id: "guest", label: "Guest", speaker: "Tomas" }),
      sampleTrack({ id: "third", label: "Third", speaker: "Priya" }),
    ]);
    const people = screen.getByRole("radiogroup", { name: "Person" });
    await user.click(within(people).getByRole("radio", { name: /Tomas/ }));
    const reason = "Wait for the current action to finish.";
    expect(screen.getByText(reason)).toBeVisible();
    expect(screen.getByText(reason).closest('[role="status"]')).not.toBeNull();
    for (const radio of within(people).getAllByRole("radio")) {
      expect(radio).toBeEnabled();
      expect(radio).toHaveAccessibleDescription(reason);
    }
    await user.click(within(people).getByRole("radio", { name: /Priya/ }));
    expect(setTrackMetaCommand).toHaveBeenCalledTimes(1);
    await act(async () => {
      settle({});
    });
    expect(screen.queryByText(reason)).toBeNull();
    for (const radio of within(people).getAllByRole("radio")) {
      expect(radio).not.toHaveAttribute("aria-describedby");
    }
  });

  it("sends nothing when Add person is given the track's own speaker", async () => {
    const user = userEvent.setup();
    open({ ...hostTrack, speaker: "Mira" });
    await user.click(screen.getByRole("button", { name: "Add person" }));
    await user.type(
      screen.getByRole("textbox", { name: "Name of the new person" }),
      "mira{Enter}",
    );
    expect(setTrackMetaCommand).not.toHaveBeenCalled();
  });

  it("has no empty Person row when the episode has no people", () => {
    const { container } = open({ ...hostTrack, speaker: null });
    expect(screen.queryByRole("radiogroup")).toBeNull();
    expect(screen.getByRole("button", { name: "Add person" })).toBeVisible();
    const rows = [...container.querySelectorAll(".sys-inspector-row")];
    expect(rows.filter((row) => row.children.length === 0)).toEqual([]);
    expect(rows.filter((row) => row.textContent?.trim() === "").length).toBe(0);
  });

  it("picks the existing person when the typed name matches one, ignoring case", async () => {
    const user = userEvent.setup();
    setTrackMetaCommand.mockResolvedValue({});
    open({ ...hostTrack, speaker: null }, [], undefined, "track", [
      sampleTrack({ id: "guest", label: "Guest", speaker: "Mira" }),
    ]);
    await user.click(screen.getByRole("button", { name: "Add person" }));
    await user.type(
      screen.getByRole("textbox", { name: "Name of the new person" }),
      "mira{Enter}",
    );
    expect(setTrackMetaCommand).toHaveBeenCalledExactlyOnceWith(
      "/tmp/ep.json",
      "host",
      { speaker: "Mira" },
      { speaker: expect.any(String) },
    );
  });

  it("refuses an empty name and returns focus to Add person on Escape", async () => {
    const user = userEvent.setup();
    open({ ...hostTrack, speaker: "Mira" });
    await user.click(screen.getByRole("button", { name: "Add person" }));
    await user.type(
      screen.getByRole("textbox", { name: "Name of the new person" }),
      "{Enter}",
    );
    expect(screen.getByText("Enter a person's name.")).toBeVisible();
    expect(setTrackMetaCommand).not.toHaveBeenCalled();
    await user.keyboard("{Escape}");
    expect(screen.getByRole("button", { name: "Add person" })).toHaveFocus();
  });

  it("has no Person row or Add person on a music track", () => {
    open({ ...hostTrack, role: "music", speaker: "Mira" });
    expect(screen.queryByRole("radiogroup")).toBeNull();
    expect(screen.queryByRole("button", { name: "Add person" })).toBeNull();
    expect(
      within(screen.getByRole("group", { name: "Kind" })).getByRole("button", {
        name: "Music",
      }),
    ).toHaveAttribute("aria-pressed", "true");
  });

  it("keeps an intro track on Music and sends nothing for Music, but writes dialogue for Voice", async () => {
    const user = userEvent.setup();
    setTrackMetaCommand.mockResolvedValue({});
    open({ ...hostTrack, role: "intro" });
    const group = screen.getByRole("group", { name: "Kind" });
    expect(
      within(group).getByRole("button", { name: "Music" }),
    ).toHaveAttribute("aria-pressed", "true");
    await user.click(within(group).getByRole("button", { name: "Music" }));
    expect(setTrackMetaCommand).not.toHaveBeenCalled();
    await user.click(within(group).getByRole("button", { name: "Voice" }));
    expect(setTrackMetaCommand).toHaveBeenCalledExactlyOnceWith(
      "/tmp/ep.json",
      "host",
      { role: "dialogue" },
      undefined,
    );
  });

  it("opens the same sheet for the track-level envelope selection", () => {
    open(hostTrack, [], undefined, "envelope");
    expect(screen.getByRole("spinbutton", { name: "Level" })).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Show volume envelope" }),
    ).toBeVisible();
  });

  it("leaves the body to the range fields while a range is armed", () => {
    open();
    act(() => {
      useDawStore.setState({ rangeArmed: true });
    });
    expect(screen.queryByRole("textbox", { name: "Name" })).toBeNull();
    act(() => {
      useDawStore.setState({ rangeArmed: false });
    });
  });

  it("says when the track is gone", () => {
    open();
    act(() => {
      useDawStore.setState({ selection: { kind: "track", trackId: "nope" } });
    });
    expect(screen.getByText("Track not found")).toBeVisible();
  });

  it("starts with the envelope hidden and changes visibility without changing the project", async () => {
    const user = userEvent.setup();
    expect(useDawStore.getInitialState().layers.showLevels).toBe(false);
    open();
    const project = useDawStore.getState().project;
    await user.click(
      screen.getByRole("button", { name: "Show volume envelope" }),
    );
    expect(useDawStore.getState().layers.showLevels).toBe(true);
    expect(useDawStore.getState().project).toBe(project);
    await user.click(
      screen.getByRole("button", { name: "Hide volume envelope" }),
    );
    expect(useDawStore.getState().layers.showLevels).toBe(false);
    expect(useDawStore.getState().project).toBe(project);
  });

  it("commits Level once as the fader write", async () => {
    open();
    const field = screen.getByRole("spinbutton", { name: "Level" });
    await act(async () => {
      fireEvent.keyDown(field, { key: "Enter" });
    });
    const input = screen.getByRole("textbox", { name: "Level" });
    fireEvent.change(input, { target: { value: "-6" } });
    await act(async () => {
      fireEvent.keyDown(input, { key: "Enter" });
    });
    await vi.waitFor(() => {
      expect(setTrackFaderCommand).toHaveBeenCalledTimes(1);
    });
    expect(setTrackFaderCommand).toHaveBeenCalledWith(
      "/tmp/ep.json",
      "host",
      -6,
    );
  });

  it("shows a rejected Level write as an alert", async () => {
    setTrackFaderCommand.mockRejectedValueOnce(new Error("offline"));
    open();
    await act(async () => {
      fireEvent.keyDown(screen.getByRole("spinbutton", { name: "Level" }), {
        key: "Enter",
      });
    });
    const input = screen.getByRole("textbox", { name: "Level" });
    fireEvent.change(input, { target: { value: "3" } });
    await act(async () => {
      fireEvent.keyDown(input, { key: "Enter" });
    });
    expect(await screen.findByRole("alert")).toBeVisible();
  });

  it("notes the staging gain, what the track plays at and the balance state", () => {
    const view = open({
      ...hostTrack,
      role: "dialogue",
      gain_db: -2,
      fader_db: -3,
      balance_stale: true,
      balance_measured_lufs: -24.5,
      balance_ungated: true,
    });
    expect(
      screen.getByText("Staging gain −2.0 dB; plays at −5.0 dB"),
    ).toBeVisible();
    expect(
      screen.getByText("Balance stale · -24.5 LUFS · includes pauses"),
    ).toBeVisible();
    view.unmount();
    open({ ...hostTrack, role: "music", gain_db: 0, fader_db: -3 }, [], "view");
    expect(
      screen.getByText(
        "Only the host and editors can change the volume. Staging gain 0.0 dB; plays at −3.0 dB",
      ),
    ).toBeVisible();
    expect(screen.queryByText(/^Balance/)).toBeNull();
  });
  it.each<[TrackView["missing_cleaned_files"], string]>([
    [
      ["debleed"],
      "Plays the raw recording, because its bleed removal file is missing. Run Prepare to make it again.",
    ],
    [
      ["debleed", "gate_fill"],
      "Plays the raw recording, because its bleed removal and gap fill files are missing. Run Prepare to make them again.",
    ],
    [
      ["gate_fill"],
      "Plays without its gap fill, because that file is missing. Run Prepare to make it again.",
    ],
  ])("says what a track plays without %s", (missing, text) => {
    const track: TrackView = { ...hostTrack, missing_cleaned_files: missing };
    const view = open(track);
    expect(screen.getByText(text)).toBeVisible();
    view.unmount();
    open(track, [], "view");
    expect(screen.queryByText(text)).toBeNull();
  });
  it("tells a read-only guest a saved mute cannot be undone", () => {
    open({ ...hostTrack, muted: true }, [], "view");
    const reason = screen.getByText(SAVED_MUTE_READ_ONLY_NOTE);
    expect(reason).toBeVisible();
    expect(screen.getByRole("button", { name: /^Mute/ })).toHaveAttribute(
      "aria-describedby",
      reason.id,
    );
  });
  it("shows an editor no saved mute note", () => {
    open({ ...hostTrack, muted: true });
    expect(screen.queryByText(SAVED_MUTE_READ_ONLY_NOTE)).toBeNull();
  });
  it("reads Mute and Solo from the shared buttons", () => {
    open();
    expect(screen.getByRole("button", { name: /^Mute/ })).toBeVisible();
    expect(screen.getByRole("button", { name: /^Solo/ })).toBeVisible();
  });

  it("effect params read as text, not JSON", async () => {
    const { container } = open(hostTrack, [
      { effect: "acompressor", params: { threshold_db: -18, ratio: 3 } },
    ]);
    expect(screen.getByText("threshold -18 dB · ratio 3")).toBeInTheDocument();
    expect(container.textContent).not.toContain("{");
    await expectNoA11yViolations(container);
  });

  it("passes the effect name so per-effect units apply", () => {
    open(hostTrack, [{ effect: "deesser", params: { frequency: 0.5 } }]);
    expect(screen.getByText("frequency (0–1) 0.5")).toBeInTheDocument();
    expect(screen.queryByText(/0\.5 Hz/)).toBeNull();
  });

  it("turns an effect off by its index and reads state as text for a viewer", async () => {
    const user = userEvent.setup();
    const effects: Effects = [
      { effect: "acompressor", params: {} },
      { effect: "deesser", params: {}, bypass: true },
    ];
    const { unmount } = open(hostTrack, effects);
    await user.click(screen.getByRole("switch", { name: "acompressor" }));
    expect(setEffectBypass).toHaveBeenCalledWith(
      "/tmp/ep.json",
      "host",
      0,
      true,
      effects[0],
    );
    expect(screen.getByRole("switch", { name: "acompressor" })).toBeChecked();
    expect(screen.getByRole("switch", { name: "deesser" })).not.toBeChecked();
    unmount();
    open(hostTrack, effects, "view");
    expect(screen.queryByRole("switch")).toBeNull();
    expect(screen.getByText("on")).toBeVisible();
    expect(screen.getByText("off")).toBeVisible();
  });

  it("explains the wait on both effect switches until a save settles", async () => {
    const user = userEvent.setup();
    let finishSave!: () => void;
    vi.mocked(setEffectBypass).mockReturnValueOnce(
      new Promise<void>((resolve) => {
        finishSave = resolve;
      }),
    );
    open(hostTrack, [
      { effect: "acompressor", params: {} },
      { effect: "deesser", params: {} },
    ]);
    const compressor = screen.getByRole("switch", { name: "acompressor" });
    const deesser = screen.getByRole("switch", { name: "deesser" });
    await user.click(compressor);
    const reason = "Wait for the current action to finish.";
    const note = document.getElementById(
      compressor.getAttribute("aria-describedby")!,
    );
    expect(note).toBeVisible();
    expect(note).toHaveTextContent(reason);
    expect(note).toHaveClass("track-effect-wait");
    expect(
      screen
        .getAllByRole("status")
        .filter((status) => status.textContent === reason),
    ).toHaveLength(1);
    for (const control of [compressor, deesser]) {
      expect(control).toBeDisabled();
      expect(control).toHaveAccessibleDescription(reason);
    }
    await user.click(deesser);
    expect(setEffectBypass).toHaveBeenCalledTimes(1);
    await act(async () => finishSave());
    expect(compressor).toBeEnabled();
    expect(deesser).toBeEnabled();
    expect(compressor).not.toHaveAttribute("aria-describedby");
    expect(deesser).not.toHaveAttribute("aria-describedby");
    expect(
      screen.queryByText("Wait for the current action to finish.", {
        exact: true,
      }),
    ).toBeNull();
  });

  it("shows a failed effect toggle as an alert", async () => {
    const user = userEvent.setup();
    let refuseSave!: (error: Error) => void;
    vi.mocked(setEffectBypass).mockReturnValueOnce(
      new Promise<void>((_resolve, reject) => {
        refuseSave = reject;
      }),
    );
    open(hostTrack, [{ effect: "acompressor", params: {} }]);
    const control = screen.getByRole("switch", { name: "acompressor" });
    await user.click(control);
    expect(control).toBeDisabled();
    expect(control).toHaveAccessibleDescription(
      "Wait for the current action to finish.",
    );
    await act(async () => refuseSave(new Error("no write")));
    expect(await screen.findByRole("alert")).toHaveTextContent("no write");
    expect(control).toBeEnabled();
    expect(control).not.toHaveAttribute("aria-describedby");
    expect(
      screen.queryByText("Wait for the current action to finish.", {
        exact: true,
      }),
    ).toBeNull();
  });

  it("warns when a saved chain contains an unsupported effect", () => {
    const warning =
      "Unsupported effect 'volume' will not be rendered. Remove it from this chain before export.";
    open(hostTrack, [
      { effect: "volume", params: {}, supported: false, warning },
    ]);
    expect(screen.getByText(warning)).toHaveAttribute("role", "status");
  });

  it("offers Import or Replace audio to an editor and leaves Remove track to the Action bar", () => {
    const { unmount } = open();
    expect(screen.getByRole("button", { name: "Import audio…" })).toBeVisible();
    expect(screen.queryByRole("button", { name: "Remove track" })).toBeNull();
    unmount();
    open(withAudio);
    expect(
      screen.getByRole("button", { name: "Replace audio…" }),
    ).toBeVisible();
  });

  describe("Split speakers…", () => {
    it("opens Prepare at the split prompt for a track that has audio", async () => {
      const user = userEvent.setup();
      open(withAudio);
      await user.click(screen.getByRole("button", { name: "Split speakers…" }));
      expect(useDawStore.getState().prepareFocusTrackId).toBe("host");
      expect(useDawStore.getState().stage).toBe("prepare");
    });

    it.each([
      [hostTrack, "Import this track's audio first"],
      [
        { ...withAudio, speaker_split_id: "split_1" },
        "This track is already split by speaker. Merge its speaker tracks or undo the split to split it again.",
      ],
    ])("is disabled with its reason beside it: %#", (track, reason) => {
      open(track);
      const button = screen.getByRole("button", { name: "Split speakers…" });
      expect(button).toBeGated();
      expect(button).toHaveAccessibleDescription(reason);
      expect(screen.getByText(reason, { selector: "p" })).toBeVisible();
    });

    it.each([
      ["music", "music"],
      ["sfx", "other"],
    ])("is not offered on a %s track (%s kind)", (role) => {
      open({ ...withAudio, role });
      expect(
        screen.queryByRole("button", { name: "Split speakers…" }),
      ).toBeNull();
    });

    it("is not offered on a review link", () => {
      open(withAudio, [], "edit");
      expect(
        screen.queryByRole("button", { name: "Split speakers…" }),
      ).toBeNull();
    });
  });

  describe("Room tone", () => {
    it("offers Extract on a voice track with audio and no bed", async () => {
      const user = userEvent.setup();
      open(withAudio);
      expect(screen.getByText("None. Fills use comfort noise.")).toBeVisible();
      await user.click(
        screen.getByRole("button", { name: "Extract room tone" }),
      );
      expect(extractRoomToneBedCommand).toHaveBeenCalledWith(
        "/tmp/ep.json",
        "host",
      );
    });

    it("offers Remove for a bed cut from the track's own audio", async () => {
      const user = userEvent.setup();
      open({ ...withAudio, room_tone_kind: "extracted" });
      expect(
        screen.getByText("Cut from this track's own quiet stretch"),
      ).toBeVisible();
      await user.click(
        screen.getByRole("button", { name: "Remove extracted room tone" }),
      );
      expect(clearExtractedRoomToneBedCommand).toHaveBeenCalledWith(
        "/tmp/ep.json",
        "host",
      );
    });

    it("shows a recorded bed with no button, so it cannot be removed here", () => {
      open({ ...withAudio, room_tone_kind: "recorded" });
      expect(screen.getByText("Recorded for this track")).toBeVisible();
      expect(screen.queryByRole("button", { name: /room tone/i })).toBeNull();
    });

    it("is not offered without audio or on a review link", () => {
      open(hostTrack);
      expect(screen.queryByText("Room tone")).toBeNull();
      open(withAudio, [], "edit");
      expect(screen.queryByText("Room tone")).toBeNull();
    });

    describe("Use room tone from a session", () => {
      const person = (
        participant_id: string,
        display_name: string,
        room_tone: { state: "saved"; track_id: string | null } | null,
      ) => ({
        participant_id,
        display_name,
        role: "guest" as const,
        track_id: room_tone?.track_id ?? null,
        recovery_status: "received" as const,
        missing_takes: [],
        landed_takes: [],
        land_failed_takes: [],
        conflict_reason: null,
        recovery_link: null,
        room_tone,
      });
      const session = (
        session_id: string,
        planned_number: number,
        participants: ReturnType<typeof person>[],
        name: string | null = null,
      ) => ({
        session_id,
        number: planned_number,
        planned_number,
        name,
        state: "ended" as const,
        target_kind: null,
        takes: [],
        participants,
        landed: true,
        ended_at: null,
      });

      beforeEach(() => {
        vi.mocked(loadHostRecordSessions).mockResolvedValue([
          session("rec-1", 1, [
            person("p_ava", "Ava", { state: "saved", track_id: "other" }),
            person("p_bo", "Bo", null),
          ]),
          session(
            "rec-2",
            2,
            [person("p_host", "Host", { state: "saved", track_id: "host" })],
            "Cold open",
          ),
        ] as never);
      });

      it("lists the beds the sessions kept, this track's first, and replaces only on the button", async () => {
        const user = userEvent.setup();
        open({ ...withAudio, room_tone_kind: "recorded" });
        const picker = await screen.findByRole("combobox", {
          name: "Use room tone from…",
        });
        expect(
          within(picker)
            .getAllByRole("option")
            .map((o) => o.textContent),
        ).toEqual([
          "Choose a session",
          "Cold open: Host (current)",
          "Session 1: Ava (current)",
        ]);
        const use = screen.getByRole("button", { name: "Use this room tone" });
        expect(use).toBeGated();
        expectTip(use, "Choose a session first");

        await user.selectOptions(picker, "Session 1: Ava (current)");
        expect(replaceRoomToneBedCommand).not.toHaveBeenCalled();
        await user.click(use);

        expect(replaceRoomToneBedCommand).toHaveBeenCalledWith("/tmp/ep.json", {
          sessionId: "rec-1",
          participantId: "p_ava",
          trackId: "host",
        });
      });

      it("is offered on a track with no audio, since a bed needs none", async () => {
        open(hostTrack);
        expect(
          await screen.findByRole("combobox", { name: "Use room tone from…" }),
        ).toBeVisible();
      });

      it("sizes the session picker like the other track sheet controls", async () => {
        open(hostTrack);
        expect(
          await screen.findByRole("combobox", { name: "Use room tone from…" }),
        ).toHaveClass("track-sheet-select");
      });

      it("is not offered when no session kept a bed", async () => {
        vi.mocked(loadHostRecordSessions).mockResolvedValue([
          session("rec-1", 1, [person("p_bo", "Bo", null)]),
        ] as never);
        open(withAudio);
        await waitFor(() => expect(loadHostRecordSessions).toHaveBeenCalled());
        expect(
          screen.queryByRole("combobox", { name: /room tone/i }),
        ).toBeNull();
      });

      it("is not offered on a review link", () => {
        open(withAudio, [], "edit");
        expect(
          screen.queryByRole("combobox", { name: /room tone/i }),
        ).toBeNull();
        expect(loadHostRecordSessions).not.toHaveBeenCalled();
      });
    });
  });

  describe("Duck music under speech", () => {
    const music: TrackView = { ...hostTrack, role: "music", id: "bed" };
    const plan = (changed: boolean, replacedEarlierDips = 0): DuckingPlan => ({
      planToken: "plan-1",
      depthDb: -18,
      tracks: [
        { trackId: "bed", changed, replacedEarlierDips, simplified: false },
      ],
    });
    const wait = { timeout: 3000 };

    it("checks without role=status, then offers to lower the music with role=status", async () => {
      vi.mocked(previewDucking).mockResolvedValue(plan(true));
      open(music);
      const checking = screen.getByText("Checking your music tracks...");
      expect(checking).toBeVisible();
      expect(checking).not.toHaveAttribute("role");
      expect(
        screen.getByRole("button", { name: "Duck music under speech" }),
      ).toBeGated();
      const ready = await screen.findByText(
        "Lowers 1 music track by 18 dB while people speak. Your own volume points above the dip are lowered during speech, never raised, and restored when you duck again.",
        {},
        wait,
      );
      expect(ready).toBeVisible();
      expect(ready).toHaveAttribute("role", "status");
      expect(previewDucking).toHaveBeenCalledExactlyOnceWith(
        "/tmp/ep.json",
        expect.any(AbortSignal),
      );
      expect(
        screen.getByRole("button", { name: "Duck music under speech" }),
      ).toBeEnabled();
    });

    it("applies the plan it showed, by its token", async () => {
      const user = userEvent.setup();
      vi.mocked(previewDucking).mockResolvedValue(plan(true));
      vi.mocked(applyDuckingCommand).mockResolvedValue({
        ...plan(true),
        applied: true,
        historyHead: null,
        queued: false,
      });
      open(music);
      const button = await screen.findByRole(
        "button",
        { name: "Duck music under speech" },
        wait,
      );
      await waitFor(() => expect(button).toBeEnabled(), wait);
      await user.click(button);
      expect(applyDuckingCommand).toHaveBeenCalledExactlyOnceWith(
        "/tmp/ep.json",
        "plan-1",
      );
    });

    it("says ducking may be out of date when earlier dips would be replaced, and offers Duck again", async () => {
      vi.mocked(previewDucking).mockResolvedValue(plan(true, 4));
      open(music);
      expect(
        await screen.findByText(
          "Ducking may be out of date. Duck again.",
          { selector: "p" },
          wait,
        ),
      ).toBeVisible();
      expect(screen.getByRole("button", { name: "Duck again" })).toBeEnabled();
    });

    it("says the music already follows the speech, with the action held back", async () => {
      vi.mocked(previewDucking).mockResolvedValue(plan(false, 4));
      open(music);
      expect(
        await screen.findByText(
          "Music already follows the speech.",
          { selector: "p" },
          wait,
        ),
      ).toBeVisible();
      expect(
        screen.getByRole("button", { name: "Duck music under speech" }),
      ).toBeGated();
    });

    it("says why there is nothing to duck, without calling it an error", async () => {
      vi.mocked(previewDucking).mockRejectedValue(
        new ApiError("x", "ducking_no_targets", 400),
      );
      open(music);
      expect(
        await screen.findByText(
          "There is no music to lower: none is added, or every music track is muted or silent. Add or unmute one.",
          {},
          wait,
        ),
      ).toBeVisible();
      expect(screen.queryByRole("alert")).toBeNull();
    });

    it("still lets the host duck when the check could not reach Studio", async () => {
      vi.mocked(previewDucking).mockRejectedValue(new Error("offline"));
      open(music);
      expect(
        await screen.findByText(
          "Could not check the music tracks. You can still duck.",
          {},
          wait,
        ),
      ).toBeVisible();
      expect(
        screen.getByRole("button", { name: "Duck music under speech" }),
      ).toBeEnabled();
    });

    it("shows a host refusal in its own words and disables Duck, not 'you can still duck'", async () => {
      vi.mocked(previewDucking).mockRejectedValue(
        new ApiError("Too many dips to save.", "ducking_too_many_points", 400),
      );
      open(music);
      const note = await screen.findByText("Too many dips to save.", {}, wait);
      expect(note).toBeVisible();
      expect(note).toHaveAttribute("role", "status");
      expect(screen.queryByText(/You can still duck/)).toBeNull();
      expect(
        screen.getByRole("button", { name: "Duck music under speech" }),
      ).toBeGated();
    });

    it("keeps Duck enabled to retry with empty args when dry-run returns 409 (changed)", async () => {
      const user = userEvent.setup();
      vi.mocked(previewDucking)
        .mockRejectedValueOnce(
          new ApiError("The project changed", "document_conflict", 409),
        )
        .mockResolvedValueOnce(plan(true));
      vi.mocked(applyDuckingCommand).mockResolvedValue({
        ...plan(true),
        applied: true,
        historyHead: null,
        queued: false,
      });
      open(music);
      const note = await screen.findByText(
        "The episode changed. Check again.",
        {},
        wait,
      );
      expect(note).toBeVisible();
      expect(note).toHaveAttribute("role", "status");
      const button = screen.getByRole("button", {
        name: "Duck music under speech",
      });
      expect(button).toBeEnabled();

      await user.click(button);
      expect(previewDucking).toHaveBeenCalledTimes(2);
      expect(applyDuckingCommand).toHaveBeenCalledExactlyOnceWith(
        "/tmp/ep.json",
        "plan-1",
      );
    });

    it.each([
      ["a voice track", withAudio, undefined],
      ["an editor link", music, "edit"],
      ["a viewer", music, "view"],
    ] as const)(
      "is not offered on %s, and sends no check",
      async (_name, track, access) => {
        open(track, [], access);
        await new Promise((resolve) => setTimeout(resolve, 700));
        expect(screen.queryByRole("button", { name: /Duck music/ })).toBeNull();
        expect(previewDucking).not.toHaveBeenCalled();
      },
    );
  });

  it("shows the kind as plain text and hides the kind group, name, speaker, import, split and remove controls for a viewer", () => {
    open({ ...withAudio, speaker: "Mira" }, [], "view");
    expect(screen.getByText("Kind")).toBeVisible();
    expect(screen.getByText("Voice")).toBeVisible();
    expect(screen.getByText("Mira")).toBeVisible();
    expect(screen.queryByRole("radiogroup")).toBeNull();
    expect(screen.queryByRole("button", { name: "Add person" })).toBeNull();
    expect(screen.queryByRole("group", { name: "Kind" })).toBeNull();
    expect(screen.queryByRole("combobox", { name: "Role" })).toBeNull();
    expect(screen.queryByRole("textbox", { name: "Name" })).toBeNull();
    expect(screen.queryByRole("textbox", { name: "Speaker" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Go to start" })).toBeNull();
    expect(screen.queryByText("Stem")).toBeNull();
    expect(screen.queryByText("Media")).toBeNull();
    expect(screen.queryByRole("button", { name: "Replace audio…" })).toBeNull();
    expect(screen.queryByRole("button", { name: "Remove track" })).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Smooth all joins" }),
    ).toBeNull();
    expect(screen.getByRole("spinbutton", { name: "Level" })).toHaveAttribute(
      "aria-readonly",
      "true",
    );
  });
});
