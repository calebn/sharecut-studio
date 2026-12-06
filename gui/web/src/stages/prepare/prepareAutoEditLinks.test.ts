import { describe, expect, it } from "vitest";
import {
  appliedEditRecord,
  minimalProject,
  sampleTrack,
} from "../../test/fixtures";
import { enrichCleanRowWithAutoEditLink } from "./prepareAutoEditLinks";
import type { ReadyRowData } from "./ReadyList";

const BASE_ROWS: ReadyRowData[] = [
  { id: "add", state: "done", title: "Add audio", detail: "1 file" },
  { id: "transcribe", state: "done", title: "Transcribe", detail: "1 speaker" },
  { id: "align", state: "done", title: "Line up tracks", detail: "Done" },
  { id: "clean", state: "done", title: "Clean and level", detail: "Done" },
  {
    id: "suggest",
    state: "done",
    title: "Find suggestions",
    detail: "None to decide yet",
  },
];

describe("prepareAutoEditLinks", () => {
  it("enriches a done clean row when a restorable track auto-edit exists", () => {
    const project = minimalProject({
      tracks: [sampleTrack({ id: "host" }), sampleTrack({ id: "guest" })],
      applied_edits: {
        count: 1,
        records: [
          appliedEditRecord({
            id: "bal-1",
            operation: "balance_levels",
            track_ids: ["guest"],
            restore: { state: "ready" },
          }),
        ],
      },
    });

    const rows = enrichCleanRowWithAutoEditLink(BASE_ROWS, project);
    expect(rows.find((r) => r.id === "clean")?.action).toEqual({
      label: "Inspect in Edit",
      run: "inspect-auto-edits",
    });
  });

  it("leaves the clean row untouched when not done, already has an action, or only blocked/history_only edits exist", () => {
    const blockedProject = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      applied_edits: {
        count: 1,
        records: [
          appliedEditRecord({
            id: "bed-1",
            operation: "extract_room_tone_beds",
            track_ids: ["host"],
            restore: { state: "history_only" },
          }),
        ],
      },
    });
    expect(
      enrichCleanRowWithAutoEditLink(BASE_ROWS, blockedProject).find(
        (r) => r.id === "clean",
      )?.action,
    ).toBeUndefined();

    const readyProject = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      applied_edits: {
        count: 1,
        records: [
          appliedEditRecord({
            id: "gf-1",
            operation: "fill_gate_holes",
            track_ids: ["host"],
            restore: { state: "ready" },
          }),
        ],
      },
    });
    const queuedRows: ReadyRowData[] = BASE_ROWS.map((r) =>
      r.id === "clean" ? { ...r, state: "queued" } : r,
    );
    expect(
      enrichCleanRowWithAutoEditLink(queuedRows, readyProject).find(
        (r) => r.id === "clean",
      )?.action,
    ).toBeUndefined();

    const withExistingAction: ReadyRowData[] = BASE_ROWS.map((r) =>
      r.id === "clean" ? { ...r, action: { label: "Skip", run: "skip" } } : r,
    );
    expect(
      enrichCleanRowWithAutoEditLink(withExistingAction, readyProject).find(
        (r) => r.id === "clean",
      )?.action,
    ).toEqual({ label: "Skip", run: "skip" });
  });
});
