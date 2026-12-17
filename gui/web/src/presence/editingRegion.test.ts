import { describe, expect, it } from "vitest";
import { minimalProject } from "../test/fixtures";
import type { Selection } from "../types/project";
import { BEING_EDITED_LABEL, selectionToEditingRegion } from "./editingRegion";

describe("selectionToEditingRegion", () => {
  it("extracts an ordered range selection", () => {
    const project = minimalProject();
    const sel: Selection = {
      kind: "range",
      target: {
        kind: "exact_range",
        intervals: [
          { start: 4.0, end: 8.0 },
          { start: 9.0, end: 12.5 },
        ],
        track_ids: ["t1"],
        clips: [],
        media_seals: {},
      },
    };
    expect(selectionToEditingRegion(sel, project)).toEqual({
      start_sec: 4.0,
      end_sec: 12.5,
      track_id: "t1",
      label: BEING_EDITED_LABEL,
    });
  });

  it("extracts a clip and pending edit span", () => {
    const project = {
      ...minimalProject(),
      clips: {
        clip_count: 1,
        tracks: {
          t1: [
            {
              id: "c1",
              track_id: "t1",
              source_id: "s1",
              source_start: 0,
              source_end: 5,
              timeline_start: 1.5,
              timeline_end: 6.5,
              kind: "speech",
              muted: false,
            } as never,
          ],
        },
      },
    };
    expect(
      selectionToEditingRegion(
        { kind: "clip", id: "c1", trackId: "t1" },
        project,
      ),
    ).toEqual({
      start_sec: 1.5,
      end_sec: 6.5,
      track_id: "t1",
      label: BEING_EDITED_LABEL,
    });

    const withPending = {
      ...project,
      pending_edits: [
        {
          id: "pe1",
          type: "cut",
          timeline_start: 2.5,
          timeline_end: 5.5,
          track_id: "t1",
          reason: null,
          source_start: null,
          source_end: null,
          source_start_timeline: null,
          source_end_timeline: null,
          timeline_spans: [],
        } as never,
      ],
    };
    expect(
      selectionToEditingRegion(
        { kind: "pending", id: "pe1", trackId: "t1" },
        withPending,
      ),
    ).toEqual({
      start_sec: 2.5,
      end_sec: 5.5,
      track_id: "t1",
      label: BEING_EDITED_LABEL,
    });
  });

  it("returns null for non-region selections or missing project", () => {
    const project = minimalProject();
    expect(selectionToEditingRegion(null, project)).toBeNull();
    expect(
      selectionToEditingRegion({ kind: "track", trackId: "t1" }, project),
    ).toBeNull();
    expect(
      selectionToEditingRegion(
        { kind: "chapter", id: "ch1", time: 5 },
        project,
      ),
    ).toBeNull();
    expect(
      selectionToEditingRegion(
        {
          kind: "range",
          target: {
            kind: "exact_range",
            intervals: [{ start: 5, end: 5 }],
            track_ids: [],
            clips: [],
            media_seals: {},
          },
        },
        project,
      ),
    ).toBeNull();
    expect(
      selectionToEditingRegion({ kind: "track", trackId: "t1" }, null),
    ).toBeNull();
  });
});
