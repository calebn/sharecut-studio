import { describe, expect, it } from "vitest";
import { minimalProject, sampleTrack } from "../test/fixtures";
import {
  HISTORY_ROOT_ID,
  type HistoryEntryId,
  type HistoryGroup,
} from "../types/project";
import {
  historyHereIndex,
  historyStep,
  historyStepContext,
  undoStepLabel,
} from "./historyStepLabel";

const ctx = historyStepContext(
  minimalProject({
    tracks: [
      sampleTrack({ id: "ref", label: "Reference" }),
      sampleTrack({ id: "host", label: "Host" }),
    ],
  }),
);

const step = (g: Partial<HistoryGroup>) =>
  historyStep({ kind: "mutation", ...g }, ctx);

describe("historyStep", () => {
  it.each(["refine", "align"])(
    "shows the server's plain title for a %s sign-off",
    (gate) => {
      expect(
        step({
          operation: "stamp_review_gate",
          params: { gate, status: "waived" },
          title: "Skipped the check",
        }).label,
      ).toBe("Skipped the check");
    },
  );

  it.each([
    ["stamp_review_gate", "Changed a review check"],
    ["episode_setup", "Changed a review check"],
    ["run_review_state", "Updated the review checks"],
  ])("never shows the raw name of %s", (operation, label) => {
    expect(step({ operation }).label).toBe(label);
  });

  it.each([
    [
      { operation: "set_track_mute", params: { track_id: "ref", muted: true } },
      "Muted track Reference",
    ],
    [
      {
        operation: "set_track_mute",
        params: { track_id: "ref", muted: true, track_ids: ["ref", "b", "c"] },
      },
      "Muted 3 tracks",
    ],
    [
      {
        operation: "set_track_mute",
        params: { track_id: "ref", muted: false },
      },
      "Unmuted track Reference",
    ],
    [
      {
        operation: "set_track_volume",
        params: { track_id: "host", fader_db: -3.5 },
      },
      "Set Host level to −3.5 dB",
    ],
    [
      {
        operation: "set_track_volume",
        params: { track_id: "host", fader_db: -3 },
      },
      "Set Host level to −3 dB",
    ],
    [
      {
        operation: "set_track_volume",
        params: { track_id: "host", fader_db: 2 },
      },
      "Set Host level to 2 dB",
    ],
    [{ operation: "add_track", params: { track_id: "gone" } }, "Added a track"],
    [
      { operation: "add_empty_track", params: { track_id: "host" } },
      "Added track Host",
    ],
    [
      { operation: "remove_track", params: { track_id: "host" } },
      "Removed track Host",
    ],
    [
      {
        operation: "restore_history",
        params: { to_title: 'snapshot "Before the cuts"' },
      },
      'Went back to snapshot "Before the cuts"',
    ],
    [
      { operation: "restore_history", params: {} },
      "Went back to an earlier point",
    ],
    [
      {
        operation: "edit_selected_range",
        params: { action: "cut", excerpt: "uncle said" },
      },
      'Cut "uncle said"',
    ],
    [
      {
        operation: "edit_selected_range",
        params: { action: "mute", excerpt: "um" },
      },
      'Muted "um"',
    ],
    [
      {
        operation: "edit_selected_range",
        params: { action: "cut", timeline_start: 62.2, timeline_end: 65 },
      },
      "Cut 1:02–1:05",
    ],
    [{ operation: "edit_selected_range", params: { action: "cut" } }, "Cut"],
    [{ kind: "snapshot", label: "initial" }, "Started the episode"],
    [
      {
        operation: "record_land",
        title: "Added Session 2",
        params: { session_number: 2 },
      },
      "Added Session 2",
    ],
  ] satisfies [Partial<HistoryGroup>, string][])(
    "reads %j as %s",
    (g, label) => {
      expect(step(g)).toEqual({ label, hidden: false });
    },
  );

  it("hides the render of the mix", () => {
    expect(step({ operation: "render_preview" }).hidden).toBe(true);
    expect(step({ label: "after render preview" }).hidden).toBe(true);
  });

  it("falls back to sentence case and never shows the engine's words", () => {
    expect(step({ operation: "pipeline:align_tracks" }).label).toBe(
      "Align tracks",
    );
    expect(step({ label: "before shorten_word_gaps" }).label).toBe(
      "Shortened pauses",
    );
    expect(step({ title: "pipeline: x" }).label).toBe("Changed the episode");
    for (const label of [
      step({ operation: "pipeline:denoise_all", title: "pipeline: denoise" }),
      step({ label: "after pipeline:normalize" }),
    ]) {
      expect(label.label).not.toMatch(/pipeline|_|before|after/i);
    }
  });

  it("says a track, never its id, for a track the project no longer has", () => {
    expect(
      step({
        operation: "set_track_mute",
        params: { track_id: "trk_3f9a", muted: true },
      }).label,
    ).toBe("Muted a track");
    expect(
      step({ operation: "remove_track", params: { track_id: "trk_3f9a" } })
        .label,
    ).not.toContain("trk_3f9a");
  });

  it("names a removed track by the name the server stored", () => {
    expect(
      step({
        operation: "remove_track",
        params: { track_id: "trk_3f9a", track_label: "Guest" },
      }).label,
    ).toBe("Removed track Guest");
  });

  it("reads a proposed range edit as a suggestion", () => {
    expect(
      step({
        operation: "edit_selected_range",
        params: {
          action: "cut",
          propose: true,
          timeline_start: 5,
          timeline_end: 10,
        },
      }).label,
    ).toMatch(/^Suggested cut /);
  });

  it("says how many ranges a multi-interval cut had", () => {
    expect(
      step({
        operation: "edit_selected_range",
        params: { action: "cut", interval_count: 3 },
      }).label,
    ).toBe("Cut 3 ranges");
  });

  it("keeps quotes in an excerpt from nesting", () => {
    expect(
      step({
        operation: "edit_selected_range",
        params: { action: "cut", excerpt: 'say "hi"' },
      }).label,
    ).toBe(`Cut "say 'hi'"`);
  });

  it("names the apply word list step in the past tense", () => {
    expect(step({ operation: "apply_word_list" }).label).toBe(
      "Applied the word list",
    );
  });

  it("uses plain words for the operations the app itself makes", () => {
    for (const operation of [
      "roll_clip_join",
      "set_track_meta",
      "ripple_delete_text",
      "precorrect_transcript",
      "strip_silence",
      "set_clip_join_mode",
    ]) {
      const label = step({ operation }).label;
      expect(label).not.toMatch(/_|join mode|meta|precorrect|ripple/i);
    }
  });
});

