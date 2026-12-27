import { readFileSync } from "node:fs";
import { describe, expect, it } from "vitest";
import { first } from "../test/at";
import { minimalProject } from "../test/fixtures";
import { programShot, programView } from "../test/programFixtures";
import type { ProjectView } from "../types/project";
import {
  applyProjectionDelta,
  type ProjectionDelta,
  parseProjectionDelta,
  type Root,
} from "./projectionDelta";
import {
  applyWordsOp,
  type HeldFacts,
  seatTranscript,
  seatWords,
} from "./seatWords";
import { transcriptRowHeader } from "./transcriptRowHeader";

type Equal<A, B> =
  (<T>() => T extends A ? 1 : 2) extends <T>() => T extends B ? 1 : 2
    ? true
    : false;
const rootsMatchProjectView: Equal<
  Root,
  Exclude<keyof ProjectView, "review_picture">
> = true;

function vector(name: string): {
  before: ProjectView;
  after: ProjectView;
  delta: unknown;
  facts: HeldFacts;
} {
  const value = JSON.parse(
    readFileSync(
      `${process.cwd()}/../../tests/fixtures/document_delta/${name}.json`,
      "utf8",
    ),
  );
  const before = seatTranscript(value.before.transcript);
  const seated = (view: ProjectView, transcript: unknown) =>
    minimalProject({
      ...view,
      ...(transcript
        ? { transcript: transcript as ProjectView["transcript"] }
        : {}),
    });
  return {
    before: seated(value.before, before.transcript),
    after: seated(
      value.after,
      seatTranscript(value.after.transcript).transcript,
    ),
    delta: value.delta,
    facts: before.facts ?? new Map(),
  };
}

