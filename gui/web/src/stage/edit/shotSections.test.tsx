import { act, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { clearRegisteredCommands } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawStore } from "../../state/dawStore";
import { emptyProgramSession } from "../../state/programSessionSlice";
import { expectNoA11yViolations } from "../../test/a11y";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import {
  programCamera,
  programShot,
  programView,
} from "../../test/programFixtures";
import type { ProgramView } from "../../types/project.generated";
import { sendProgramCommand } from "../../video/programCommands";
import { SectionsBody } from "./SectionsBody";
import { ShotSections } from "./ShotSectionsView";

vi.mock("../../video/programCommands", () => ({
  sendProgramCommand: vi.fn(),
}));
vi.mock("../../commands/seek", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../commands/seek")>()),
  seekTransport: vi.fn().mockResolvedValue({ status: "ok" }),
}));

const PATH = "/episodes/ep-shot/episode.sharecut";
const sent = vi.mocked(sendProgramCommand);
const CAMERAS = [
  programCamera("cam-1", {
    label: "Host Cam",
    wide: true,
    follows_track_id: "host",
  }),
  programCamera("cam-2", { label: "Guest Cam" }),
  programCamera("cam-3", { label: "Third Cam", synced: false }),
];
const VIDEO = programView({
  mode: "auto",
  cameras: CAMERAS,
  shots: [
    programShot("shot-1", 4, 11, "cam-1", { reason: "active_speaker" }),
    programShot("shot-2", 11, 20, "cam-2", {
      source: "pinned",
      locked_by: "pin",
    }),
  ],
});

function open(video: ProgramView = VIDEO, shotId = "shot-1") {
  useDawStore.getState().hydrate(
    PATH,
    minimalProject({
      tracks: [sampleTrack({ id: "host", speaker: "Mira" })],
      video,
    }),
  );
  useDawStore.setState({
    guestMode: null,
    programSession: emptyProgramSession(PATH),
    selection: { kind: "shot", id: shotId },
    stage: "edit",
  });
  return render(<ShotSections shotId={shotId} />);
}

beforeEach(() => {
  clearRegisteredCommands();
  registerDawCommands();
  sent.mockReset();
  sent.mockResolvedValue({
    changed: true,
    switchCount: 1,
    summary: "",
    stillLocked: [],
    queued: false,
    shotId: null,
    historyHead: null,
  });
});

