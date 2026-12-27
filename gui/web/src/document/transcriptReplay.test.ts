/**
 * The real client on the replies of real commands: after each one the store holds
 * the words a fresh read would (#6503). `tests/test_transcript_replay.py` captured them.
 */
import { readFileSync } from "node:fs";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { loadDocumentState } from "../api/project";
import { useDawStore } from "../state/dawStore";
import {
  applyDocumentSnapshot,
  pendingDocumentRecovery,
} from "./applyDocumentUpdate";
import {
  documentAuthority,
  documentScope,
  resetDocumentAuthority,
} from "./authorityState";
import type { DocumentSnapshot } from "./projectPatch";
import { seatTranscript } from "./seatWords";

vi.mock("../api/project", () => ({ loadDocumentState: vi.fn() }));
vi.mock("./hydrateTranscriptDetail", () => ({
  scheduleTranscriptDetailHydrate: vi.fn(),
}));

type Phases = Record<"full" | "detail" | "shell", DocumentSnapshot>;
const run = JSON.parse(
  readFileSync(
    `${process.cwd()}/../../tests/fixtures/transcript_words/replay.json`,
    "utf8",
  ),
) as {
  start: Phases;
  steps: (Phases & { name: string; reply: DocumentSnapshot })[];
};

const PATH = "/replay/episode.sharecut";
const rows = () => useDawStore.getState().project?.transcript?.utterances;
const fresh = (full: DocumentSnapshot) =>
  (
    seatTranscript(full.project?.transcript).transcript as {
      utterances: unknown[];
    }
  ).utterances;
const complete = () =>
  useDawStore.getState().project?.meta.hydration?.transcript_words !== false;

describe("a replay of real commands", () => {
  beforeEach(() => {
    vi.mocked(loadDocumentState).mockReset();
  });

  it("holds the words of a fresh read after every reply", async () => {
    resetDocumentAuthority(PATH);
    useDawStore
      .getState()
      .hydrate(PATH, structuredClone(run.start.full.project!));
    applyDocumentSnapshot(structuredClone(run.start.full));
    expect(rows()).toEqual(fresh(run.start.full));
    const reloaded: string[] = [];
    let hydrated = 0;
    for (const step of run.steps) {
      vi.mocked(loadDocumentState).mockImplementation(async (_path, phase) =>
        structuredClone(step[phase ?? "shell"]),
      );
      applyDocumentSnapshot(structuredClone(step.reply));
      const recovery = pendingDocumentRecovery(documentScope());
      if (recovery) {
        reloaded.push(step.name);
        await recovery;
      }
      if (!complete()) {
        hydrated++;
        applyDocumentSnapshot(structuredClone(step.detail), {
          hydrationSeq: documentAuthority.seq,
        });
      }
      expect(documentAuthority.phase.kind, step.name).toBe("ready");
      expect(rows(), step.name).toEqual(fresh(step.full));
    }
    expect(reloaded).toEqual([
      "move lane span",
      "word edit after the unsure line moved",
    ]);
    expect(hydrated).toBeGreaterThan(0);
  });

  it("keeps the rows a word edit did not touch", () => {
    resetDocumentAuthority(PATH);
    useDawStore
      .getState()
      .hydrate(PATH, structuredClone(run.start.full.project!));
    applyDocumentSnapshot(structuredClone(run.start.full));
    const before = rows()!;
    const edit = run.steps[0]!;
    expect(edit.name).toBe("word edit");
    applyDocumentSnapshot(structuredClone(edit.reply));
    const kept = rows()!.filter((row) => before.includes(row));
    expect(kept.map((row) => row.track_id)).toEqual(["guest"]);
  });
});
