import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import {
  afterEach,
  beforeEach,
  describe,
  expect,
  it,
  onTestFinished,
  vi,
} from "vitest";
import { moveSpeakerLaneSpan } from "../../api/speakerMoveLaneSpan";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import * as reveal from "../../commands/timelineReveal";
import { clearClipboard } from "../../edit/clipboard";
import { makeRangeTarget } from "../../edit/rangeSelection";
import { useDawStore } from "../../state/dawStore";
import { emptyProgramSession } from "../../state/programSessionSlice";
import { expectNoA11yViolations } from "../../test/a11y";
import {
  EDIT_SELECTIONS,
  editFixtureProject,
  JONAS,
  MIRA,
} from "../../test/actionBarFixtures";
import { expectTip } from "../../test/expectTip";
import { EXPORT_PRESETS } from "../../test/exportPresets";
import {
  COMMENTER_CAPABILITIES,
  clipRow,
  minimalProject,
  sampleTrack,
} from "../../test/fixtures";
import {
  programCamera,
  programOverlay,
  programShot,
  programView,
} from "../../test/programFixtures";
import {
  FakeResizeObserver,
  stubResizeObserver,
} from "../../test/resizeObserver";
import { getByTip } from "../../test/tipQueries";
import { BounceRunContext } from "../hosts/bounceRunnerContext";
import { ExportPresetContext } from "../hosts/exportFlowContext";
import { EditActionBar } from "./EditActionBar";

vi.mock("../../api/speakerMoveLaneSpan", () => ({
  moveSpeakerLaneSpan: vi.fn(),
}));
vi.mock("../../document/applyDocumentUpdate", () => ({
  refreshDocumentProject: vi.fn(async () => minimalProject()),
}));

function host(selection: unknown, extra: Record<string, unknown> = {}) {
  useDawStore.setState({
    project: editFixtureProject(),
    projectPath: "/tmp/episode",
    guestMode: null,
    shareCapabilities: null,
    selection: selection as never,
    rangeArmed: false,
    rangeBusy: false,
    joinMutationInFlight: false,
    sessionRegion: null,
    inspectorKey: null,
    playheadSec: 8,
    statusAnnouncement: "",
    ...extra,
  });
}

const names = () => screen.getAllByRole("button").map((b) => b.textContent);

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  clearClipboard();
});
afterEach(() => vi.restoreAllMocks());