describe("where the project is", () => {
  const groups: HistoryGroup[] = [
    { kind: "snapshot", label: "initial", id: "e0", index: 0 },
    {
      kind: "mutation",
      operation: "set_track_mute",
      params: { track_id: "ref", muted: true },
      before_id: "e0",
      after_id: "e2",
      before_index: 0,
      after_index: 2,
    },
    {
      kind: "mutation",
      operation: "render_preview",
      before_id: "e2",
      after_id: "e3",
      before_index: 2,
      after_index: 3,
    },
  ];
  const project = (head: string) =>
    minimalProject({
      tracks: [sampleTrack({ id: "ref", label: "Reference" })],
      history: {
        cursor: 0,
        head_id: head as HistoryEntryId,
        can_undo: true,
        can_redo: false,
        groups,
        entries: [0, 2, 3].map((index) => ({
          id: `e${index}` as HistoryEntryId,
          index,
          label: "",
          current: false,
        })),
      },
    });

  it("points at the newest step still done, skipping the render", () => {
    const p = project("e3");
    expect(historyHereIndex(p.history, historyStepContext(p))).toBe(1);
    expect(undoStepLabel(p)).toBe("Muted track Reference");
  });

  it("passes over a run's own sign-off step, as Undo does", () => {
    const p = project("e3");
    p.history.groups = [
      ...groups.slice(0, 2),
      { ...groups[2]!, operation: "run_review_state" },
    ];
    expect(historyHereIndex(p.history, historyStepContext(p))).toBe(1);
    expect(undoStepLabel(p)).toBe("Muted track Reference");
  });

  it("points at nothing before the first step, and Undo names nothing", () => {
    const p = project(HISTORY_ROOT_ID);
    expect(historyHereIndex(p.history, historyStepContext(p))).toBeNull();
    expect(undoStepLabel(p)).toBeUndefined();
  });

  it("does not name the first step as something to undo", () => {
    expect(undoStepLabel(project("e0"))).toBeUndefined();
  });
});

describe("keep_export_facts history step", () => {
  it("isn't a step to go back to, like an updated mix", () => {
    const group = {
      operation: "keep_export_facts",
      label: "before minting the episode id",
    };
    expect(step(group)).toEqual({
      label: "Saved the export's details",
      hidden: true,
    });
  });
});

describe("set_deliver_skip history step", () => {
  it.each([
    [
      {
        operation: "set_deliver_skip",
        params: { output: "chapters", skip: true },
      },
      "Skipped Chapters",
    ],
    [
      {
        operation: "set_deliver_skip",
        params: { output: "feed", skip: false },
      },
      "Included Show notes and feed",
    ],
  ])("formats %o as %s", (group, expected) => {
    expect(step(group)).toEqual({ label: expected, hidden: false });
  });
});

describe("transcript settings history steps", () => {
  it.each([
    ["set_transcript_vocabulary", "Changed names and terms"],
    ["set_transcript_context", "Changed transcript settings"],
    ["add_glossary_entry", "Added to the word list"],
    ["remove_glossary_entry", "Removed from the word list"],
    ["set_expected_speaker_count", "Set the speaker count"],
  ])("names %s", (operation, label) => {
    expect(step({ operation })).toEqual({ label, hidden: false });
  });
});
