import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it, vi } from "vitest";
import { loadDocumentState } from "../api/project";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import { applyDocumentSnapshot } from "./applyDocumentUpdate";
import { resetDocumentAuthority } from "./authorityState";
import { resetDocumentSeqForTests } from "./cursor";
import type { DocumentSnapshot } from "./projectPatch";

vi.mock("../api/project", () => ({ loadDocumentState: vi.fn() }));

type Recorded = Record<
  "before" | "reply" | "after",
  DocumentSnapshot & Record<string, unknown>
>;
const cases = JSON.parse(
  readFileSync(
    resolve(
      process.cwd(),
      "../../tests/fixtures/document_delta/host_cuts.json",
    ),
    "utf8",
  ),
) as Record<string, Recorded>;

function open(path: string, ...snapshots: DocumentSnapshot[]) {
  resetDocumentSeqForTests();
  resetDocumentAuthority(path);
  useDawStore.getState().hydrate(path, minimalProject());
  for (const snapshot of snapshots)
    applyDocumentSnapshot(structuredClone(snapshot));
  return JSON.parse(JSON.stringify(useDawStore.getState().project));
}

describe("a host Cut applied from its delta", () => {
  it.each(Object.keys(cases))("%s equals a reload", (name) => {
    vi.mocked(loadDocumentState).mockClear();
    const { before, reply, after } = cases[name]!;
    const applied = open(`/tmp/${name}.json`, before, reply);
    expect(loadDocumentState).not.toHaveBeenCalled();
    expect(applied).toEqual(open(`/tmp/${name}.fresh.json`, after));
  });

  it("leaves history rows alone on a page that holds none", () => {
    vi.mocked(loadDocumentState).mockClear();
    const { before, reply } = cases.early!;
    const project = before.project!;
    const bare = {
      ...before,
      history: undefined,
      project: {
        ...project,
        history: { ...project.history!, groups: [], entries: [] },
        meta: {
          ...project.meta!,
          hydration: { transcript_words: true, history_groups: false },
        },
      },
    } as DocumentSnapshot;
    const applied = open("/tmp/bare.json", bare, reply);
    expect(loadDocumentState).not.toHaveBeenCalled();
    expect(applied.history.entries).toEqual([]);
    expect(applied.history.cursor).toBeGreaterThan(0);
  });
});

const sessions = JSON.parse(
  readFileSync(
    resolve(
      process.cwd(),
      "../../tests/fixtures/document_delta/host_sessions.json",
    ),
    "utf8",
  ),
) as Record<
  "cut_undo_cut" | "cut_cut_correct_cut",
  {
    before: DocumentSnapshot;
    replies: DocumentSnapshot[];
    after: DocumentSnapshot;
  }
>;

describe("host commands applied one after another", () => {
  it.each(Object.keys(sessions) as (keyof typeof sessions)[])(
    "%s needs no full load before the detail read lands",
    (name) => {
      vi.mocked(loadDocumentState).mockReset();
      vi.mocked(loadDocumentState).mockReturnValue(new Promise(() => {}));
      const { before, replies, after } = sessions[name];
      const applied = open(`/tmp/${name}.json`, before, ...replies);
      expect(
        vi.mocked(loadDocumentState).mock.calls.map((call) => call[1]),
      ).not.toContain("full");
      const reloaded = open(`/tmp/${name}.fresh.json`, after);
      expect(applied.transcript).toEqual(reloaded.transcript);
      expect(applied.edit_boundaries).toEqual(reloaded.edit_boundaries);
    },
  );
});
