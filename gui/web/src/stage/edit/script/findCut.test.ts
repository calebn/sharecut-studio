import { describe, expect, it } from "vitest";
import { findMatches } from "../../../stages/edit/findMatches";
import { clipRow, minimalProject, sampleTrack } from "../../../test/fixtures";
import { scriptUtterance, scriptWord } from "../../../test/scriptHostKit";
import type {
  CombinedUtterance,
  EditBoundaryView,
  ProjectView,
} from "../../../types/project";
import { cutAllMessage, cutKey, matchCutOf } from "./findCut";
import { buildScriptModel } from "./scriptModel";

const person = (trackId: string) => ({
  name: trackId,
  colorIndex: trackId === "host" ? 0 : 1,
});

function setup(utterances: CombinedUtterance[], query: string, length = 60) {
  const project: ProjectView = minimalProject({
    tracks: [sampleTrack({ id: "host" }), sampleTrack({ id: "guest" })],
    clips: {
      clip_count: 2,
      tracks: {
        host: [
          clipRow({
            id: "host-clip",
            track_id: "host",
            source_end: length,
            timeline_end: length,
          }),
        ],
        guest: [
          clipRow({
            id: "guest-clip",
            track_id: "guest",
            source_end: length,
            timeline_end: length,
          }),
        ],
      },
    },
    transcript: { utterances },
  });
  const model = buildScriptModel({
    utterances,
    boundaries: [],
    pending: [],
    person,
  });
  return { project, model, hits: findMatches(model.turns, query, false) };
}

const spans = (cut: ReturnType<typeof matchCutOf>) =>
  cut.targets.map((t) => [t.track_ids, t.intervals]);

