import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { seekTransport } from "../../commands/seek";
import { useDawStore } from "../../state/dawStore";
import { emptyProgramSession } from "../../state/programSessionSlice";
import { inspectorOpenFor } from "../../state/selection";
import { expectNoA11yViolations } from "../../test/a11y";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import {
  programCamera,
  programShot,
  programView,
} from "../../test/programFixtures";
import { parseHistoryEntryId } from "../../types/project";
import type { ProgramView } from "../../types/project.generated";
import { sendProgramCommand } from "../../video/programCommands";
import { InspectorHost } from "./InspectorHost";
import { ProgramBar } from "./ProgramBar";
import * as programBarStories from "./ProgramBar.stories";

vi.mock("../../video/programCommands", () => ({
  sendProgramCommand: vi.fn(),
}));
vi.mock("../../commands/seek", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../commands/seek")>()),
  seekTransport: vi.fn().mockResolvedValue({ status: "ok" }),
}));

const PATH = "/episodes/ep-bar/episode.sharecut";
const sent = vi.mocked(sendProgramCommand);
const HEAD = parseHistoryEntryId("h-bar");
const CAMERAS = [
  programCamera("cam-1", { label: "Host Cam" }),
  programCamera("cam-2", { label: "Guest Cam" }),
];
const FRESH = programView({ mode: "manual", cameras: CAMERAS });
const DIRECTED = programView({
  mode: "auto",
  cameras: CAMERAS,
  shots: [
    programShot("a", 0, 6, "cam-1", { reason: "active_speaker" }),
    programShot("b", 6, 12, "cam-2", { reason: "cut_lead" }),
    programShot("c", 12, 20, "cam-1", { reason: "cut_lead" }),
  ],
});

function open(video: ProgramView | null, withPlay = false) {
  useDawStore.getState().hydrate(PATH, minimalProject({ video }));
  useDawStore.setState({
    guestMode: null,
    stage: "edit",
    shellBreakpoint: "desktop",
    playheadSec: 7,
    isPlaying: false,
    selection: null,
    inspectorKey: null,
    programSession: emptyProgramSession(PATH),
  });
  return render(<ProgramBar withPlay={withPlay} />);
}

function InspectorProbe() {
  const shown = useDawStore((s) =>
    inspectorOpenFor(s.selection, s.inspectorKey),
  );
  return (
    <InspectorHost
      shell="desktop"
      root={document.body}
      regionRef={() => undefined}
      sheet={{
        open: shown,
        rangeActionsInSheet: false,
        close: vi.fn(),
        dismiss: vi.fn(),
      }}
    />
  );
}

const session = () => useDawStore.getState().programSession;
const toast = () => useDawStore.getState().feedbackToast;

beforeEach(() => {
  localStorage.clear();
  clearRegisteredCommands();
  registerDawCommands();
  vi.mocked(seekTransport).mockClear();
  sent.mockReset();
  sent.mockResolvedValue({
    changed: true,
    switchCount: 3,
    summary: "",
    stillLocked: [],
    queued: false,
    shotId: null,
    historyHead: HEAD,
  });
});

