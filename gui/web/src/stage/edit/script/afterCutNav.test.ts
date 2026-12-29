import { beforeEach, describe, expect, it } from "vitest";
import { afterCutPick } from "../../../commands/afterCutHost";
import type { AfterCut } from "../../../state/afterCutSlice";
import { minimalProject, sampleTrack } from "../../../test/fixtures";
import { scriptUtterance, scriptWord } from "../../../test/scriptHostKit";
import type { ProjectView } from "../../../types/project";
import { registerAfterCutNav } from "./afterCutNav";

const project = (): ProjectView =>
  minimalProject({
    tracks: [
      sampleTrack({ id: "host", speaker: "Maya" }),
      sampleTrack({ id: "guest", speaker: "Anneke" }),
    ],
    transcript: {
      utterances: [
        scriptUtterance("host", "Maya", [
          scriptWord("you", 0, 10),
          scriptWord("know", 1, 10.5),
          scriptWord("so", 2, 11),
          scriptWord("you", 3, 12),
          scriptWord("know", 4, 12.5),
          scriptWord("you", 5, 13, {
            mappable: false,
            timeline_start: null,
            timeline_end: null,
          }),
          scriptWord("know", 6, 13.5, {
            mappable: false,
            timeline_start: null,
            timeline_end: null,
          }),
        ]),
        scriptUtterance("guest", "Anneke", [
          scriptWord("you", 0, 20),
          scriptWord("know", 1, 20.5),
        ]),
      ],
    },
  });

const name = (trackId: string, start: number, text: string) =>
  JSON.stringify([trackId, null, start, text]);

const cut = (extra: Partial<AfterCut> = {}): AfterCut => ({
  words: "you know",
  cutNames: [name("host", 10, "you"), name("host", 10.5, "know")],
  fromSec: 10,
  head: null,
  baseHead: null,
  epoch: 1,
  focused: true,
  holdUntil: Number.MAX_SAFE_INTEGER,
  selected: null,
  at: null,
  startedAt: null,
  direction: null,
  ...extra,
});

const HOST = name("host", 12, "you");
const GUEST = name("guest", 20, "you");

beforeEach(registerAfterCutNav);

describe("after-cut navigation", () => {
  it("picks the next hit in script order, skipping cut words and words already cut away", () => {
    const pick = afterCutPick(project(), cut(), "next");
    expect(pick?.at).toEqual(HOST);
    expect(pick?.selection).toMatchObject({
      trackId: "host",
      startWordIndex: 3,
      endWordIndex: 4,
    });
    expect([pick?.ordinal, pick?.total]).toEqual([1, 2]);
  });

  it("finds the words of a Chinese cut again and names them without spaces", () => {
    const chinese = minimalProject({
      tracks: [sampleTrack({ id: "host", speaker: "Maya" })],
      transcript: {
        utterances: [
          scriptUtterance("host", "Maya", [
            scriptWord("就，", 0, 10),
            scriptWord("是", 1, 11),
            scriptWord("就是", 2, 12),
          ]),
        ],
      },
    });
    const pick = afterCutPick(
      chinese,
      cut({ words: "就， 是", cutNames: [name("host", 10, "就，")] }),
      "next",
    );
    expect(pick?.at).toEqual(name("host", 12, "就是"));
    expect(pick?.words).toBe("就，是");
  });

  it("goes on from the visited hit and wraps at the end", () => {
    const next = afterCutPick(
      project(),
      cut({ at: HOST, startedAt: HOST, direction: "next" }),
      "next",
    );
    expect(next?.at).toEqual(GUEST);
    expect(
      afterCutPick(project(), cut({ at: GUEST, direction: "next" }), "next")
        ?.at,
    ).toEqual(HOST);
  });

  it("goes backward and wraps before the first", () => {
    expect(afterCutPick(project(), cut(), "prev")?.at).toEqual(GUEST);
    expect(
      afterCutPick(project(), cut({ at: HOST, direction: "prev" }), "prev")?.at,
    ).toEqual(GUEST);
  });

  it("stops when the walk would return to where it started", () => {
    expect(
      afterCutPick(
        project(),
        cut({
          at: GUEST,
          startedAt: HOST,
          direction: "next",
        }),
        "next",
      ),
    ).toBeNull();
  });

  it("allows turning back toward the start", () => {
    expect(
      afterCutPick(
        project(),
        cut({
          at: GUEST,
          startedAt: HOST,
          direction: "next",
        }),
        "prev",
      )?.at,
    ).toEqual(HOST);
  });

  it("finds nothing when no other occurrence is left", () => {
    expect(
      afterCutPick(
        project(),
        cut({ words: "so", cutNames: [name("host", 11, "so")] }),
        "next",
      ),
    ).toBeNull();
  });

  it("leaves out a hit that has a word without an index and never joins words of two sources", () => {
    const spanning = minimalProject({
      tracks: [
        sampleTrack({ id: "host", speaker: "Maya" }),
        sampleTrack({ id: "guest", speaker: "Anneke" }),
      ],
      transcript: {
        utterances: [
          scriptUtterance("host", "Maya", [
            scriptWord("so", 0, 10),
            scriptWord("you", 1, 10.5),
          ]),
          scriptUtterance(
            "host",
            "Maya",
            [scriptWord("know", 2, 11), scriptWord("you", 3, 12)],
            { source_id: "other" },
          ),
          scriptUtterance("host", "Maya", [
            scriptWord("know", undefined as never, 12.5),
          ]),
          scriptUtterance("guest", "Anneke", [
            scriptWord("you", 0, 20),
            scriptWord("know", 1, 20.5),
          ]),
        ],
      },
    });
    const pick = afterCutPick(spanning, cut({ cutNames: [] }), "next");
    expect(pick?.at).toEqual(GUEST);
    expect([pick?.ordinal, pick?.total]).toEqual([1, 1]);
  });
});