/** The delta as the client applies it: rows without words, then the words op. */
function applyDelta(
  before: ProjectView,
  delta: ProjectionDelta,
  facts: HeldFacts,
): ProjectView {
  if (!delta.words || !before.transcript)
    return applyProjectionDelta(before, delta);
  const bare = {
    ...before,
    transcript: {
      ...before.transcript,
      utterances: before.transcript.utterances.map(transcriptRowHeader),
    },
  } as ProjectView;
  const next = applyProjectionDelta(bare, delta);
  const words = applyWordsOp(facts, delta.words);
  return {
    ...next,
    transcript: {
      ...next.transcript!,
      utterances: seatWords(next.transcript!.utterances, words),
    },
  };
}
describe("closed projection deltas", () => {
  for (const name of ["small-move", "small-word", "small-regroup", "small-pin"])
    it(`reconstructs the real ${name} projection without mutating its predecessor`, () => {
      const { before, after, delta, facts } = vector(name);
      const saved = structuredClone(before);
      const parsed = parseProjectionDelta(delta);
      const result = applyDelta(before, parsed, facts);
      expect(result).toEqual(after);
      expect(before).toEqual(saved);
      if (name === "small-move") {
        const resultHost = result.clips.tracks.host;
        const beforeHost = before.clips.tracks.host;
        if (!resultHost || !beforeHost) throw new Error("Missing host clips");
        expect(resultHost.find((row) => row.id === "c5")).toBe(
          beforeHost.find((row) => row.id === "c5"),
        );
        expect(result.effects_by_track).toBe(before.effects_by_track);
      }
    });
  it("rejects unknown sections, dangerous keys, excessive work and invalid spans atomically", () => {
    const { before, delta } = vector("small-word");
    const bad = [
      {
        base_seq: 0,
        projection: "shell",
        audience: "host",
        operations: [{ type: "remove", section: "whatever", parent: null }],
      },
      JSON.parse(
        '{"base_seq":0,"projection":"shell","operations":[],"__proto__":{}}',
      ),
      { base_seq: -1, projection: "shell", audience: "host", operations: [] },
      {
        base_seq: 0,
        projection: "shell",
        audience: "host",
        operations: Array.from({ length: 4097 }, () => ({
          type: "remove",
          section: "comments",
          parent: null,
        })),
      },
    ];
    for (const value of bad)
      expect(() =>
        parseProjectionDelta({
          base_token: "a".repeat(64),
          audience: "host",
          ...value,
        }),
      ).toThrow();
    const parsed = parseProjectionDelta(delta);
    const rows = parsed.operations.find(
      (op) => op.type === "rows" && op.section === "utterances",
    );
    if (!rows || rows.type !== "rows") throw new Error("missing word edit");
    rows.before_count++;
    const saved = structuredClone(before);
    expect(() => applyProjectionDelta(before, parsed)).toThrow();
    expect(before).toEqual(saved);
  });
  it("requires the word facts its words op splices", () => {
    const { before, delta } = vector("small-word");
    const saved = structuredClone(before);
    expect(() =>
      applyDelta(before, parseProjectionDelta(delta), new Map()),
    ).toThrow(/unknown base_rev/);
    expect(before).toEqual(saved);
  });
  it("refuses words on a wire row and two words ops", () => {
    const header = {
      base_seq: 0,
      base_token: "a".repeat(64),
      projection: "detail",
      audience: "host",
    };
    const op = {
      type: "words",
      section: "words",
      parent: null,
      runs: [],
      recordings: [],
    };
    const replaced = {
      type: "replace",
      section: "utterances",
      parent: null,
      value: [{ track_id: "host", words: [] }],
    };
    expect(() =>
      parseProjectionDelta({ ...header, operations: [replaced] }),
    ).toThrow();
    expect(() =>
      parseProjectionDelta({ ...header, operations: [op, op] }),
    ).toThrow();
    expect(parseProjectionDelta({ ...header, operations: [op] }).words).toEqual(
      op,
    );
  });
  it("rejects duplicate section edits and bounded predecessor expansion atomically", () => {
    const header = {
      base_seq: 0,
      base_token: "a".repeat(64),
      projection: "detail",
      audience: "host",
    };
    const remove = { type: "remove", section: "utterances", parent: null };
    expect(() =>
      parseProjectionDelta({ ...header, operations: [remove, remove] }),
    ).toThrow();
    const { before } = vector("small-word");
    const utterances = before.transcript?.utterances;
    if (!utterances) throw new Error("Missing utterances");
    const utterance = first(utterances);
    utterance.text = "x".repeat(100_000);
    const saved = structuredClone(before);
    const parsed = parseProjectionDelta({
      ...header,
      operations: [
        {
          type: "rows",
          section: "utterances",
          parent: null,
          before_count: before.transcript!.utterances.length,
          row_encoding: "predecessor-spans",
          splices: [
            {
              index: 0,
              delete: 0,
              insert: Array.from({ length: 100 }, () => ({
                header: {},
                text: { row: 0, index: 0, count: 1 },
              })),
            },
          ],
          updates: [],
        },
      ],
    });
    expect(() => applyProjectionDelta(before, parsed)).toThrow();
    expect(before).toEqual(saved);
  });
  it("keeps the delta roots equal to the ProjectView fields", () => {
    expect(rootsMatchProjectView).toBe(true);
  });
  it("accepts the program projection and refuses an unknown one", () => {
    const header = {
      base_seq: 0,
      base_token: "a".repeat(64),
      audience: "host",
      operations: [],
    };
    expect(
      parseProjectionDelta({ ...header, projection: "program" }).projection,
    ).toBe("program");
    expect(() =>
      parseProjectionDelta({ ...header, projection: "programs" }),
    ).toThrow();
  });
  it("replaces video with null, removes its shots and keeps a later pin delta valid", () => {
    const shots = [programShot("s1", 0, 3, "camA")];
    const before = minimalProject({ video: programView({ shots }) });
    const header = {
      base_seq: 0,
      base_token: "a".repeat(64),
      audience: "host",
      projection: "shell",
    };
    const removed = applyProjectionDelta(
      before,
      parseProjectionDelta({
        ...header,
        operations: [
          { type: "replace", section: "video", parent: null, value: null },
          { type: "remove", section: "program_shots", parent: null },
        ],
      }),
    );
    expect(removed.video).toBeNull();
    const { video: _video, ...bare } = before;
    const { shots: _shots, ...headOnly } = programView();
    const added = applyProjectionDelta(
      minimalProject(bare),
      parseProjectionDelta({
        ...header,
        operations: [
          {
            type: "replace",
            section: "video",
            parent: null,
            value: headOnly,
          },
          {
            type: "replace",
            section: "program_shots",
            parent: null,
            value: shots,
          },
        ],
      }),
    );
    expect(added.video?.shots).toEqual(shots);
  });
});