describe("ProgramBar", () => {
  it("renders nothing on an audio-only project or one with a single camera", () => {
    const audio = open(null);
    expect(audio.container).toBeEmptyDOMElement();
    audio.unmount();
    const single = open(programView({ cameras: [CAMERAS[0]!] }));
    expect(single.container).toBeEmptyDOMElement();
  });

  it("offers the card, directs the show in one send and says what it did with Undo", async () => {
    const { container } = open(FRESH);
    const card = screen.getByRole("region", { name: "Direct the show" });
    expect(
      within(card).getByText(/cut between your 2 cameras as people talk/),
    ).toBeInTheDocument();
    await expectNoA11yViolations(container);
    await userEvent.click(
      within(card).getByRole("button", { name: "Direct the show" }),
    );
    expect(sent).toHaveBeenCalledWith(PATH, {
      kind: "mode",
      payload: { mode: "auto" },
    });
    await waitFor(() =>
      expect(toast()).toMatchObject({
        message: "Directed the show: 3 switches",
        undo: HEAD,
      }),
    );
  });

  it("offers Direct the show under More beside pinned shots, not as the card", async () => {
    open(
      programView({
        mode: "manual",
        cameras: CAMERAS,
        shots: [
          programShot("p1", 0, 5, CAMERAS[0]!.id, {
            source: "pinned",
            locked_by: "pin",
          }),
        ],
      }),
    );
    expect(screen.getByText("Director off · 1 pinned shot")).toBeVisible();
    expect(
      screen.queryByRole("region", { name: "Direct the show" }),
    ).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    await userEvent.click(
      screen.getByRole("menuitem", { name: /Direct the show/ }),
    );
    expect(sent).toHaveBeenCalledWith(PATH, {
      kind: "mode",
      payload: { mode: "auto" },
    });
  });

  it("keeps Not now on this device and tells where the command lives", async () => {
    open(FRESH);
    await userEvent.click(screen.getByRole("button", { name: "Not now" }));
    expect(
      screen.queryByRole("region", { name: "Direct the show" }),
    ).toBeNull();
    expect(sent).not.toHaveBeenCalled();
    expect(localStorage.length).toBe(1);
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Direct the show is in Commands and shortcuts any time.",
    );
    expect(screen.getByText("Director off")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    expect(
      screen.getByRole("menuitem", { name: /^Direct the show/ }),
    ).toBeInTheDocument();
  });

  it("names the live switch and ends it", async () => {
    open(DIRECTED);
    act(() =>
      useDawStore.getState().patchProgramSession({
        livePin: {
          kind: "camera",
          pick: { cam: "cam-2", also: [] },
          startedAtSec: 724,
        },
      }),
    );
    expect(screen.getByText("Live · Guest Cam since 12:04")).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: /^End/ }));
    await waitFor(() => expect(session()?.livePin).toBeNull());
  });

  it("starts review at the first unreviewed switch at or after the playhead and plays it from 1.5 s before", async () => {
    open(DIRECTED);
    expect(screen.getByText("Director made 3 switches")).toBeInTheDocument();
    await userEvent.click(
      screen.getByRole("button", { name: "Review switches" }),
    );
    expect(session()?.reviewShotId).toBe("b");
    expect(useDawStore.getState().selection).toEqual({
      kind: "shot",
      id: "b",
    });
    expect(seekTransport).toHaveBeenCalledWith(4.5, null);
    expect(screen.getByText(/Switch 2 of 3 · 0:06 · Guest Cam/)).toBeVisible();
  });

  it("steps with Next without marking and marks with Mark reviewed, then goes on", async () => {
    const { container } = open(DIRECTED);
    await userEvent.click(
      screen.getByRole("button", { name: "Review switches" }),
    );
    await userEvent.click(screen.getByRole("button", { name: /^Next switch/ }));
    expect(session()?.reviewShotId).toBe("c");
    expect(sent).not.toHaveBeenCalled();
    await userEvent.click(
      screen.getByRole("button", { name: /^Previous switch/ }),
    );
    expect(session()?.reviewShotId).toBe("b");
    await expectNoA11yViolations(container);
    await userEvent.click(
      screen.getByRole("button", { name: /^Mark reviewed/ }),
    );
    expect(sent).toHaveBeenCalledWith(PATH, {
      kind: "review",
      payload: { shot_ids: ["b"] },
    });
    await waitFor(() => expect(session()?.reviewShotId).toBe("c"));
    expect(toast()).toMatchObject({ message: "Marked reviewed", undo: HEAD });
  });

  it("ends review after the last switch is marked, and with Done", async () => {
    open(
      programView({
        mode: "auto",
        cameras: CAMERAS,
        shots: [programShot("a", 0, 6, "cam-1")],
      }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Review switches" }),
    );
    expect(session()?.reviewShotId).toBe("a");
    await userEvent.click(
      screen.getByRole("button", { name: /^Mark reviewed/ }),
    );
    await waitFor(() => expect(session()?.reviewShotId).toBeNull());
    await userEvent.click(
      screen.getByRole("button", { name: "Review switches" }),
    );
    await userEvent.click(screen.getByRole("button", { name: /^Done/ }));
    expect(session()?.reviewShotId).toBeNull();
  });

  it("changes the reviewed shot's angle with the number keys' command and the chips", async () => {
    open(DIRECTED);
    await userEvent.click(
      screen.getByRole("button", { name: "Review switches" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Host Cam (1)" }));
    expect(sent).toHaveBeenCalledWith(PATH, {
      kind: "angle",
      payload: { shot_id: "b", cam: "cam-1" },
    });
  });

  it("marks every switch reviewed in one send and then reads all reviewed", async () => {
    open(DIRECTED);
    expect(
      screen.queryByRole("button", { name: "Mark all reviewed" }),
    ).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: "More" }));
    await userEvent.click(
      screen.getByRole("menuitem", { name: /^Mark all reviewed/ }),
    );
    expect(sent).toHaveBeenCalledWith(PATH, { kind: "review", payload: {} });
    act(() =>
      useDawStore.setState((s) => ({
        project: s.project && {
          ...s.project,
          video: programView({
            mode: "auto",
            cameras: CAMERAS,
            shots: DIRECTED.shots.map((shot) => ({ ...shot, reviewed: true })),
          }),
        },
      })),
    );
    expect(screen.getByText("All 3 switches reviewed")).toBeInTheDocument();
  });

  it("keeps its place after a re-angle: the arrow goes to the next switch in time, not the first", async () => {
    const four = programView({
      mode: "auto",
      cameras: CAMERAS,
      shots: [
        programShot("a", 0, 6, "cam-1"),
        programShot("b", 6, 12, "cam-2"),
        programShot("c", 12, 20, "cam-1"),
        programShot("d", 20, 28, "cam-2"),
      ],
    });
    open(four);
    act(() => useDawStore.setState({ playheadSec: 13 }));
    await userEvent.click(
      screen.getByRole("button", { name: "Review switches" }),
    );
    expect(session()?.reviewShotId).toBe("c");
    act(() =>
      useDawStore.setState((s) => ({
        project: s.project && {
          ...s.project,
          video: {
            ...four,
            shots: four.shots.map((shot) =>
              shot.id === "c" ? { ...shot, source: "pinned" as const } : shot,
            ),
          },
        },
      })),
    );
    expect(screen.getByText(/^Switch 3 of 4/)).toBeVisible();
    vi.mocked(seekTransport).mockClear();
    await userEvent.click(screen.getByRole("button", { name: /^Next switch/ }));
    expect(session()?.reviewShotId).toBe("d");
    expect(seekTransport).toHaveBeenCalledWith(18.5, null);
    expect(screen.getByText(/^Switch 4 of 4/)).toBeVisible();
  });

  it("says First switch and Last switch at the ends and keeps its place", async () => {
    open(DIRECTED);
    act(() => useDawStore.setState({ playheadSec: 1 }));
    await userEvent.click(
      screen.getByRole("button", { name: "Review switches" }),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /^Previous switch/ }),
    );
    expect(useDawStore.getState().statusAnnouncement).toBe("First switch");
    expect(session()?.reviewShotId).toBe("a");
    await userEvent.click(screen.getByRole("button", { name: /^Next switch/ }));
    await userEvent.click(screen.getByRole("button", { name: /^Next switch/ }));
    await userEvent.click(screen.getByRole("button", { name: /^Next switch/ }));
    expect(useDawStore.getState().statusAnnouncement).toBe("Last switch");
    expect(session()?.reviewShotId).toBe("c");
  });

  it("numbers by position after marking and wraps to the first unreviewed switch", async () => {
    open(DIRECTED);
    act(() => useDawStore.setState({ playheadSec: 13 }));
    await userEvent.click(
      screen.getByRole("button", { name: "Review switches" }),
    );
    expect(screen.getByText(/^Switch 3 of 3/)).toBeVisible();
    await userEvent.click(
      screen.getByRole("button", { name: /^Mark reviewed/ }),
    );
    await waitFor(() => expect(session()?.reviewShotId).toBe("a"));
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "Back to the first unreviewed switch at 0:00",
    );
  });

  it("ends review and reads all reviewed when the last unreviewed switch is marked", async () => {
    open(DIRECTED);
    act(() => useDawStore.setState({ playheadSec: 13 }));
    await userEvent.click(
      screen.getByRole("button", { name: "Review switches" }),
    );
    act(() =>
      useDawStore.setState((s) => ({
        project: s.project && {
          ...s.project,
          video: {
            ...DIRECTED,
            shots: DIRECTED.shots.map((shot) =>
              shot.id === "c" ? shot : { ...shot, reviewed: true },
            ),
          },
        },
      })),
    );
    await userEvent.click(
      screen.getByRole("button", { name: /^Mark reviewed/ }),
    );
    await waitFor(() => expect(session()?.reviewShotId).toBeNull());
    expect(useDawStore.getState().statusAnnouncement).toBe(
      "All 3 switches reviewed",
    );
  });

  it("opens the Shot inspector from Inspect and keeps it open on the next switch", async () => {
    open(DIRECTED);
    render(<InspectorProbe />);
    await userEvent.click(
      screen.getByRole("button", { name: "Review switches" }),
    );
    expect(screen.queryByText("Why this angle")).toBeNull();
    await userEvent.click(screen.getByRole("button", { name: /^Inspect/ }));
    expect(screen.getByText("Why this angle")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: /^Next switch/ }));
    expect(session()?.reviewShotId).toBe("c");
    expect(useDawStore.getState().inspectorKey).toBe("shot:c");
    expect(screen.getByText("Why this angle")).toBeInTheDocument();
  });

  it("leaves the Inspector shut on the next switch when it was not open", async () => {
    open(DIRECTED);
    await userEvent.click(
      screen.getByRole("button", { name: "Review switches" }),
    );
    await userEvent.click(screen.getByRole("button", { name: /^Next switch/ }));
    expect(useDawStore.getState().inspectorKey).toBeNull();
  });

  it("sends Inspect in the Video studio to the Program tab on the shot under review", async () => {
    const { container } = open(DIRECTED, true);
    await userEvent.click(
      screen.getByRole("button", { name: "Review switches" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Inspect" }));
    expect(session()?.studioIntent).toEqual({
      tab: "program",
      shotId: "b",
      cameraId: null,
    });
    await expectNoA11yViolations(container);
  });

  it("shows the live switch and End ahead of the Direct the show card", async () => {
    open(FRESH);
    expect(
      screen.getByRole("region", { name: "Direct the show" }),
    ).toBeInTheDocument();
    act(() =>
      useDawStore.getState().patchProgramSession({
        livePin: {
          kind: "camera",
          pick: { cam: "cam-2", also: [] },
          startedAtSec: 724,
        },
      }),
    );
    expect(screen.getByText("Live · Guest Cam since 12:04")).toBeVisible();
    expect(screen.getByRole("button", { name: /^End/ })).toBeVisible();
    expect(
      screen.queryByRole("region", { name: "Direct the show" }),
    ).toBeNull();
    expect(screen.getByRole("region", { name: "Program" })).toHaveAttribute(
      "data-state",
      "live",
    );
  });

  it("reads the camera, the speaker and the reason the way the spec does", async () => {
    const named = programView({
      mode: "auto",
      cameras: [
        programCamera("cam-1", { label: "Cam 1", follows_track_id: "t1" }),
        programCamera("cam-2", { label: "Cam 2", follows_track_id: "t2" }),
      ],
      shots: [
        programShot("a", 0, 50, "cam-1"),
        programShot("b", 50, 100, "cam-2", { reason: "active_speaker" }),
        programShot("c", 100, 150, "cam-1"),
      ],
    });
    open(named);
    act(() =>
      useDawStore.setState((s) => ({
        playheadSec: 60,
        project: s.project && {
          ...s.project,
          tracks: [
            sampleTrack({ id: "t1", speaker: "Mira" }),
            sampleTrack({ id: "t2", speaker: "Sam" }),
          ],
        },
      })),
    );
    await userEvent.click(
      screen.getByRole("button", { name: "Review switches" }),
    );
    expect(
      screen.getByText("Switch 2 of 3 · 0:50 · Cam 2 (Sam) · Active speaker"),
    ).toBeVisible();
  });

  it("says the director is on when no switches exist yet, and not that it is off", () => {
    open(programView({ mode: "auto", cameras: CAMERAS }));
    expect(screen.getByText("Director on · no switches yet")).toBeVisible();
    expect(screen.queryByText(/Director off/)).toBeNull();
    expect(screen.queryByRole("button", { name: "More" })).toBeNull();
  });

  it("counts every director switch in the summary, not only the unreviewed ones", () => {
    open(
      programView({
        mode: "auto",
        cameras: CAMERAS,
        shots: DIRECTED.shots.map((shot, at) =>
          at === 0 ? { ...shot, reviewed: true } : shot,
        ),
      }),
    );
    expect(screen.getByText("Director made 3 switches")).toBeVisible();
  });

  it("leads with Play and Pause in the Video studio and not in Edit", () => {
    const studio = open(DIRECTED, true);
    expect(screen.getByRole("button", { name: "Play" })).toHaveAttribute(
      "aria-pressed",
      "false",
    );
    act(() => useDawStore.setState({ isPlaying: true }));
    expect(screen.getByRole("button", { name: "Pause" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    studio.unmount();
    open(DIRECTED);
    expect(screen.queryByRole("button", { name: /^(Play|Pause)$/ })).toBeNull();
  });

  it("names the Video studio row apart from the Edit row behind it", async () => {
    open(DIRECTED);
    render(<ProgramBar withPlay />);
    expect(
      screen.getByRole("region", { name: "Program in Video studio" }),
    ).toBeInTheDocument();
    await expectNoA11yViolations(document.body);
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

const { ReviewingSaving, Phone, DirectTheShowPhone } =
  composeStories(programBarStories);

describe("ProgramBar stories", () => {
  it("says Saving… on Mark reviewed while its send is in flight", async () => {
    const { canvas } = await show(ReviewingSaving);
    expect(
      canvas.getByRole("button", { name: /^Mark reviewed/ }),
    ).toHaveAttribute("data-tip", "Saving…");
  });

  it("drops the key caps on a phone", async () => {
    const { canvas, canvasElement } = await show(Phone);
    expect(
      canvas.getByRole("button", { name: /^Mark reviewed/ }),
    ).toBeVisible();
    expect(canvasElement.querySelector(".program-bar-cap")).toBeNull();
  });

  it("offers Direct the show on a phone", async () => {
    const { canvas } = await show(DirectTheShowPhone);
    expect(
      canvas.getByRole("button", { name: "Direct the show" }),
    ).toBeVisible();
  });
});