describe("Shot sections", () => {
  it("shows the span, the angle chips, why, what holds the shot, and passes axe", async () => {
    const { container } = open();
    expect(screen.getByText(/0:04 to 0:11 · 7\.0 s/)).toBeInTheDocument();
    const chips = screen.getByRole("group", { name: "Angle" });
    expect(
      within(chips).getByRole("button", { name: "Host Cam (1)" }),
    ).toHaveAttribute("aria-pressed", "true");
    expect(
      within(chips).getByRole("button", { name: "Third Cam (3)" }),
    ).toBeDisabled();
    expect(
      within(chips).getByRole("button", { name: "Third Cam (3)" }),
    ).toHaveAttribute("title", "Still syncing");
    expect(within(chips).getByRole("button", { name: "4-up" })).toBeDisabled();
    expect(screen.getByText("Why this angle")).toBeInTheDocument();
    expect(
      screen.getByText("The director may re-cut this after an edit nearby"),
    ).toBeInTheDocument();
    expect(await screen.findByText("Overlay")).toBeInTheDocument();
    await expectNoA11yViolations(container);
  });

  it("offers a grid for every synced camera, and shows a 6-up shot as one", async () => {
    const ids = [1, 2, 3, 4, 5, 6].map((n) => `cam-${String(n)}`);
    open(
      programView({
        cameras: ids.map((id) => programCamera(id)),
        shots: [
          programShot("shot-1", 4, 11, "cam-1", {
            source: "pinned",
            reason: "layout_override",
            also: ids.slice(1),
            layout: 6,
          }),
        ],
      }),
    );
    const chips = screen.getByRole("group", { name: "Angle" });
    expect(within(chips).getByRole("button", { name: "6-up" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    expect(within(chips).queryByRole("button", { name: "7-up" })).toBeNull();
    expect(
      screen.getByText("Showing the 6-up grid layout for this shot."),
    ).toBeInTheDocument();
    await userEvent.click(within(chips).getByRole("button", { name: "5-up" }));
    expect(sent).toHaveBeenCalledWith(PATH, {
      kind: "angle",
      payload: { shot_id: "shot-1", cam: "cam-1", also: ids.slice(1, 5) },
    });
  });

  it("keeps the 6-up button of a 6-up shot when a camera loses its sync", () => {
    const ids = [1, 2, 3, 4, 5, 6].map((n) => `cam-${String(n)}`);
    open(
      programView({
        cameras: ids.map((id) => programCamera(id, { synced: id !== "cam-6" })),
        shots: [
          programShot("shot-1", 4, 11, "cam-1", {
            also: ids.slice(1),
            layout: 6,
          }),
        ],
      }),
    );
    const sixUp = screen.getByRole("button", { name: "6-up" });
    expect(sixUp).toHaveAttribute("aria-pressed", "true");
    expect(sixUp).toHaveAttribute("title", "Needs more synced cameras");
  });

  it("fills the Inspector body for a selected shot", () => {
    open();
    render(<SectionsBody withRange={false} />);
    expect(screen.getAllByRole("button", { name: "Pin shot" })).toHaveLength(2);
  });

  it("changes the angle with the shot id it rendered with", async () => {
    open();
    await userEvent.click(
      screen.getByRole("button", { name: "Guest Cam (2)" }),
    );
    expect(sent).toHaveBeenCalledWith(PATH, {
      kind: "angle",
      payload: { shot_id: "shot-1", cam: "cam-2" },
    });
  });

  it("pins and unpins, and offers Mark reviewed only on an auto shot", async () => {
    open();
    await userEvent.click(screen.getByRole("button", { name: "Pin shot" }));
    expect(sent).toHaveBeenLastCalledWith(PATH, {
      kind: "angle",
      payload: { shot_id: "shot-1", cam: "cam-1" },
    });
    await userEvent.click(
      screen.getByRole("button", { name: "Mark reviewed" }),
    );
    expect(sent).toHaveBeenLastCalledWith(PATH, {
      kind: "review",
      payload: { shot_ids: ["shot-1"] },
    });
  });

  it("reads Unpin shot and Pinned by you for a pinned shot, with no Mark reviewed", async () => {
    open(VIDEO, "shot-2");
    expect(screen.getByText("Pinned by you")).toBeInTheDocument();
    expect(
      screen.queryByRole("button", { name: "Mark reviewed" }),
    ).not.toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Unpin shot" }));
    expect(sent).toHaveBeenLastCalledWith(PATH, {
      kind: "unpin",
      payload: { shot_ids: ["shot-2"] },
    });
  });

  it("holds the buttons with Saving… while this shot is in flight", () => {
    open();
    act(() =>
      useDawStore
        .getState()
        .patchProgramSession({ inFlightShotIds: ["shot-1"] }),
    );
    const pin = screen.getByRole("button", { name: "Pin shot" });
    expect(pin).toBeDisabled();
    expect(pin).toHaveAttribute("title", "Saving…");
  });

  it("opens Reframe and Overlays on this shot through the Video studio", async () => {
    open();
    await userEvent.click(screen.getByRole("button", { name: "Reframe…" }));
    expect(useDawStore.getState().programSession).toMatchObject({
      studioOpen: true,
      studioIntent: { tab: "reframe", shotId: "shot-1", cameraId: "cam-1" },
    });
    await userEvent.click(
      screen.getByRole("button", { name: "Open Overlays" }),
    );
    expect(useDawStore.getState().programSession?.studioIntent).toEqual({
      tab: "overlays",
      shotId: "shot-1",
      cameraId: null,
    });
  });

  it("names the comment that holds the shot and opens it", async () => {
    const held = programView({
      mode: "auto",
      cameras: CAMERAS,
      shots: [
        programShot("shot-1", 4, 11, "cam-1", {
          locked_by: "comment",
          held_by_comment: "c-1",
        }),
      ],
    });
    open(held);
    act(() =>
      useDawStore.setState((s) => ({
        project: s.project && {
          ...s.project,
          comments: [
            {
              id: "c-1",
              body: "Fix the intro, the cut feels late and the wide is wrong",
              author: "host",
              created_at: "2026-12-01T00:00:00Z",
              timeline_start: 5,
              timeline_end: 9,
              resolved: false,
            } as never,
          ],
        },
      })),
    );
    await userEvent.click(
      screen.getByRole("button", {
        name: 'Held by a comment: "Fix the intro, the cut feels late and th…"',
      }),
    );
    expect(useDawStore.getState().selection).toEqual({
      kind: "comment",
      id: "c-1",
    });
  });

  it("says when the shot is gone", () => {
    open(VIDEO, "missing");
    expect(screen.getByText("That shot can't be found")).toBeInTheDocument();
  });
});