describe("EditActionBar on the phone dock", () => {
  it("shows the playhead verbs when nothing is selected", async () => {
    host(EDIT_SELECTIONS.playhead);
    const { container } = render(<EditActionBar form="dock" root={null} />);
    expect(names()).toEqual([
      "Split",
      "Add chapter",
      "Record here",
      "Export",
      "Insert segment",
      "More",
    ]);
    await expectNoA11yViolations(container);
  });

  it("offers Insert segment at the playhead and opens the card", async () => {
    host(EDIT_SELECTIONS.playhead);
    render(<EditActionBar form="dock" root={null} />);
    await userEvent.click(
      screen.getByRole("button", { name: "Insert segment" }),
    );
    await waitFor(() =>
      expect(useDawStore.getState().chrome.insertSegmentOpen).toBe(true),
    );
    useDawStore.getState().setInsertSegmentOpen(false);
  });

  it("opens the Export options from More with the saved source and MP3", async () => {
    host(EDIT_SELECTIONS.playhead);
    const onRan = vi.fn();
    render(
      <ExportPresetContext.Provider
        value={{
          catalogue: EXPORT_PRESETS,
          projectPath: "/tmp/episode.sharecut",
          projectEpoch: 0,
        }}
      >
        <EditActionBar form="dock" root={null} onRan={onRan} />
      </ExportPresetContext.Provider>,
    );
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    await userEvent.click(
      await screen.findByRole("menuitem", { name: "Export options" }),
    );
    const sheet = await screen.findByRole("dialog", { name: "Export options" });
    expect(onRan).not.toHaveBeenCalled();
    expect(
      within(sheet).getByRole("button", { name: "Full mix" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      within(sheet).getByRole("button", { name: "MP3 · 192 kbps" }),
    ).toHaveAttribute("aria-pressed", "false");
  });

  it("reads Cancel export, pressed, while a bounce runs", () => {
    host(EDIT_SELECTIONS.playhead);
    render(
      <BounceRunContext.Provider
        value={{ kind: "running", jobId: "b1", cancelling: false }}
      >
        <EditActionBar form="dock" root={null} />
      </BounceRunContext.Provider>,
    );
    const cancel = screen.getByRole("button", { name: "Cancel export" });
    expect(cancel).toHaveAttribute("aria-pressed", "true");
    expect(cancel.querySelector("svg.lucide-square")).not.toBeNull();
  });

  it("disables Cancel export until the job has an id and once cancelling", () => {
    host(EDIT_SELECTIONS.playhead);
    const view = (run: { jobId: string | null; cancelling: boolean }) => (
      <BounceRunContext.Provider value={{ kind: "running", ...run }}>
        <EditActionBar form="dock" root={null} />
      </BounceRunContext.Provider>
    );
    const cancel = () => screen.getByRole("button", { name: "Cancel export" });
    const { rerender } = render(view({ jobId: null, cancelling: false }));
    expect(cancel()).toBeGated();
    rerender(view({ jobId: "b1", cancelling: false }));
    expect(cancel()).toBeEnabled();
    rerender(view({ jobId: "b1", cancelling: true }));
    expect(cancel()).toBeGated();
  });

  it("disables Export when another export starts and enables it when that ends", () => {
    host(EDIT_SELECTIONS.playhead, { activityJob: null });
    render(<EditActionBar form="dock" root={null} />);
    const exportButton = () => screen.getByRole("button", { name: "Export" });
    expect(exportButton()).toBeEnabled();

    act(() =>
      useDawStore.setState({
        activityJob: { id: "p1", kind: "pipeline", status: "running" } as never,
      }),
    );
    expect(exportButton()).toBeGated();

    act(() => useDawStore.setState({ activityJob: null }));
    expect(exportButton()).toBeEnabled();
  });

  it("offers Paste at the playhead only when the clipboard holds audio", async () => {
    const { setClipboard } = await import("../../edit/clipboard");
    setClipboard({
      timelineStart: 0,
      timelineEnd: 1,
      mode: "copy",
      extracts: [],
    });
    host(EDIT_SELECTIONS.playhead);
    render(<EditActionBar form="dock" root={null} />);
    expect(names()).toContain("Paste");
  });

  it("a range leads with its scope, ends with Cut and passes axe", async () => {
    host(EDIT_SELECTIONS.rangeOnAllTracks);
    const { container } = render(<EditActionBar form="dock" root={null} />);
    const bar = screen.getByRole("toolbar", { name: "Edit actions" });
    expect(getByTip(bar, "Change the tracks")).toBeTruthy();
    expect(names().at(-1)).toBe("Cut");
    for (const verb of ["Hear", "Split", "More"]) {
      expect(
        within(bar).getByRole("button", { name: new RegExp(`^${verb}`) }),
      ).toBeTruthy();
    }
    await expectNoA11yViolations(container);
  });

  it("labels Record exactly Record over on a replaceable range, titled with what it does", async () => {
    host(EDIT_SELECTIONS.rangeOnAllTracks);
    render(<EditActionBar form="dock" root={null} />);
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    const over = screen.getAllByRole("menuitem", { name: "Record over" });
    expect(over).toHaveLength(1);
    expectTip(over[0], "Opens Record to replace this part (R)");
    expect(screen.queryByRole("menuitem", { name: "Record here" })).toBeNull();
    expect(screen.queryByRole("menuitem", { name: /Re-record/ })).toBeNull();
  });

  it("offers Keep across a join that holds cut words and not on live or muted words", () => {
    host(EDIT_SELECTIONS.cutWords);
    const { unmount } = render(<EditActionBar form="dock" root={null} />);
    expect(names()).toContain("Keep");
    unmount();
    host(EDIT_SELECTIONS.liveWords);
    const second = render(<EditActionBar form="dock" root={null} />);
    expect(names()).not.toContain("Keep");
    second.unmount();
    host(EDIT_SELECTIONS.mutedWords);
    render(<EditActionBar form="dock" root={null} />);
    expect(names()).not.toContain("Keep");
  });

  it("shows Keep disabled, with the History reason, over words a bar Cut struck", () => {
    const project = editFixtureProject();
    host(EDIT_SELECTIONS.cutWords, {
      project: {
        ...project,
        applied_edits: {
          ...project.applied_edits,
          records: project.applied_edits.records.map((record) => ({
            ...record,
            restore: { state: "history_only" as const },
          })),
        },
      },
    });
    render(<EditActionBar form="dock" root={null} />);
    const keep = screen.getByRole("button", { name: "Keep" });
    expect(keep).toBeGated();
    expect(keep).toHaveAccessibleDescription("Undo this in History");
  });

  it("has no Record button on a range that ends past the timeline", () => {
    const project = editFixtureProject();
    host(EDIT_SELECTIONS.rangeOnAllTracks, {
      project: {
        ...project,
        timeline_duration_sec: 1.5,
      },
    });
    render(<EditActionBar form="dock" root={null} />);
    expect(names().filter((n) => /record/i.test(n ?? ""))).toEqual([]);
  });

  it("names several selected clips in the leading slot", () => {
    host(EDIT_SELECTIONS.clips);
    render(<EditActionBar form="dock" root={null} />);
    expect(screen.getByText("3 clips")).toBeInTheDocument();
  });

  it("gives a read-only share Hear (the full mix) and Comment only", () => {
    host(EDIT_SELECTIONS.rangeOnAllTracks, {
      projectPath: "share:token",
      guestMode: "view",
      shareCapabilities: ["view", "play"],
    });
    render(<EditActionBar form="dock" root={null} />);
    expect(names()).toEqual(["Play full mix", "Comment"]);
  });

  it("words the suggest guest's Cut and Mute as suggestions", async () => {
    host(EDIT_SELECTIONS.rangeOnAllTracks, {
      projectPath: "share:token",
      guestMode: "comment",
      shareCapabilities: ["view", "play", "comment", "suggest"],
    });
    render(<EditActionBar form="dock" root={null} />);
    expect(names().at(-1)).toBe("Suggest cut");
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    expect(
      screen.getByRole("menuitem", { name: "Suggest mute" }),
    ).toBeInTheDocument();
  });

  it("disables Cut with the busy reason while a range action runs", () => {
    host(EDIT_SELECTIONS.rangeOnAllTracks, { rangeBusy: true });
    render(<EditActionBar form="dock" root={null} />);
    const cut = screen.getByRole("button", { name: "Cut" });
    expect(cut).toBeGated();
    expectTip(cut, "Range action in progress");
  });

  it.each([
    ["a decision", { pendingDecisionInFlight: "pending-cut" }],
    [
      "an edge retime of that suggestion",
      { pendingRetimeInFlight: "pending-cut" },
    ],
  ])(
    "disables a suggestion's Cut and Keep as %s starts and lifts them as it ends",
    (_name, busy) => {
      host(EDIT_SELECTIONS.suggestion, {
        pendingDecisionInFlight: null,
        pendingRetimeInFlight: null,
      });
      render(<EditActionBar form="dock" root={null} />);
      const cut = () => screen.getByRole("button", { name: "Cut" });
      const keep = () => screen.getByRole("button", { name: "Keep" });
      expect(cut()).toBeEnabled();
      expect(keep()).toBeEnabled();
      act(() => useDawStore.setState(busy));
      expect(cut()).toBeGated();
      expect(keep()).toBeGated();
      act(() =>
        useDawStore.setState({
          pendingDecisionInFlight: null,
          pendingRetimeInFlight: null,
        }),
      );
      expect(cut()).toBeEnabled();
      expect(keep()).toBeEnabled();
    },
  );

  it("leaves Cut and Keep alone while another suggestion retimes", () => {
    host(EDIT_SELECTIONS.suggestion, { pendingRetimeInFlight: "other" });
    render(<EditActionBar form="dock" root={null} />);
    expect(screen.getByRole("button", { name: "Cut" })).toBeEnabled();
  });

  it("says why Split did nothing when the playhead is off the clip", async () => {
    host(EDIT_SELECTIONS.clip, { playheadSec: 9 });
    render(<EditActionBar form="dock" root={null} />);
    await userEvent.click(screen.getByRole("button", { name: "Split" }));
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Move the playhead onto the clip to split it",
    );
  });

  it("makes Inspect the dock's grip, and it opens the Inspector for the selection", async () => {
    host(EDIT_SELECTIONS.clip);
    render(<EditActionBar form="dock" root={null} />);
    await userEvent.click(screen.getByRole("button", { name: "Inspect" }));
    expect(useDawStore.getState().inspectorKey).toBe(`clip:${"a"}`);
  });

  it("gives every verb button its key for assistive tech", () => {
    host(EDIT_SELECTIONS.rangeOnAllTracks);
    render(<EditActionBar form="dock" root={null} />);
    expect(screen.getByRole("button", { name: "Hear" })).toHaveAttribute(
      "aria-keyshortcuts",
      "Shift+Space",
    );
    expect(screen.getByRole("button", { name: "Split" })).toHaveAttribute(
      "aria-keyshortcuts",
      "S",
    );
  });

  it("toggles a range between every dialogue track and the one it began on", async () => {
    host(EDIT_SELECTIONS.rangeOnAllTracks);
    render(<EditActionBar form="dock" root={null} />);
    await userEvent.click(getByTip(document.body, "Change the tracks"));
    const narrowed = useDawStore.getState().selection;
    expect(narrowed).toMatchObject({ kind: "range" });
    expect(
      narrowed?.kind === "range" ? narrowed.target.track_ids : [],
    ).toHaveLength(1);
    await userEvent.click(getByTip(document.body, "Change the tracks"));
    const widened = useDawStore.getState().selection;
    expect(widened?.kind === "range" ? widened.target.track_ids : []).toEqual([
      MIRA,
      JONAS,
    ]);
  });
});

const splitLanes = () => {
  const ana = sampleTrack({
    id: "room",
    label: "Ana",
    speaker_split_id: "split_1",
    range_media_seal: "room",
  });
  const ben = sampleTrack({
    id: "room_ben",
    label: "Ben",
    speaker_split_id: "split_1",
    range_media_seal: "room_ben",
  });
  const project = minimalProject({
    tracks: [ana, ben],
    clips: {
      tracks: {
        room: [
          clipRow({
            id: "c1",
            track_id: "room",
            timeline_start: 0,
            timeline_end: 10,
            source_start: 0,
            source_end: 10,
          }),
        ],
        room_ben: [
          clipRow({
            id: "c2",
            track_id: "room_ben",
            timeline_start: 0,
            timeline_end: 10,
            source_start: 0,
            source_end: 10,
          }),
        ],
      },
      clip_count: 2,
    },
  });
  return {
    project,
    target: makeRangeTarget(project, [{ start: 1, end: 1.4 }], ["room"])!,
  };
};

describe("EditActionBar on an exact range proposal", () => {
  const HINT = "Only the host or an Editor can review exact range proposals.";
  const exactProject = () => {
    const project = editFixtureProject();
    project.pending_edits[0] = {
      ...project.pending_edits[0]!,
      exact_range: { kind: "exact_range", clips: [] } as never,
    };
    return project;
  };
  const commenter = {
    projectPath: "share:tok",
    guestMode: "comment",
    shareCapabilities: [...COMMENTER_CAPABILITIES],
  };

  it("says in visible text why Cut and Keep are off for a viewer who cannot review it", () => {
    host(EDIT_SELECTIONS.suggestion, { project: exactProject(), ...commenter });
    const { container } = render(<EditActionBar form="dock" root={null} />);
    expect(screen.getByRole("button", { name: "Cut" })).toBeGated();
    expect(screen.getByRole("button", { name: "Keep" })).toBeGated();
    expect(container.querySelector(".sys-actions-reason")).toHaveTextContent(
      HINT,
    );
  });

  it("shows the host Cut and Keep with no hint", () => {
    host(EDIT_SELECTIONS.suggestion, { project: exactProject() });
    const { container } = render(<EditActionBar form="dock" root={null} />);
    expect(screen.getByRole("button", { name: "Cut" })).toBeEnabled();
    expect(screen.getByRole("button", { name: "Keep" })).toBeEnabled();
    expect(container.querySelector(".sys-actions-reason")).toBeNull();
    expect(screen.queryByText(HINT)).toBeNull();
  });

  it("carries the hint on the floating bar too", () => {
    host(EDIT_SELECTIONS.suggestion, { project: exactProject(), ...commenter });
    render(<Floating />);
    expect(
      within(
        screen.getByRole("toolbar", { name: "Selection actions" }),
      ).getByText(HINT),
    ).toBeVisible();
  });

  it("gives an ordinary suggestion no hint for the same viewer", () => {
    host(EDIT_SELECTIONS.suggestion, commenter);
    render(<EditActionBar form="dock" root={null} />);
    expect(screen.queryByText(HINT)).toBeNull();
  });
});

describe("EditActionBar More rows", () => {
  it("moves the selected range through the host API", async () => {
    const { project, target } = splitLanes();
    host({ kind: "range", target }, { project });
    vi.mocked(moveSpeakerLaneSpan).mockResolvedValue({
      from_lane: "room",
      to_lane: "room_ben",
      source_start: 1,
      source_end: 1.4,
      words_moved: 1,
      history_head_id: "head_move",
    });
    render(<EditActionBar form="dock" root={null} />);
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    await userEvent.click(
      screen.getByRole("menuitem", { name: "Move to Ben" }),
    );
    expect(moveSpeakerLaneSpan).toHaveBeenCalledWith("/tmp/episode", {
      fromLane: "room",
      toLane: "room_ben",
      timelineStart: 1,
      timelineEnd: 1.4,
    });
    expect(useDawStore.getState().feedbackToast).toMatchObject({
      undo: "head_move",
    });
  });

  it("disables the speaker move for a guest, with the reason", async () => {
    const { project, target } = splitLanes();
    host(
      { kind: "range", target },
      {
        project,
        projectPath: "share:token",
        guestMode: "edit",
        shareCapabilities: ["view", "play", "comment", "suggest", "edit"],
      },
    );
    render(<EditActionBar form="dock" root={null} />);
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    expect(
      screen.getByRole("menuitem", { name: "Move to Ben" }),
    ).toHaveAttribute("aria-disabled", "true");
  });

  it("opens More when the . key asks for it", () => {
    host(EDIT_SELECTIONS.rangeOnAllTracks);
    render(<EditActionBar form="dock" root={null} />);
    expect(screen.queryByRole("menu")).toBeNull();
    act(() => useDawStore.getState().requestMore());
    expect(screen.getByRole("menu")).toBeInTheDocument();
  });
});

function Floating() {
  const [root, setRoot] = useState<HTMLElement | null>(null);
  return (
    <div ref={setRoot}>
      <div className="lane-row" data-track-id={MIRA}>
        <div className="lane-inner">
          <div className="range-overlay" />
        </div>
      </div>
      <EditActionBar form="floating" root={root} />
    </div>
  );
}

describe("EditActionBar floating", () => {
  it("floats beside the selection and not at all with nothing selected", () => {
    host(EDIT_SELECTIONS.rangeOnAllTracks);
    const { unmount } = render(<Floating />);
    expect(
      screen.getByRole("toolbar", { name: "Selection actions" }),
    ).toBeInTheDocument();
    unmount();
    host(EDIT_SELECTIONS.playhead);
    render(<Floating />);
    expect(
      screen.queryByRole("toolbar", { name: "Selection actions" }),
    ).toBeNull();
  });

  it("runs a verb on click through the command bus", async () => {
    host(EDIT_SELECTIONS.clip, { playheadSec: 9 });
    const { container } = render(<Floating />);
    fireEvent.click(within(container).getByRole("button", { name: "Split" }));
    await waitFor(() =>
      expect(useDawStore.getState().statusAnnouncement).toContain("playhead"),
    );
  });
});

describe("EditActionBar against the timeline ruler", () => {
  const RULER_BOTTOM = 100;

  function rect(top: number, bottom: number) {
    return () =>
      ({
        left: 100,
        right: 400,
        top,
        bottom,
        width: 300,
        height: bottom - top,
      }) as DOMRect;
  }

  function Timeline({ selectionTop }: { selectionTop: number }) {
    const [root, setRoot] = useState<HTMLElement | null>(null);
    return (
      <div ref={setRoot}>
        <div
          className="timeline-scroll"
          ref={(el) => {
            if (el)
              el.getBoundingClientRect = () =>
                ({
                  left: 0,
                  right: 800,
                  top: 60,
                  bottom: 600,
                  width: 800,
                  height: 540,
                }) as DOMRect;
          }}
        >
          <div
            className="timeline-ruler"
            ref={(el) => {
              if (el) el.getBoundingClientRect = rect(60, RULER_BOTTOM);
            }}
          />
          <div className="lane-row" data-track-id={MIRA}>
            <div className="lane-inner">
              <div
                className="range-overlay"
                ref={(el) => {
                  if (el)
                    el.getBoundingClientRect = rect(
                      selectionTop,
                      selectionTop + 40,
                    );
                }}
              />
            </div>
          </div>
        </div>
        <EditActionBar form="floating" root={root} />
      </div>
    );
  }

  beforeEach(() => {
    vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(40);
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(200);
  });

  const BAR = 40;
  const GAP = 8;

  function barAt(selectionTop: number) {
    host(EDIT_SELECTIONS.rangeOnAllTracks);
    render(<Timeline selectionTop={selectionTop} />);
    const bar = screen.getByLabelText("Selection actions");
    return { bar, top: Number.parseFloat(bar.style.top) };
  }

  it("hangs above a selection at the threshold barHeight + gap + margin (56 px for a 40 px bar)", () => {
    const selectionTop = RULER_BOTTOM + BAR + GAP + GAP;
    const { bar, top } = barAt(selectionTop);
    expect(top).toBe(selectionTop - GAP - BAR);
    expect(top).toBeGreaterThanOrEqual(RULER_BOTTOM);
    expect(top + BAR).toBeLessThanOrEqual(selectionTop - GAP);
    expect(bar).toBeVisible();
  });

  it("drops below a selection 1 px inside the threshold so the bar never covers the ruler", () => {
    const selectionTop = RULER_BOTTOM + BAR + GAP + GAP - 1;
    const { bar, top } = barAt(selectionTop);
    expect(top).toBe(selectionTop + BAR + GAP);
    expect(top).toBeGreaterThanOrEqual(RULER_BOTTOM);
    expect(bar).toBeVisible();
  });

  it("pins the bar below the ruler when the selection is scrolled under it", () => {
    const { bar, top } = barAt(40);
    expect(bar).toBeVisible();
    expect(top).toBeGreaterThanOrEqual(RULER_BOTTOM);
    expect(
      screen.getByRole("button", { name: "Show selection" }),
    ).toBeVisible();
  });
});

function Clearable({
  form,
  clear = true,
}: {
  form: "floating" | "dock";
  clear?: boolean;
}) {
  const [root, setRoot] = useState<HTMLElement | null>(null);
  return (
    <div ref={setRoot} data-testid="stage-root">
      <div className="lane-row" data-track-id={MIRA}>
        <div className="lane-inner">
          <div className="range-overlay" />
        </div>
      </div>
      <div data-clip-id="a">
        <button type="button" className="clip-hit">
          Clip hit
        </button>
      </div>
      <EditActionBar form={form} root={root} clear={clear} />
    </div>
  );
}

const CLEARABLE: [string, unknown][] = [
  ["a clip", EDIT_SELECTIONS.clip],
  ["a seam", EDIT_SELECTIONS.seam],
  ["a track", { kind: "track", trackId: MIRA }],
  ["a range", EDIT_SELECTIONS.rangeOnAllTracks],
];

describe("EditActionBar Clear selection", () => {
  it.each(CLEARABLE)(
    "shows one Clear after the verbs for %s on the floating bar",
    (_name, selection) => {
      host(selection);
      render(<Clearable form="floating" />);
      const bar = screen.getByRole("toolbar", { name: "Selection actions" });
      const buttons = within(bar).getAllByRole("button");
      expect(
        within(bar).getAllByRole("button", { name: "Clear selection" }),
      ).toHaveLength(1);
      expect(buttons.at(-1)).toHaveAccessibleName("Clear selection");
    },
  );

  it.each(CLEARABLE)(
    "shows one Clear after the verbs for %s on the dock",
    (_name, selection) => {
      host(selection);
      render(<Clearable form="dock" />);
      const bar = screen.getByRole("toolbar", { name: "Edit actions" });
      const clear = within(bar).getAllByRole("button", {
        name: "Clear selection",
      });
      expect(clear).toHaveLength(1);
      expect(within(bar).getAllByRole("button").at(-1)).toBe(clear[0]);
      expect(clear[0]).toHaveTextContent("Clear");
    },
  );

  it("shows none unless the host asks for it", () => {
    host(EDIT_SELECTIONS.clip);
    render(<Clearable form="floating" clear={false} />);
    expect(
      screen.queryByRole("button", { name: "Clear selection" }),
    ).toBeNull();
  });

  it("clears the selection, the armed range and the cut hint with no document command and focuses the clip hit", async () => {
    const send = vi.fn();
    vi.stubGlobal("fetch", send);
    host(EDIT_SELECTIONS.clip, {
      rangeArmed: true,
      afterCut: { words: "gone" } as never,
    });
    render(<Clearable form="floating" />);
    await userEvent.click(
      screen.getByRole("button", { name: "Clear selection" }),
    );
    await act(async () => {});
    const s = useDawStore.getState();
    expect(s.selection).toBeNull();
    expect(s.afterCut).toBeNull();
    expect(s.rangeArmed).toBe(false);
    expect(send).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Clip hit" })).toHaveFocus();
    vi.unstubAllGlobals();
  });

  it("closes the Inspector with the selection in one press", async () => {
    host(EDIT_SELECTIONS.clip, { inspectorKey: "clip:a" });
    useDawStore.getState().setInspectorOpen(true);
    render(<Clearable form="floating" />);
    await userEvent.click(
      screen.getByRole("button", { name: "Clear selection" }),
    );
    await act(async () => {});
    expect(useDawStore.getState().selection).toBeNull();
    expect(useDawStore.getState().inspectorKey).toBeNull();
  });

  it("puts focus on the bar's root for a range", async () => {
    host(EDIT_SELECTIONS.rangeOnAllTracks, { rangeArmed: true });
    render(<Clearable form="floating" />);
    await userEvent.click(
      screen.getByRole("button", { name: "Clear selection" }),
    );
    await act(async () => {});
    expect(useDawStore.getState().selection).toBeNull();
    expect(useDawStore.getState().rangeArmed).toBe(false);
    expect(screen.getByTestId("stage-root")).toHaveFocus();
  });
});

describe("EditActionBar in the Inspector dock", () => {
  it("shows Close and no Clear when the host wires onClose", async () => {
    host(EDIT_SELECTIONS.clip);
    const onClose = vi.fn();
    render(
      <EditActionBar
        form="dock"
        root={null}
        inInspector
        clear
        onClose={onClose}
      />,
    );
    const bar = screen.getByRole("toolbar", { name: "Edit actions" });
    expect(
      within(bar).queryByRole("button", { name: "Clear selection" }),
    ).toBeNull();
    await userEvent.click(within(bar).getByRole("button", { name: "Close" }));
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["a clip", EDIT_SELECTIONS.clip],
    ["a range", EDIT_SELECTIONS.rangeOnAllTracks],
  ])(
    "keeps the same verbs for %s whether or not Close is up",
    (_name, selection) => {
      host(selection);
      const verbs = (withClose: boolean) => {
        const { unmount } = render(
          <EditActionBar
            form="dock"
            root={null}
            inInspector
            onClose={withClose ? () => undefined : undefined}
          />,
        );
        const labels = screen
          .getAllByRole("button")
          .filter((button) => button.getAttribute("aria-label") !== "Close")
          .map((button) => button.textContent);
        unmount();
        return labels;
      };
      expect(verbs(false)).toEqual(verbs(true));
    },
  );

  it("shows Clear in the Close slot when the host asks and wires no onClose", () => {
    host(EDIT_SELECTIONS.clip);
    render(<EditActionBar form="dock" root={null} inInspector clear />);
    expect(
      screen.getByRole("button", { name: "Clear selection" }),
    ).toBeInTheDocument();
  });

  it("shows neither without onClose or clear", () => {
    host(EDIT_SELECTIONS.clip);
    render(<EditActionBar form="dock" root={null} inInspector />);
    expect(screen.queryByRole("button", { name: "Close" })).toBeNull();
    expect(
      screen.queryByRole("button", { name: "Clear selection" }),
    ).toBeNull();
  });
});

type R = { left: number; top: number; right: number; bottom: number };
const SCROLL: R = { left: 0, top: 0, right: 800, bottom: 600 };
const IN_VIEW: R = { left: 200, top: 200, right: 300, bottom: 240 };
const AWAY: R = { left: 1500, top: 200, right: 1600, bottom: 240 };

const domRect = (r: R) =>
  ({
    ...r,
    x: r.left,
    y: r.top,
    width: r.right - r.left,
    height: r.bottom - r.top,
  }) as DOMRect;

let anchorRect: R = IN_VIEW;

function Scrolled({
  form = "floating",
  clear = false,
  extraDock = false,
  header = 0,
}: {
  form?: "floating" | "dock";
  clear?: boolean;
  /** A second dock, as the Tools or Inspector sheet mounts beside the workspace's. */
  extraDock?: boolean;
  /** Width of the sticky track-header column. */
  header?: number;
}) {
  const [root, setRoot] = useState<HTMLElement | null>(null);
  const measured = (el: HTMLElement | null) => {
    if (el) el.getBoundingClientRect = () => domRect(anchorRect);
  };
  return (
    <div ref={setRoot}>
      <div
        className="timeline-scroll"
        ref={(el) => {
          if (el) el.getBoundingClientRect = () => domRect(SCROLL);
        }}
      >
        {header > 0 ? (
          <div
            className="track-headers"
            ref={(el) => {
              if (el)
                el.getBoundingClientRect = () =>
                  domRect({ left: 0, top: 0, right: header, bottom: 600 });
            }}
          />
        ) : null}
        <div className="lane-row" data-track-id={MIRA}>
          <div className="lane-inner">
            <div className="range-overlay" ref={measured} />
            <div data-pending-id="pending-cut" ref={measured} />
            <div data-clip-id="a" ref={measured} />
          </div>
        </div>
        <div data-shot-id="shot-1" ref={measured} />
      </div>
      <EditActionBar form={form} root={root} clear={clear} />
      {extraDock ? (
        <EditActionBar form="dock" root={root} inInspector onClose={() => {}} />
      ) : null}
    </div>
  );
}

function moveAnchor(next: R) {
  act(() => {
    anchorRect = next;
    window.dispatchEvent(new Event("scroll"));
  });
}

const floatingBar = () =>
  screen.queryByRole("toolbar", { name: "Selection actions" });

/** The whole timeline drawn on screen: sticky ruler and marker lane above the lanes. */
function OnScreenTimeline({ selection: _s }: { selection?: unknown }) {
  const [root, setRoot] = useState<HTMLElement | null>(null);
  const box = (r: R) => (el: HTMLElement | null) => {
    if (el) el.getBoundingClientRect = () => domRect(r);
  };
  return (
    <div ref={setRoot}>
      <div
        className="timeline-area"
        ref={box({ left: 0, top: 0, right: 800, bottom: 600 })}
      >
        <div className="timeline-scroll" ref={box(SCROLL)}>
          <div
            className="timeline-ruler"
            ref={box({ left: 0, top: 0, right: 800, bottom: 30 })}
          />
          <div className="shot-lane">
            <span
              data-shot-id="shot-1"
              ref={box({ left: 200, top: 30, right: 300, bottom: 40 })}
            />
          </div>
          <div className="overlay-lane">
            <span
              data-clip-id="ov-1"
              ref={box({ left: 200, top: 30, right: 300, bottom: 40 })}
            />
          </div>
          <div
            className="marker-lane"
            ref={box({ left: 0, top: 30, right: 800, bottom: 60 })}
          >
            <span
              data-hit-kind="comment"
              data-hit-id="open"
              ref={box({ left: 200, top: 35, right: 216, bottom: 55 })}
            />
          </div>
          <div
            className="lane-row"
            data-track-id={MIRA}
            ref={box({ left: 0, top: 100, right: 800, bottom: 220 })}
          >
            <div className="lane-inner">
              <div
                className="range-overlay"
                ref={box({ left: 200, top: 110, right: 300, bottom: 150 })}
              />
              <div
                data-pending-id="pending-cut"
                ref={box({ left: 200, top: 110, right: 300, bottom: 150 })}
              />
              <div
                data-clip-id="a"
                ref={box({ left: 200, top: 110, right: 300, bottom: 150 })}
              />
            </div>
          </div>
        </div>
      </div>
      <EditActionBar form="floating" root={root} />
    </div>
  );
}

describe("a selection that is on screen is never pinned", () => {
  beforeEach(() => {
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      cb(0);
      return 0;
    });
    vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(40);
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(200);
  });
  afterEach(() => vi.unstubAllGlobals());

  it.each([
    ["a comment pin in the sticky marker lane", EDIT_SELECTIONS.comment],
    ["a clip", EDIT_SELECTIONS.clip],
    ["a range", EDIT_SELECTIONS.rangeOnAllTracks],
    ["a pending edit", EDIT_SELECTIONS.suggestion],
    ["a seam", EDIT_SELECTIONS.seam],
    ["a track", { kind: "track", trackId: MIRA }],
    ["a chapter", { kind: "chapter", id: "c", time: 3 }],
    ["a social clip", { kind: "social", id: "s1" }],
    [
      "an envelope point",
      { kind: "envelopePoint", trackId: MIRA, pointId: "p1" },
    ],
  ])("%s", (_name, selection) => {
    host(selection);
    render(<OnScreenTimeline />);
    expect(screen.queryByRole("button", { name: /^Show / })).toBeNull();
    expect(document.querySelector(".sys-actions--pinned")).toBeNull();
  });

  it.each([
    ["a camera shot", { kind: "shot", id: "shot-1" }],
    ["an overlay", { kind: "overlay", id: "ov-1" }],
  ])("%s, in a row above the marker lane", (_name, selection) => {
    host(selection, {
      project: {
        ...editFixtureProject(),
        video: programView({
          cameras: [programCamera("cam-1")],
          shots: [programShot("shot-1", 0, 6, "cam-1")],
          overlays: [programOverlay("ov-1", 0, 6)],
        }),
      },
    });
    render(<OnScreenTimeline />);
    // Under the marker lane, which ends at 60.
    expect(floatingBar()).toHaveStyle({ top: "68px" });
    expect(screen.queryByRole("button", { name: /^Show / })).toBeNull();
  });

  it("still shows the comment's bar, beside its pin", () => {
    host(EDIT_SELECTIONS.comment);
    render(<OnScreenTimeline />);
    expect(floatingBar()).toBeInTheDocument();
  });
});

