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
// Real server states around a host ripple Cut, kept true by tests/test_document_host_delta.py.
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
