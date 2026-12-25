import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import * as api from "../../api";
import { EDITING_OFF_REASON } from "../../commands/seamCommands";
import { GUEST_HISTORY_ONLY, UNDO_IN_HISTORY } from "../../edit/seam";
import { shareProjectKey } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { inspectKeyOf } from "../../state/selection";
import { expectNoA11yViolations } from "../../test/a11y";
import { expectTip } from "../../test/expectTip";
import {
  appliedEditRecord,
  clipRow,
  minimalProject,
  sampleTrack,
} from "../../test/fixtures";
import type { AppliedEditRecord, Selection } from "../../types/project";
import { SectionsBody } from "./SectionsBody";

vi.mock("../../api", async (importOriginal) => ({
  ...(await importOriginal<typeof import("../../api")>()),
  restoreAppliedEdit: vi.fn(async () => undefined),
}));

const PATH = "/tmp/ep.json";

function muteRecord(
  overrides: Partial<AppliedEditRecord> = {},
): AppliedEditRecord {
  return appliedEditRecord({
    id: "m1",
    operation: "approve_edits",
    track_ids: ["host"],
    timeline_start: 2,
    timeline_end: 3.5,
    source_start: 2,
    source_end: 3.5,
    reason: "off_speaker",
    applied_at: new Date(Date.now() - 4 * 60_000).toISOString(),
    params: { mute: true, mute_ownership: "off_speaker" },
    restore: { state: "ready" },
    ...overrides,
  });
}

function open(
  record: AppliedEditRecord | null = muteRecord(),
  opts: {
    projectPath?: string;
    guestMode?: string | null;
    shareCapabilities?: string[] | null;
  } = {},
) {
  const selection: Selection = {
    kind: "appliedMute",
    id: record?.id ?? "m1",
    trackId: "host",
  };
  useDawStore.getState().hydrate(
    opts.projectPath ?? PATH,
    minimalProject({
      tracks: [sampleTrack({ id: "host", label: "Mira", speaker: "Mira" })],
      clips: {
        tracks: {
          host: [
            clipRow({
              id: "c1",
              track_id: "host",
              source_start: 0,
              source_end: 10,
              timeline_start: 0,
              timeline_end: 10,
            }),
          ],
        },
        clip_count: 1,
      },
      applied_edits: {
        count: record ? 1 : 0,
        records: record ? [record] : [],
      },
    }),
    opts.guestMode ?? null,
    opts.shareCapabilities ?? null,
  );
  useDawStore.setState({
    selection,
    inspectorKey: inspectKeyOf(selection),
  });
  return render(<SectionsBody withRange={false} />);
}

beforeEach(() => {
  vi.mocked(api.restoreAppliedEdit).mockReset().mockResolvedValue(null);
});

afterEach(() => {
  cleanup();
});

describe("appliedMuteSections", () => {
  it("shows details and dispatches RestoreAppliedEdit for a ready mute", async () => {
    const { container } = open();
    expect(screen.getByText("Mute: off_speaker")).toBeTruthy();
    expect(screen.getByText("Mira")).toBeTruthy();
    expect(screen.getByText("4 min ago")).toBeTruthy();
    expect(screen.getByText("Off-speaker automatic mute")).toBeTruthy();

    await expectNoA11yViolations(container);

    const restore = screen.getByRole("button", { name: "Restore" });
    expect(restore).toBeEnabled();

    await act(async () => {
      fireEvent.click(restore);
    });

    await waitFor(() => {
      expect(api.restoreAppliedEdit).toHaveBeenCalledExactlyOnceWith(PATH, [
        "m1",
      ]);
    });
    expect(useDawStore.getState().selection).toBeNull();
  });

  it("shows the blocked message and keeps Restore disabled when blocked", async () => {
    const message =
      "A later edit mutes or cuts some of the same audio. Restore e2 first.";
    const { container } = open(
      muteRecord({
        restore: {
          state: "blocked",
          code: "overlapped_by_later",
          message,
          blocked_by: ["e2"],
        },
      }),
    );

    expect(screen.getByText(message)).toBeTruthy();
    const restore = screen.getByRole("button", { name: "Restore" });
    expect(restore).toBeDisabled();
    expectTip(restore, message);

    await act(async () => {
      fireEvent.click(restore);
    });
    expect(api.restoreAppliedEdit).not.toHaveBeenCalled();

    await expectNoA11yViolations(container);
  });

  it("shows history-only guidance and disables Restore for history_only records", () => {
    open(muteRecord({ restore: { state: "history_only" } }));
    expect(screen.getByText(UNDO_IN_HISTORY)).toBeTruthy();
    const restore = screen.getByRole("button", { name: "Restore" });
    expect(restore).toBeDisabled();
    expectTip(restore, UNDO_IN_HISTORY);
  });

  it("hides Restore for non-editor share guests while allowing inspection", async () => {
    const { container } = open(muteRecord(), {
      projectPath: shareProjectKey("tok"),
      guestMode: "view",
      shareCapabilities: ["view", "play"],
    });

    expect(screen.getByText("Mute: off_speaker")).toBeTruthy();
    expect(screen.getByText(EDITING_OFF_REASON)).toBeTruthy();
    expect(screen.queryByRole("button", { name: "Restore" })).toBeNull();

    await expectNoA11yViolations(container);
  });

  it("allows an editor share guest to restore a ready mute and shows guest history note for history_only", async () => {
    open(muteRecord(), {
      projectPath: shareProjectKey("tok"),
      guestMode: "edit",
      shareCapabilities: ["view", "play", "edit"],
    });
    const restore = screen.getByRole("button", { name: "Restore" });
    expect(restore).toBeEnabled();
    await act(async () => {
      fireEvent.click(restore);
    });
    expect(api.restoreAppliedEdit).toHaveBeenCalledWith(
      shareProjectKey("tok"),
      ["m1"],
    );

    cleanup();
    open(muteRecord({ restore: { state: "history_only" } }), {
      projectPath: shareProjectKey("tok"),
      guestMode: "edit",
      shareCapabilities: ["view", "play", "edit"],
    });
    expect(screen.getByText(GUEST_HISTORY_ONLY)).toBeTruthy();
  });

  it("shows a missing note when the record is gone", () => {
    open(null);
    expect(
      screen.getByText("This automatic mute is no longer on the track."),
    ).toBeTruthy();
  });
});
