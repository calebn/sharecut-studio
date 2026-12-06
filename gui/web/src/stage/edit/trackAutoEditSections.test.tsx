import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../../api";
import { EDITING_OFF_REASON } from "../../commands/seamCommands";
import { GUEST_HISTORY_ONLY, UNDO_IN_HISTORY } from "../../edit/seam";
import { shareProjectKey } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { inspectKeyOf } from "../../state/selection";
import { expectNoA11yViolations } from "../../test/a11y";
import {
  appliedEditRecord,
  minimalProject,
  sampleTrack,
} from "../../test/fixtures";
import type { AppliedEditRecord, Selection } from "../../types/project";
import { SectionsBody } from "./SectionsBody";
import { useTrackSections } from "./trackSections";

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  restoreAppliedEdit: vi.fn(async () => undefined),
}));

const PATH = "/tmp/ep.json";

function TrackSectionTitlesProbe() {
  const sections = useTrackSections({ kind: "track", trackId: "host" });
  return (
    <div data-testid="section-titles">
      {sections?.map((s) => s.title ?? s.id).join("|")}
    </div>
  );
}

function openTrack(
  records: AppliedEditRecord[],
  opts: {
    projectPath?: string;
    guestMode?: string | null;
    shareCapabilities?: string[] | null;
  } = {},
) {
  const selection: Selection = { kind: "track", trackId: "host" };
  useDawStore.getState().hydrate(
    opts.projectPath ?? PATH,
    minimalProject({
      tracks: [
        sampleTrack({
          id: "host",
          label: "Mira",
          speaker: "Mira",
          room_tone_kind: "extracted",
        }),
        sampleTrack({ id: "guest", label: "Tomas", speaker: "Tomas" }),
      ],
      applied_edits: {
        count: records.length,
        records,
      },
    }),
    opts.guestMode ?? null,
    opts.shareCapabilities ?? null,
  );
  useDawStore.setState({
    selection,
    inspectorKey: inspectKeyOf(selection),
  });
  return render(
    <>
      <TrackSectionTitlesProbe />
      <SectionsBody withRange={false} />
    </>,
  );
}

beforeEach(() => {
  vi.mocked(api.restoreAppliedEdit).mockReset().mockResolvedValue(undefined);
});

afterEach(() => {
  cleanup();
});

