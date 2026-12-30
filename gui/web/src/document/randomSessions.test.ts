/**
 * Seeded random host sessions (`tests/document_sessions.py`): after every command
 * a page fed only by the replies equals a page loaded at that moment. Pages open
 * at the start and later on, so they can hold different views of one state.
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

type Reads = {
  full: DocumentSnapshot;
  shell?: DocumentSnapshot;
  detail?: DocumentSnapshot;
};
type Session = {
  start: Reads;
  /** `joined`: a page opens after this step, from `shell` when it is there. */
  steps: (Omit<Reads, "full"> & {
    /** Absent inside a long stack of one command: that state is not compared. */
    full?: DocumentSnapshot;
    name: string;
    reply: DocumentSnapshot;
    joined?: boolean;
  })[];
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

/**
 * What a small command's delta leaves out although the command can change it,
 * by the delta's projection. The next delta of the whole view must catch it up.
 */
const LAGS: Record<string, string[]> = {
  comments: [],
  tracks: [],
  clips: ["applied_edits"],
  fx: [],
  envelopes: [],
  mix: ["pending_edits", "transcript"],
};

type Page = {
  seed: string;
  from: number;
  reads: "answered" | "never answered";
};

describe("a host page fed only by command replies", () => {
  const pages = Object.entries(sessions)
    .flatMap(
      ([seed, { steps }]) =>
        [-1, ...steps.flatMap((step, at) => (step.joined ? [at] : []))].flatMap(
          (from): Page[] =>
            from >= 0 && !steps[from]!.shell
              ? [{ seed, from, reads: "answered" }]
              : [
                  { seed, from, reads: "answered" },
                  { seed, from, reads: "never answered" },
                ],
        ),
      // A page that reloads needs the state of that moment, so only a page that
      // never has to is replayed where some states were not recorded.
    )
    .filter(
      ({ seed, reads }) =>
        reads === "answered" ||
        sessions[seed]!.steps.every((step) => step.full),
    );
  it.each(pages)(
    "session $seed equals a fresh load, opened after step $from, its detail reads $reads",
    async ({ seed, from, reads }) => {
      const { start, steps } = sessions[seed]!;
      const fresh = steps.map((step) => step.full && loaded(step.full));
      let now = (from < 0 ? start : steps[from]!) as Reads;
      const read = vi.mocked(loadDocumentState).mockReset();
      read.mockImplementation(async (_path, phase) =>
        phase === "full" || reads === "answered"
          ? structuredClone(now[phase as keyof Reads]!)
          : new Promise<never>(() => {}),
      );
      open(`/tmp/${seed}.json`, now.shell ?? now.full);
      await settle();
      let token = now.full!.state_token;
      let lagging: string[] = [];
      for (const [index, step] of steps.entries()) {
        if (index <= from) continue;
        const label = `step ${index} ${step.name}`;
        const delta = step.reply.delta as
          | { base_token: string; projection: string }
          | undefined;
        const chained = !delta || delta.base_token === token;
        token = step.reply.state_token ?? step.full?.state_token;
        if (step.full) now = step as Reads;
        applyDocumentSnapshot(structuredClone(step.reply));
        const reload = pendingDocumentRecovery(documentScope());
        if (reads === "answered")
          expect(reload === null, label).toBe(chained && !step.reply.resync);
        await reload;
        await settle();
        if (!step.full) continue;
        const got = page();
        const hydration = (got.meta as { hydration: object }).hydration;
        const [mine, theirs]: [
          Record<string, unknown>,
          Record<string, unknown>,
        ] =
          reads === "answered" || !Object.values(hydration).includes(false)
            ? [{ ...got }, { ...fresh[index]! }]
            : [withoutWords(got), withoutWords(fresh[index]!)];
        lagging = LAGS[delta?.projection ?? "shell"]?.concat(lagging) ?? [];
        for (const root of lagging) delete mine[root];
        for (const root of lagging) delete theirs[root];
        expect(mine, label).toEqual(theirs);
      }
    },
  );
});
