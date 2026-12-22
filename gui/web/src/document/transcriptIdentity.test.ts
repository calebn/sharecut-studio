import { describe, expect, it } from "vitest";
import { useDawStore } from "../state/dawStore";
import { minimalProject, pendingEditView } from "../test/fixtures";
import type {
  CombinedUtterance,
  EditBoundaryView,
  ProjectView,
} from "../types/project";
import { applyDocumentSnapshot } from "./applyDocumentUpdate";
import { documentAuthority } from "./authorityState";
import { resetDocumentSeqForTests } from "./cursor";
import { projectFromDocumentSnapshot } from "./projectPatch";
import { reuseUnchanged } from "./reuseUnchanged";

const row = (index: number, extra: Partial<CombinedUtterance> = {}) => ({
  track_id: "host",
  source_id: null,
  speaker: "Host",
  start: index,
  end: index + 1,
  text: `w${index}`,
  timeline_start: index,
  timeline_end: index + 1,
  mappable: true,
  ignored_word_indices: [],
  words: [
    {
      text: `w${index}`,
      word_index: index,
      start: index,
      end: index + 1,
      timeline_start: index,
      timeline_end: index + 1,
      mappable: true,
    },
  ],
  ...extra,
});

const boundary: EditBoundaryView = {
  id: "eb",
  track_id: "host",
  left_clip_id: "l",
  right_clip_id: "r",
  timeline_join_sec: 1,
  cutaway_source_start: 1,
  cutaway_source_end: 2,
  has_cutaway: true,
  cutaway_word_ids: [
    {
      track_id: "host",
      source_id: null,
      word_index: 9,
      text: "gone",
      start: 1,
      end: 2,
    },
  ],
};

const pendingWithEveryNestedField = pendingEditView({
  id: "p",
  track_ids: ["host"],
  timeline_spans: [{ start: 0, end: 1 }],
  unsure_words: [
    {
      track_id: "host",
      source_id: null,
      word_index: 0,
      text: "w0",
      confidence: 0.4,
    },
  ],
  join_risk: { verdict: "fail" },
  exact_range: {
    kind: "exact_range",
    intervals: [{ start: 0, end: 1 }],
    track_ids: ["host"],
    clips: [],
    media_seals: {},
  },
});

const full = (rows: CombinedUtterance[] = [row(0), row(1)]): ProjectView =>
  minimalProject({
    transcript: { utterances: rows },
    pending_edits: [pendingWithEveryNestedField],
    edit_boundaries: [boundary],
    meta: {
      name: "Test",
      workspace_dir: "/tmp",
      hydration: { transcript_words: true, history_groups: true },
    },
  });

function shellOf(project: ProjectView): ProjectView {
  const shell = structuredClone(project);
  for (const utterance of shell.transcript?.utterances ?? [])
    delete utterance.words;
  shell.meta.hydration = { transcript_words: false, history_groups: false };
  return shell;
}

const rowsOf = (project: ProjectView | null | undefined) =>
  project?.transcript?.utterances;

describe("transcript rows under a shell", () => {
  it("keeps the rows and their array when nothing changed", () => {
    const prev = full();
    const next = projectFromDocumentSnapshot(prev, { project: shellOf(prev) });
    expect(rowsOf(next)).toBe(rowsOf(prev));
    expect(next?.meta.hydration?.transcript_words).toBe(true);
  });

  it.each([
    ["speaker", { speaker: "Renamed" }],
    ["confidence", { low_confidence: true } as never],
    ["mappable", { mappable: false }],
    ["timeline_end", { timeline_end: 1.5 }],
  ])("replaces only the row whose %s changed", (_name, change) => {
    const prev = full();
    const shell = shellOf(prev);
    Object.assign(rowsOf(shell)![0]!, change);
    const next = projectFromDocumentSnapshot(prev, { project: shell });
    expect(rowsOf(next)?.[0]).not.toBe(rowsOf(prev)?.[0]);
    expect(rowsOf(next)?.[0]).toMatchObject(change);
    expect(rowsOf(next)?.[1]).toBe(rowsOf(prev)?.[1]);
  });

  it("gives a new array for the same rows in another order", () => {
    const prev = full();
    const shell = shellOf(prev);
    rowsOf(shell)?.reverse();
    const next = projectFromDocumentSnapshot(prev, { project: shell });
    expect(rowsOf(next)).not.toBe(rowsOf(prev));
    expect(rowsOf(next)?.[0]).toBe(rowsOf(prev)?.[1]);
  });

  it("still fills in a word's missing mappable from its row", () => {
    const bare = row(0);
    delete (bare.words[0] as { mappable?: boolean }).mappable;
    const prev = full([bare]);
    const next = projectFromDocumentSnapshot(prev, { project: shellOf(prev) });
    expect(rowsOf(next)?.[0]?.words?.[0]?.mappable).toBe(true);
  });
});

describe("suggestions and boundaries", () => {
  it("keeps equal freshly parsed ones", () => {
    const prev = full();
    const out = reuseUnchanged(prev, structuredClone(prev));
    expect(out.pending_edits).toBe(prev.pending_edits);
    expect(out.edit_boundaries).toBe(prev.edit_boundaries);
  });

  it.each([
    ["unsure_words", []],
    ["join_risk", null],
    ["exact_range", null],
  ])("does not keep a suggestion whose %s changed", (key, value) => {
    const prev = full();
    const next = structuredClone(prev);
    Object.assign(next.pending_edits[0]!, { [key]: value });
    expect(reuseUnchanged(prev, next).pending_edits[0]).toBe(
      next.pending_edits[0],
    );
  });

  it("does not keep a boundary whose words changed", () => {
    const prev = full();
    const next = structuredClone(prev);
    next.edit_boundaries![0]!.cutaway_word_ids = [];
    expect(reuseUnchanged(prev, next).edit_boundaries).toEqual(
      next.edit_boundaries,
    );
  });

  it("does not add boundaries a project never had", () => {
    const prev = full();
    const next = structuredClone(prev);
    delete next.edit_boundaries;
    expect(reuseUnchanged(prev, next)).not.toHaveProperty("edit_boundaries");
  });
});

describe("the same seq applied twice", () => {
  const token = "a".repeat(64);
  const start = (project: ProjectView) => {
    resetDocumentSeqForTests();
    useDawStore.getState().hydrate("/tmp/identity.json", minimalProject());
    applyDocumentSnapshot({ server_seq: 1, state_token: token, project });
    return useDawStore.getState().project;
  };

  it("keeps every input of the Script model and the badge", () => {
    const first = start(full());
    applyDocumentSnapshot({
      server_seq: 1,
      state_token: token,
      project: shellOf(full()),
      file: { mtime_ns: 42, size: 7 },
    });
    const second = useDawStore.getState().project;
    expect(rowsOf(second)).toBe(rowsOf(first));
    expect(second?.pending_edits).toBe(first?.pending_edits);
    expect(second?.edit_boundaries).toBe(first?.edit_boundaries);
    expect(documentAuthority.file).toMatchObject({ mtime_ns: 42, size: 7 });
  });

  it("still takes the words a full state brings at the shell's seq and token", () => {
    const shell = start(shellOf(full()));
    expect(rowsOf(shell)?.[0]?.words).toBeUndefined();
    applyDocumentSnapshot({
      server_seq: 1,
      state_token: token,
      project: full(),
    });
    expect(rowsOf(useDawStore.getState().project)?.[0]?.words).toHaveLength(1);
  });
});