describe("trackAutoEditSections", () => {
  it("omits Automatic edits when the track has zero matching records", () => {
    openTrack([
      appliedEditRecord({
        id: "other-track",
        operation: "balance_levels",
        track_ids: ["guest"],
        restore: { state: "ready" },
      }),
    ]);
    expect(screen.getByTestId("section-titles")).toHaveTextContent("track");
    expect(screen.getByText(/Staging gain/)).toBeInTheDocument();
    expect(
      screen.getByText(/Cut from this track's own quiet stretch/),
    ).toBeInTheDocument();
  });

  it("lists track auto-edits most recent first and dispatches RestoreAppliedEdit for ready records", async () => {
    const records: AppliedEditRecord[] = [
      appliedEditRecord({
        id: "r-bed",
        operation: "extract_room_tone_beds",
        track_ids: ["host"],
        reason: "extracted room tone",
        timeline_start: null,
        timeline_end: null,
        source_start: null,
        source_end: null,
        applied_at: new Date(Date.now() - 5 * 60_000).toISOString(),
        restore: { state: "ready" },
      }),
      appliedEditRecord({
        id: "r-gate",
        operation: "fill_gate_holes",
        track_ids: ["host"],
        reason: "mode auto",
        timeline_start: null,
        timeline_end: null,
        source_start: null,
        source_end: null,
        applied_at: new Date(Date.now() - 3 * 60_000).toISOString(),
        restore: { state: "ready" },
      }),
      appliedEditRecord({
        id: "r-balance",
        operation: "balance_levels",
        track_ids: ["host", "guest"],
        reason: "target -16 LUFS",
        timeline_start: null,
        timeline_end: null,
        source_start: null,
        source_end: null,
        applied_at: new Date(Date.now() - 1 * 60_000).toISOString(),
        restore: { state: "ready" },
      }),
    ];

    const { container } = openTrack(records);
    expect(screen.getByTestId("section-titles")).toHaveTextContent(
      "track|Automatic edits",
    );
    expect(screen.getByText("Auto levels: target -16 LUFS")).toBeTruthy();
    expect(screen.getByText("Gate fill: mode auto")).toBeTruthy();
    expect(screen.getByText("Room-tone bed: extracted room tone")).toBeTruthy();
    expect(screen.getByText(/Mira, Tomas/)).toBeTruthy();

    const orderedIds = Array.from(
      container.querySelectorAll<HTMLElement>("[data-auto-edit-id]"),
    ).map((el) => el.dataset.autoEditId);
    expect(orderedIds).toEqual(["r-balance", "r-gate", "r-bed"]);

    await expectNoA11yViolations(container);

    const balanceRow = container.querySelector<HTMLElement>(
      '[data-auto-edit-id="r-balance"]',
    )!;
    const restoreBtn = within(balanceRow).getByRole("button", {
      name: /Restore/,
    });
    expect(restoreBtn).toBeEnabled();

    await act(async () => {
      fireEvent.click(restoreBtn);
    });

    await waitFor(() => {
      expect(api.restoreAppliedEdit).toHaveBeenCalledExactlyOnceWith(PATH, [
        "r-balance",
      ]);
    });
    expect(useDawStore.getState().selection).toEqual({
      kind: "track",
      trackId: "host",
    });
    expect(useDawStore.getState().feedbackToast?.message).toBe(
      "Restored Auto levels: target -16 LUFS on 2 tracks",
    );
  });

  it("displays refusal message and disables Restore when blocked", async () => {
    const message = "Track host levels changed after this auto-balance.";
    const { container } = openTrack([
      appliedEditRecord({
        id: "r-blocked",
        operation: "balance_levels",
        track_ids: ["host"],
        reason: "target -16 LUFS",
        restore: {
          state: "blocked",
          code: "track_levels_changed",
          message,
          blocked_by: [],
        },
      }),
    ]);

    expect(screen.getByText(message)).toBeTruthy();
    const restoreBtn = screen.getByRole("button", { name: /Restore/ });
    expect(restoreBtn).toBeDisabled();
    await expectNoA11yViolations(container);

    fireEvent.click(restoreBtn);
    expect(api.restoreAppliedEdit).not.toHaveBeenCalled();
  });

  it("shows History-only guidance and disables Restore when history_only", async () => {
    const record = appliedEditRecord({
      id: "r-hist",
      operation: "extract_room_tone_beds",
      track_ids: ["host"],
      reason: "replaced extracted room tone",
      restore: { state: "history_only" },
    });

    const { container } = openTrack([record]);
    expect(screen.getByText(UNDO_IN_HISTORY)).toBeTruthy();
    const restoreBtn = screen.getByRole("button", { name: /Restore/ });
    expect(restoreBtn).toBeDisabled();
    await expectNoA11yViolations(container);

    cleanup();

    openTrack([record], {
      projectPath: shareProjectKey("tok"),
      guestMode: "edit",
      shareCapabilities: ["view", "play", "edit"],
    });
    expect(screen.getByText(GUEST_HISTORY_ONLY)).toBeTruthy();
    expect(screen.getByRole("button", { name: /Restore/ })).toBeDisabled();
  });

  it("allows an editor share guest to restore a ready track auto-edit", async () => {
    openTrack(
      [
        appliedEditRecord({
          id: "r-guest-ready",
          operation: "balance_levels",
          track_ids: ["host"],
          reason: "target -16 LUFS",
          restore: { state: "ready" },
        }),
      ],
      {
        projectPath: shareProjectKey("tok"),
        guestMode: "edit",
        shareCapabilities: ["view", "play", "edit"],
      },
    );
    const restoreBtn = screen.getByRole("button", { name: /Restore/ });
    expect(restoreBtn).toBeEnabled();
    await act(async () => {
      fireEvent.click(restoreBtn);
    });
    await waitFor(() => {
      expect(api.restoreAppliedEdit).toHaveBeenCalledWith(
        shareProjectKey("tok"),
        ["r-guest-ready"],
      );
    });
  });

  it("shows read-only explanation without Restore button for non-editor guests", async () => {
    const { container } = openTrack(
      [
        appliedEditRecord({
          id: "r-ready",
          operation: "fill_gate_holes",
          track_ids: ["host"],
          reason: "mode auto",
          restore: { state: "ready" },
        }),
      ],
      {
        projectPath: shareProjectKey("tok"),
        guestMode: "view",
        shareCapabilities: [],
      },
    );

    expect(screen.getByText(EDITING_OFF_REASON)).toBeTruthy();
    expect(screen.queryByRole("button", { name: /Restore/ })).toBeNull();
    await expectNoA11yViolations(container);
  });
});