describe("matchCutOf", () => {
  it("matches across a canonical primary cut and still targets another recording", () => {
    const utterances = [
      scriptUtterance("host", "Maya", [
        scriptWord("one", 0, 1),
        scriptWord("uh", 1, 2, {
          mappable: false,
          timeline_start: null,
          timeline_end: null,
        }),
        scriptWord("two", 2, 3),
      ]),
      scriptUtterance(
        "host",
        "Maya",
        [
          scriptWord("ordinary", 0, 10, {
            timing_target: {
              track_id: "host",
              source_id: "other",
              word_index: 0,
            },
          }),
          scriptWord("phrase", 1, 10.5, {
            timing_target: {
              track_id: "host",
              source_id: "other",
              word_index: 1,
            },
          }),
        ],
        { source_id: "other" },
      ),
    ];
    const boundary = {
      id: "cut-primary",
      track_id: "host",
      timeline_join_sec: 2,
      has_cutaway: true,
      cutaway_source_start: 2,
      cutaway_source_end: 3,
      cutaway_word_ids: [
        {
          track_id: "host",
          source_id: null,
          word_index: -2,
          text: "uh",
          start: 2,
          end: 2.4,
        },
      ],
    } as unknown as EditBoundaryView;
    const model = buildScriptModel({
      utterances,
      boundaries: [boundary],
      pending: [],
      person,
    });
    const project = minimalProject({
      tracks: [sampleTrack({ id: "host" })],
      clips: {
        clip_count: 2,
        tracks: {
          host: [
            clipRow({
              id: "primary",
              track_id: "host",
              source_end: 5,
              timeline_end: 5,
            }),
            clipRow({
              id: "other",
              track_id: "host",
              source_id: "other",
              source_end: 20,
              timeline_end: 20,
            }),
          ],
        },
      },
      transcript: { utterances },
    });
    expect(findMatches(model.turns, "one two", false)).toEqual([
      { indices: [0, 2] },
    ]);
    expect(findMatches(model.turns, "uh", false)).toEqual([]);
    const hits = findMatches(model.turns, "ordinary phrase", false);
    expect(hits).toHaveLength(1);
    expect(
      hits[0]?.indices.map((index) => model.refs[index]?.sourceId),
    ).toEqual(["other", "other"]);
    const cut = matchCutOf(project, model, hits);
    expect({ cut: cut.cut, skipped: cut.skipped, spans: spans(cut) }).toEqual({
      cut: 1,
      skipped: 0,
      spans: [[["host"], [{ start: 10, end: 10.9 }]]],
    });
  });

  it("gives each speaker their own target when the speakers overlap", () => {
    const { project, model, hits } = setup(
      [
        scriptUtterance("host", "Maya", [
          scriptWord("um", 0, 10),
          scriptWord("um", 1, 20),
        ]),
        scriptUtterance("guest", "Anneke", [
          scriptWord("um", 0, 10.2),
          scriptWord("um", 1, 30),
        ]),
      ],
      "um",
    );
    const cut = matchCutOf(project, model, hits);
    expect({ cut: cut.cut, skipped: cut.skipped, spans: spans(cut) }).toEqual({
      cut: 4,
      skipped: 0,
      spans: [
        [
          ["host"],
          [
            { start: 10, end: 10.4 },
            { start: 20, end: 20.4 },
          ],
        ],
        [
          ["guest"],
          [
            { start: 10.2, end: 10.6 },
            { start: 30, end: 30.4 },
          ],
        ],
      ],
    });
  });

  it("cuts an interrupted phrase on the speaker's track and leaves the other speaker out", () => {
    const { project, model, hits } = setup(
      [
        scriptUtterance("host", "Maya", [scriptWord("one", 0, 10)]),
        scriptUtterance("guest", "Anneke", [scriptWord("yes", 0, 12)]),
        scriptUtterance("host", "Maya", [scriptWord("thanks", 1, 14)]),
      ],
      "one thanks",
    );
    expect(spans(matchCutOf(project, model, hits))).toEqual([
      [["host"], [{ start: 10, end: 14.4 }]],
    ]);
  });

  it("merges hits that touch into one interval", () => {
    const { project, model, hits } = setup(
      [
        scriptUtterance("host", "Maya", [
          scriptWord("no", 0, 10),
          scriptWord("no", 1, 10.4),
          scriptWord("no", 2, 12),
        ]),
      ],
      "no",
    );
    expect(spans(matchCutOf(project, model, hits))).toEqual([
      [
        ["host"],
        [
          { start: 10, end: 10.8 },
          { start: 12, end: 12.4 },
        ],
      ],
    ]);
  });

  it("counts a hit with no audible placement as skipped and cuts the rest", () => {
    const { project, model, hits } = setup(
      [
        scriptUtterance("host", "Maya", [
          scriptWord("um", 0, 10),
          scriptWord("um", 1, 20, { mappable: false }),
        ]),
      ],
      "um",
    );
    const cut = matchCutOf(project, model, hits);
    expect({ cut: cut.cut, skipped: cut.skipped, spans: spans(cut) }).toEqual({
      cut: 1,
      skipped: 1,
      spans: [[["host"], [{ start: 10, end: 10.4 }]]],
    });
  });

  it("counts hits on a track the project no longer has as skipped, not cut", () => {
    const { project, model, hits } = setup(
      [
        scriptUtterance("host", "Maya", [scriptWord("um", 0, 10)]),
        scriptUtterance("guest", "Anneke", [
          scriptWord("um", 0, 20),
          scriptWord("um", 1, 30),
        ]),
      ],
      "um",
    );
    const dropped = {
      ...project,
      tracks: project.tracks.filter((track) => track.id !== "guest"),
    };
    const cut = matchCutOf(dropped, model, hits);
    expect({ cut: cut.cut, skipped: cut.skipped, spans: spans(cut) }).toEqual({
      cut: 1,
      skipped: 2,
      spans: [[["host"], [{ start: 10, end: 10.4 }]]],
    });
  });

  const manyTracks = (count: number) => {
    const ids = Array.from({ length: count }, (_, i) => `t${i}`);
    const utterances = ids.map((id, i) =>
      scriptUtterance(id, id, [scriptWord("um", 0, i * 2)]),
    );
    const project: ProjectView = minimalProject({
      tracks: ids.map((id) => sampleTrack({ id })),
      clips: {
        clip_count: count,
        tracks: Object.fromEntries(
          ids.map((id) => [
            id,
            [
              clipRow({
                id: `${id}-clip`,
                track_id: id,
                source_end: 200,
                timeline_end: 200,
              }),
            ],
          ]),
        ),
      },
      transcript: { utterances },
    });
    const model = buildScriptModel({
      utterances,
      boundaries: [],
      pending: [],
      person: () => ({ name: "x", colorIndex: 0 }),
    });
    return { project, model, hits: findMatches(model.turns, "um", false) };
  };

  it("refuses more targets than the server takes in one command", () => {
    const { project, model, hits } = manyTracks(65);
    expect(() => matchCutOf(project, model, hits)).toThrow(
      "These matches are spread over too many tracks to cut at once. Narrow the search.",
    );
  });

  it("takes exactly 64 targets", () => {
    const { project, model, hits } = manyTracks(64);
    expect(matchCutOf(project, model, hits).targets).toHaveLength(64);
  });

  it("takes exactly 1000 intervals in one target", () => {
    const words = Array.from({ length: 1000 }, (_, i) =>
      scriptWord("um", i, i * 2),
    );
    const { project, model, hits } = setup(
      [scriptUtterance("host", "Maya", words)],
      "um",
      3000,
    );
    expect(matchCutOf(project, model, hits).targets[0]?.intervals).toHaveLength(
      1000,
    );
  });

  it("refuses more intervals than the server takes in one target", () => {
    const words = Array.from({ length: 1001 }, (_, i) =>
      scriptWord("um", i, i * 2),
    );
    const { project, model, hits } = setup(
      [scriptUtterance("host", "Maya", words)],
      "um",
      3000,
    );
    expect(() => matchCutOf(project, model, hits)).toThrow(
      "Too many matches to cut at once. Narrow the search.",
    );
  });
});

describe("cutAllMessage", () => {
  it("counts matches and names the ones left", () => {
    expect([
      cutAllMessage(1, 0),
      cutAllMessage(12, 0),
      cutAllMessage(10, 2),
    ]).toEqual([
      "Cut 1 match",
      "Cut 12 matches",
      "Cut 10 of 12 matches. 2 could not be placed. Cut those in the timeline.",
    ]);
  });
});

describe("cutKey", () => {
  it("is the same for the same cut and differs for another", () => {
    const { project, model, hits } = setup(
      [
        scriptUtterance("host", "Maya", [
          scriptWord("um", 0, 10),
          scriptWord("um", 1, 20),
        ]),
      ],
      "um",
    );
    const all = matchCutOf(project, model, hits).targets;
    const again = matchCutOf(project, model, hits).targets;
    const one = matchCutOf(project, model, hits.slice(0, 1)).targets;
    expect(cutKey(all)).toBe(cutKey(again));
    expect(cutKey(all)).not.toBe(cutKey(one));
  });
});
