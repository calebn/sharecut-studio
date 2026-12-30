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

  it("isolates special-character and 'null' track keys from null parent and forbids prototype pollution", () => {
    const specialTracks = ["null", "a:b\0c", '["clips","t0"]', "__proto__"];
    const makeClip = (
      id: string,
      track_id: string,
      timeline_start: number,
    ) => ({
      id,
      track_id,
      source_id: null,
      source_start: 0,
      source_end: 5,
      timeline_start,
      timeline_end: timeline_start + 5,
      fade_in_ms: 0,
      fade_out_ms: 0,
      join_in_mode: "cut",
      source_duration_sec: 10,
      recording_key: null,
    });
    const before = minimalProject({
      clips: {
        clip_count: specialTracks.length,
        tracks: Object.fromEntries(
          specialTracks.map((tr) => [tr, [makeClip(`c-${tr}`, tr, 0)]]),
        ),
      },
      effects_by_track: Object.fromEntries(
        specialTracks.map((tr) => [
          tr,
          [{ effect: "eq", params: { id: `fx-${tr}` } }],
        ]),
      ),
    });
    const header = {
      base_seq: 1,
      base_token: "b".repeat(64),
      audience: "host",
      projection: "detail",
    };
    const delta = parseProjectionDelta({
      ...header,
      operations: [
        {
          type: "rows",
          section: "clip_rows",
          parent: "null",
          before_count: 1,
          splices: [],
          updates: [{ index: 0, set: { timeline_start: 2.5 }, unset: [] }],
        },
        {
          type: "rows",
          section: "effect_rows",
          parent: "a:b\0c",
          before_count: 1,
          splices: [],
          updates: [{ index: 0, set: { enabled: false }, unset: [] }],
        },
        {
          type: "replace",
          section: "clip_rows",
          parent: "__proto__",
          value: [{ id: "safe", timeline_start: 1 }],
        },
      ],
    });
    const after = applyProjectionDelta(before, delta);
    expect(after.clips.tracks.null?.[0]?.timeline_start).toBe(2.5);
    expect(after.effects_by_track["a:b\0c"]).toEqual([
      { effect: "eq", params: { id: "fx-a:b\0c" }, enabled: false },
    ]);
    expect(Object.hasOwn(after.clips.tracks, "__proto__")).toBe(true);
    expect(({} as { polluted?: unknown }).polluted).toBeUndefined();
    expect(() =>
      parseProjectionDelta({
        ...header,
        operations: [{ type: "remove", section: "clip_rows", parent: null }],
      }),
    ).toThrow();
    expect(() =>
      parseProjectionDelta({
        ...header,
        operations: [{ type: "remove", section: "comments", parent: "null" }],
      }),
    ).toThrow();
    expect(() =>
      parseProjectionDelta({
        ...header,
        operations: [
          { type: "remove", section: "clip_rows", parent: "null" },
          { type: "remove", section: "clip_rows", parent: "null" },
        ],
      }),
    ).toThrow();
  });

  it("handles ASCII and surrogate-pair emoji code-point slicing in textSpan and update.text", () => {
    const before = minimalProject({
      transcript: {
        utterances: [
          {
            track_id: "host",
            speaker: "Host",
            start: 0,
            end: 2,
            text: "hi 🦊 café 👨‍👩‍👧‍👦 end",
            words: [],
          },
          {
            track_id: "host",
            speaker: "Host",
            start: 2,
            end: 4,
            text: "plain ascii utterance",
            words: [],
          },
        ],
      },
    });
    const header = {
      base_seq: 2,
      base_token: "c".repeat(64),
      audience: "host",
      projection: "detail",
    };
    const delta = parseProjectionDelta({
      ...header,
      operations: [
        {
          type: "rows",
          section: "utterances",
          parent: null,
          before_count: 2,
          row_encoding: "predecessor-spans",
          splices: [
            {
              index: 2,
              delete: 0,
              insert: [
                {
                  header: {
                    track_id: "host",
                    speaker: "Host",
                    start: 4,
                    end: 5,
                  },
                  // Code points: "hi "(3) + "🦊"(1) + " "(1) + "café"(4) = 9 -> slice "🦊 café" (6 code points)
                  text: { row: 0, index: 3, count: 6 },
                },
                {
                  header: {
                    track_id: "host",
                    speaker: "Host",
                    start: 5,
                    end: 6,
                  },
                  text: { row: 1, index: 6, count: 5 },
                },
              ],
            },
          ],
          updates: [
            {
              index: 0,
              set: {},
              unset: [],
              // Replace "🦊" at code-point index 3 (len 1) with "🦉"
              text: { index: 3, delete: 1, insert: "🦉" },
            },
            {
              index: 1,
              set: {},
              unset: [],
              text: { index: 6, delete: 5, insert: "ASCII" },
            },
          ],
        },
      ],
    });
    const after = applyProjectionDelta(before, delta);
    const utts = after.transcript!.utterances;
    expect(utts[0]!.text).toBe("hi 🦉 café 👨‍👩‍👧‍👦 end");
    expect(utts[1]!.text).toBe("plain ASCII utterance");
    expect(utts[2]!.text).toBe("🦊 café");
    expect(utts[3]!.text).toBe("ascii");
  });

  it("matches code-point reference across randomized splice and text deltas without mutating before", () => {
    let seed = 0xabcdef01;
    const rand = (n: number) => {
      seed = (seed * 1664525 + 1013904223) >>> 0;
      return seed % n;
    };
    const words = ["hello", "world", "🦊", "café", "🎙️", "um", "podcast"];
    const makeText = () =>
      Array.from({ length: 3 + rand(5) }, () => words[rand(words.length)]).join(
        " ",
      );

    const makeClip = (
      id: string,
      track_id: string,
      timeline_start: number,
    ) => ({
      id,
      track_id,
      source_id: null,
      source_start: 0,
      source_end: 5,
      timeline_start,
      timeline_end: timeline_start + 5,
      fade_in_ms: 0,
      fade_out_ms: 0,
      join_in_mode: "cut",
      source_duration_sec: 10,
      recording_key: null,
    });
    let current = minimalProject({
      clips: {
        clip_count: 4,
        tracks: {
          t0: [makeClip("c0", "t0", 0), makeClip("c1", "t0", 5)],
          t1: [makeClip("c2", "t1", 1), makeClip("c3", "t1", 6)],
        },
      },
      transcript: {
        utterances: Array.from({ length: 10 }, (_, i) => ({
          track_id: i % 2 === 0 ? "t0" : "t1",
          speaker: `S${i % 2}`,
          start: i,
          end: i + 0.8,
          text: makeText(),
          words: [],
        })),
      },
    });

    for (let step = 0; step < 15; step++) {
      const saved = structuredClone(current);
      const utts = current.transcript!.utterances;
      const spliceAt = rand(utts.length);
      const delCount = Math.min(2, utts.length - spliceAt);
      const srcRow = rand(utts.length);
      const srcChars = Array.from(utts[srcRow]!.text);
      const spanIdx = rand(Math.max(1, srcChars.length - 2));
      const spanCnt = Math.min(4, srcChars.length - spanIdx);
      const nextCount = utts.length - delCount + 1;
      const updIdx = rand(nextCount);
      const expectedTargetText =
        updIdx < spliceAt
          ? utts[updIdx]!.text
          : updIdx === spliceAt
            ? srcChars.slice(spanIdx, spanIdx + spanCnt).join("")
            : utts[updIdx - 1 + delCount]!.text;
      const updChars = Array.from(expectedTargetText);
      const tIdx = rand(Math.max(1, updChars.length));
      const tDel = Math.min(2, updChars.length - tIdx);
      const tIns = words[rand(words.length)]!;

      const raw = {
        base_seq: step,
        base_token: "d".repeat(64),
        audience: "host",
        projection: "detail",
        operations: [
          {
            type: "replace",
            section: "timeline_duration_sec",
            parent: null,
            value: 100 + step,
          },
          {
            type: "rows",
            section: "clip_rows",
            parent: "t0",
            before_count: current.clips.tracks.t0!.length,
            splices: [],
            updates: [
              { index: 0, set: { timeline_start: step * 0.5 }, unset: [] },
            ],
          },
          {
            type: "rows",
            section: "utterances",
            parent: null,
            before_count: utts.length,
            row_encoding: "predecessor-spans",
            splices: [
              {
                index: spliceAt,
                delete: delCount,
                insert: [
                  {
                    header: {
                      track_id: "t0",
                      speaker: "S0",
                      start: step,
                      end: step + 1,
                    },
                    text: { row: srcRow, index: spanIdx, count: spanCnt },
                  },
                ],
              },
            ],
            updates: [
              {
                index: updIdx,
                set: { start: step + 10 },
                unset: [],
                text: { index: tIdx, delete: tDel, insert: tIns },
              },
            ],
          },
        ],
      };
      const next = applyProjectionDelta(current, parseProjectionDelta(raw));
      expect(current).toEqual(saved);
      expect(next.timeline_duration_sec).toBe(100 + step);
      expect(next.clips.tracks.t0![0]!.timeline_start).toBe(step * 0.5);
      expect(next.clips.tracks.t1).toBe(current.clips.tracks.t1);
      expect(next.transcript!.utterances).toHaveLength(nextCount);
      expect(next.transcript!.utterances[updIdx]!.text).toBe(
        updChars.slice(0, tIdx).join("") +
          tIns +
          updChars.slice(tIdx + tDel).join(""),
      );
      current = next;
    }
  });
});
