/**
 * Seeded random host sessions (`tests/document_sessions.py`): after every command
 * a page fed only by the replies equals a page loaded at that moment.
 * `SESSIONS=<file>` replays another recording.
 */
import { readFileSync } from "node:fs";
import { resolve } from "node:path";
import { describe, expect, it, vi } from "vitest";
import { loadDocumentState } from "../api/project";
import { useDawStore } from "../state/dawStore";
import { minimalProject } from "../test/fixtures";
import {
  applyDocumentSnapshot,
  pendingDocumentRecovery,
} from "./applyDocumentUpdate";
import { documentScope, resetDocumentAuthority } from "./authorityState";
import { resetDocumentSeqForTests } from "./cursor";
import type { DocumentSnapshot } from "./projectPatch";

vi.mock("../api/project", () => ({ loadDocumentState: vi.fn() }));

type Reads = { full: DocumentSnapshot; detail?: DocumentSnapshot };
type Session = {
  start: Reads & { shell: DocumentSnapshot };
  steps: (Reads & { name: string; reply: DocumentSnapshot })[];
};
const sessions = JSON.parse(
  readFileSync(
    process.env.SESSIONS ??
      resolve(
        process.cwd(),
        "../../tests/fixtures/document_delta/random_sessions.json",
      ),
    "utf8",
  ),
) as Record<string, Session>;

const settle = () => new Promise((done) => setTimeout(done));
const page = () =>
  JSON.parse(JSON.stringify(useDawStore.getState().project)) as Record<
    string,
    unknown
  >;

function open(path: string, ...snapshots: DocumentSnapshot[]) {
  resetDocumentSeqForTests();
  resetDocumentAuthority(path);
  useDawStore.getState().hydrate(path, minimalProject());
  for (const snapshot of snapshots)
    applyDocumentSnapshot(structuredClone(snapshot));
}

function loaded(full: DocumentSnapshot) {
  open("/tmp/loaded.json", full);
  return page();
}

/** What a page whose detail read has not landed cannot know yet. */
function withoutWords(project: Record<string, unknown>) {
  const { meta, history, ...rest } = project as {
    meta: Record<string, unknown>;
    history: Record<string, unknown>;
    transcript: { utterances: Record<string, unknown>[] } | null;
  };
  return {
    ...rest,
    meta: { ...meta, hydration: null },
    history: { ...history, groups: null, entries: null, snapshots: null },
    transcript: rest.transcript && {
      ...rest.transcript,
      utterances: rest.transcript.utterances.map(
        ({ words: _words, ...row }) => row,
      ),
    },
  };
}

describe("a host page fed only by command replies", () => {
  const cases = Object.keys(sessions).flatMap((seed) => [
    [seed, "answered"] as const,
    [seed, "never answered"] as const,
  ]);
  it.each(cases)(
    "session %s equals a fresh load, its detail reads %s",
    async (seed, reads) => {
      const { start, steps } = sessions[seed]!;
      const fresh = steps.map((step) => loaded(step.full));
      let now: Reads = start;
      const read = vi.mocked(loadDocumentState).mockReset();
      read.mockImplementation(async (_path, phase) =>
        phase === "full" || reads === "answered"
          ? structuredClone(now[phase as keyof Reads]!)
          : new Promise<never>(() => {}),
      );
      open(`/tmp/${seed}.json`, start.shell);
      await settle();
      let token = start.full.state_token;
      for (const [index, step] of steps.entries()) {
        const label = `step ${index} ${step.name}`;
        const delta = step.reply.delta as { base_token: string } | undefined;
        const chained = !delta || delta.base_token === token;
        token = step.reply.state_token;
        now = step;
        applyDocumentSnapshot(structuredClone(step.reply));
        const reload = pendingDocumentRecovery(documentScope());
        if (reads === "answered") expect(reload === null, label).toBe(chained);
        await reload;
        await settle();
        const got = page();
        const hydration = (got.meta as { hydration: object }).hydration;
        const [mine, theirs] =
          reads === "answered" || !Object.values(hydration).includes(false)
            ? [got, fresh[index]!]
            : [withoutWords(got), withoutWords(fresh[index]!)];
        expect(mine, label).toEqual(theirs);
      }
    },
  );
});