describe("EditActionBar pinned to the viewport", () => {
  beforeEach(() => {
    anchorRect = IN_VIEW;
    vi.stubGlobal("requestAnimationFrame", (cb: FrameRequestCallback) => {
      cb(0);
      return 0;
    });
    vi.spyOn(HTMLElement.prototype, "offsetHeight", "get").mockReturnValue(40);
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockReturnValue(200);
  });
  afterEach(() => vi.unstubAllGlobals());

  it("shows a shot's bar beside it, but not while its review row has the same buttons", () => {
    const programSession = emptyProgramSession("/tmp/episode");
    host(
      { kind: "shot", id: "shot-1" },
      {
        programSession,
        project: {
          ...editFixtureProject(),
          video: programView({
            cameras: [programCamera("cam-1")],
            shots: [programShot("shot-1", 0, 6, "cam-1")],
          }),
        },
      },
    );
    render(<Scrolled />);
    const bar = floatingBar()!;
    expect(within(bar).getByRole("button", { name: /^Angle/ })).toBeVisible();
    expect(
      within(bar).getByRole("button", { name: /^Mark reviewed/ }),
    ).toBeVisible();

    act(() =>
      useDawStore.setState({
        programSession: { ...programSession, reviewShotId: "shot-1" },
      }),
    );
    expect(floatingBar()).toBeNull();
    act(() => useDawStore.setState({ programSession: null }));
  });

  it("shows no Show control while the selection is in view", () => {
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled />);
    expect(floatingBar()).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /^Show / })).toBeNull();
  });

  it("keeps its verbs and adds Show edit once the pending edit scrolls away, and drops it on return", () => {
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled />);
    moveAnchor(AWAY);
    const bar = floatingBar();
    expect(bar).toBeInTheDocument();
    expect(
      within(bar as HTMLElement).getByRole("button", { name: "Cut" }),
    ).toBeEnabled();
    expect(
      within(bar as HTMLElement).getByRole("button", { name: "Keep" }),
    ).toBeEnabled();
    expect(
      within(bar as HTMLElement).getByRole("button", { name: "Show edit" }),
    ).toHaveTextContent("Show edit");
    moveAnchor(IN_VIEW);
    expect(screen.queryByRole("button", { name: "Show edit" })).toBeNull();
  });

  it("never hides a pinned bar and keeps it inside the viewport", () => {
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled />);
    moveAnchor({ left: 200, top: 5000, right: 300, bottom: 5040 });
    const bar = floatingBar() as HTMLElement;
    expect(bar.style.visibility).not.toBe("hidden");
    expect(Number.parseFloat(bar.style.top)).toBeLessThan(window.innerHeight);
    expect(Number.parseFloat(bar.style.top)).toBeGreaterThanOrEqual(0);
  });

  it.each([
    ["a pending edit", EDIT_SELECTIONS.suggestion, "Show edit"],
    ["a clip", EDIT_SELECTIONS.clip, "Show selection"],
    ["a range", EDIT_SELECTIONS.rangeOnAllTracks, "Show selection"],
  ])("names the control for %s", (_name, selection, label) => {
    host(selection);
    render(<Scrolled />);
    moveAnchor(AWAY);
    const show = screen.getByRole("button", { name: label });
    expect(show).toHaveTextContent(label);
  });

  it("runs view.revealSelection on click without touching the selection or playhead", async () => {
    const spy = vi.spyOn(reveal, "revealAnchor").mockImplementation(() => {});
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled />);
    moveAnchor(AWAY);
    await userEvent.click(screen.getByRole("button", { name: "Show edit" }));
    await act(async () => {});
    expect(spy).toHaveBeenCalledTimes(1);
    expect(useDawStore.getState().selection).toEqual(
      EDIT_SELECTIONS.suggestion,
    );
    expect(useDawStore.getState().playheadSec).toBe(8);
  });

  it("orders Show after the verbs and before Clear", () => {
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled clear />);
    moveAnchor(AWAY);
    const names = within(floatingBar() as HTMLElement)
      .getAllByRole("button")
      .map((b) => b.getAttribute("aria-label") ?? b.textContent);
    expect(names.slice(-2)).toEqual(["Show edit", "Clear selection"]);
  });

  it("announces the way back once on the move away, not on every scroll tick", () => {
    host(EDIT_SELECTIONS.suggestion);
    const announceStatus = vi.fn();
    const real = useDawStore.getState().announceStatus;
    useDawStore.setState({ announceStatus });
    onTestFinished(() => useDawStore.setState({ announceStatus: real }));
    render(<Scrolled />);
    expect(announceStatus).not.toHaveBeenCalled();
    moveAnchor(AWAY);
    moveAnchor({ ...AWAY, left: 1600, right: 1700 });
    moveAnchor({ ...AWAY, left: 1700, right: 1800 });
    expect(announceStatus).toHaveBeenCalledTimes(1);
    expect(announceStatus).toHaveBeenCalledWith("Show edit to return to it");
    moveAnchor(IN_VIEW);
    expect(announceStatus).toHaveBeenCalledTimes(1);
  });

  it("takes the way-back hint down once the selection is in view again", () => {
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled />);
    moveAnchor(AWAY);
    expect(useDawStore.getState().feedbackToast?.message).toBe(
      "Show edit to return to it",
    );
    moveAnchor(IN_VIEW);
    expect(useDawStore.getState().feedbackToast).toBeNull();
  });

  it("leaves another toast alone when the selection returns to view", () => {
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled />);
    moveAnchor(AWAY);
    useDawStore.getState().announceStatus("Saved");
    moveAnchor(IN_VIEW);
    expect(useDawStore.getState().feedbackToast?.message).toBe("Saved");
  });

  it("moves focus to Clear, not the page, when Show unmounts under it", async () => {
    vi.spyOn(reveal, "revealAnchor").mockImplementation(() => {});
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled clear />);
    moveAnchor(AWAY);
    const show = screen.getByRole("button", { name: "Show edit" });
    show.focus();
    expect(show).toHaveFocus();
    moveAnchor(IN_VIEW);
    expect(screen.queryByRole("button", { name: "Show edit" })).toBeNull();
    expect(
      screen.getByRole("button", { name: "Clear selection" }),
    ).toHaveFocus();
  });

  it("moves the Tab stop with focus when Show unmounts under it", () => {
    vi.spyOn(reveal, "revealAnchor").mockImplementation(() => {});
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled />);
    moveAnchor(AWAY);
    screen.getByRole("button", { name: "Show edit" }).focus();
    moveAnchor(IN_VIEW);
    const stops = within(floatingBar() as HTMLElement)
      .getAllByRole("button")
      .filter((b) => b.tabIndex === 0);
    expect(document.activeElement).not.toBe(document.body);
    expect(stops).toEqual([document.activeElement]);
  });

  it("shows the control on the dock whenever the anchor is drawn, before Clear, and keeps both at 320 px", () => {
    host(EDIT_SELECTIONS.rangeOnAllTracks);
    render(<Scrolled form="dock" clear />);
    const bar = screen.getByRole("toolbar", { name: "Edit actions" });
    const show = within(bar).getByRole("button", { name: "Show selection" });
    expect(show).toHaveTextContent(/^Show$/);
    const names = within(bar)
      .getAllByRole("button")
      .map((b) => b.getAttribute("aria-label") ?? b.textContent);
    expect(names.slice(-2)).toEqual(["Show selection", "Clear selection"]);
    expect(
      within(bar).getByRole("button", { name: "Clear selection" }),
    ).toBeInTheDocument();
  });

  it("keeps Show working on the dock that stays when a sheet's dock unmounts", async () => {
    const spy = vi.spyOn(reveal, "revealAnchor").mockImplementation(() => {});
    host(EDIT_SELECTIONS.rangeOnAllTracks);
    const { rerender } = render(<Scrolled form="dock" clear extraDock />);
    rerender(<Scrolled form="dock" clear />);
    await userEvent.click(
      screen.getByRole("button", { name: "Show selection" }),
    );
    await act(async () => {});
    expect(spy).toHaveBeenCalledTimes(1);
  });

  it("pins an anchor that sits under the sticky track headers", () => {
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(
      function (this: HTMLElement) {
        return this.classList.contains("track-headers") ? 300 : 200;
      },
    );
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled header={300} />);
    moveAnchor({ left: 100, top: 200, right: 250, bottom: 240 });
    expect(
      screen.getByRole("button", { name: "Show edit" }),
    ).toBeInTheDocument();
    moveAnchor({ left: 100, top: 200, right: 400, bottom: 240 });
    expect(screen.queryByRole("button", { name: "Show edit" })).toBeNull();
  });

  it("marks the bar pinned only while it is, so the pinned look has a hook", () => {
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled />);
    expect(floatingBar()).not.toHaveClass("sys-actions--pinned");
    moveAnchor(AWAY);
    expect(floatingBar()).toHaveClass("sys-actions--pinned");
  });

  it("keeps the pinned bar right of the sticky track headers", () => {
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(
      function (this: HTMLElement) {
        return this.classList.contains("track-headers") ? 300 : 200;
      },
    );
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled header={300} />);
    moveAnchor({ left: 100, top: 200, right: 250, bottom: 240 });
    const bar = floatingBar() as HTMLElement;
    expect(Number.parseFloat(bar.style.left)).toBeGreaterThanOrEqual(300);
  });

  it("moves focus to another bar control, not the page, when Show unmounts and there is no Clear", () => {
    vi.spyOn(reveal, "revealAnchor").mockImplementation(() => {});
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled />);
    moveAnchor(AWAY);
    const show = screen.getByRole("button", { name: "Show edit" });
    show.focus();
    moveAnchor(IN_VIEW);
    expect(screen.queryByRole("button", { name: "Show edit" })).toBeNull();
    expect(document.activeElement).not.toBe(document.body);
    expect(floatingBar()).toContainElement(
      document.activeElement as HTMLElement,
    );
  });

  it("gives a phone dock no Show for a pending edit with no timeline time", () => {
    host(EDIT_SELECTIONS.suggestion, {
      project: {
        ...editFixtureProject(),
        pending_edits: editFixtureProject().pending_edits.map((e) => ({
          ...e,
          timeline_start: null,
        })),
      },
    });
    render(<Scrolled form="dock" clear />);
    expect(screen.queryByRole("button", { name: /^Show / })).toBeNull();
  });

  it("does not hold an attached bar right of the headers, only a pinned one", () => {
    vi.spyOn(HTMLElement.prototype, "offsetWidth", "get").mockImplementation(
      function (this: HTMLElement) {
        return this.classList.contains("track-headers") ? 300 : 200;
      },
    );
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled header={300} />);
    moveAnchor({ left: 310, top: 200, right: 330, bottom: 240 });
    expect(screen.queryByRole("button", { name: "Show edit" })).toBeNull();
    const bar = floatingBar() as HTMLElement;
    expect(Number.parseFloat(bar.style.left)).toBeLessThan(300);
  });

  it("skips a disabled control when it hands focus on from Show", () => {
    vi.spyOn(reveal, "revealAnchor").mockImplementation(() => {});
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled />);
    moveAnchor(AWAY);
    const first = within(floatingBar() as HTMLElement).getAllByRole(
      "button",
    )[0];
    (first as HTMLButtonElement).disabled = true;
    screen.getByRole("button", { name: "Show edit" }).focus();
    moveAnchor(IN_VIEW);
    expect(document.activeElement).not.toBe(first);
    expect(document.activeElement).not.toBe(document.body);
  });

  it("gives the dock no Show where neither Clear nor Close holds its slot", () => {
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled form="dock" />);
    expect(screen.queryByRole("button", { name: "Show edit" })).toBeNull();
  });

  it("folds a verb into More for Show's slot so the dock's start slot never overflows", () => {
    const verbCount = (withShow: boolean) => {
      host(EDIT_SELECTIONS.rangeOnAllTracks);
      const { unmount } = render(
        withShow ? (
          <Scrolled form="dock" clear />
        ) : (
          <EditActionBar form="dock" root={null} clear />
        ),
      );
      const start = document.querySelector(
        ".sys-dock-slot--start",
      ) as HTMLElement;
      const n = within(start)
        .getAllByRole("button")
        .filter((b) => b.getAttribute("aria-label") !== "More").length;
      unmount();
      return n;
    };
    // The end slot holds Show and Clear, two controls: the verbs give up one slot.
    expect(verbCount(true)).toBe(verbCount(false) - 1);
  });

  it("measures again when the scroller resizes, with no scroll event", () => {
    stubResizeObserver();
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled />);
    expect(screen.queryByRole("button", { name: "Show edit" })).toBeNull();
    anchorRect = AWAY;
    act(() => {
      for (const ro of FakeResizeObserver.all) ro.fire();
    });
    expect(
      screen.getByRole("button", { name: "Show edit" }),
    ).toBeInTheDocument();
  });

  it("pins an anchor past the scroller's right edge though the window still shows it", () => {
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled />);
    moveAnchor({ left: 850, top: 200, right: 950, bottom: 240 });
    expect(
      screen.getByRole("button", { name: "Show edit" }),
    ).toBeInTheDocument();
  });

  it("shows no bar for an anchor with no area, instead of parking it at the corner", () => {
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled />);
    moveAnchor({ left: 0, top: 0, right: 0, bottom: 0 });
    expect(floatingBar()).toBeNull();
  });

  it("labels the dock control Show edit for a pending edit", () => {
    host(EDIT_SELECTIONS.suggestion);
    render(<Scrolled form="dock" clear />);
    expect(
      screen.getByRole("button", { name: "Show edit" }),
    ).toBeInTheDocument();
  });
});
