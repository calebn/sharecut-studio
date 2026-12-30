import { describe, expect, it } from "vitest";
import type { CombinedUtterance, EditBoundaryView } from "../types/project";
import { cutawayRef, cutWordKey, goneCutWords } from "./cutWords";

describe("cutWordKey", () => {
  it("distinguishes null vs empty sourceId, delimiters inside ids/text, and sourceSpans", () => {
    const keys = [
      cutWordKey({ trackId: "a", sourceId: null, wordIndex: 1 }, "hi"),
      cutWordKey({ trackId: "a", sourceId: "", wordIndex: 1 }, "hi"),
      cutWordKey({ trackId: "a|b", sourceId: "c", wordIndex: 1 }, "hi"),
      cutWordKey({ trackId: "a", sourceId: "b|c", wordIndex: 1 }, "hi"),
      cutWordKey({ trackId: "a:1", sourceId: "b", wordIndex: 2 }, "x|y"),
      cutWordKey({ trackId: "a", sourceId: "1:b", wordIndex: 2 }, "x|y"),
      cutWordKey({ trackId: "a", sourceId: null, wordIndex: null }, "hi"),
      cutWordKey({ trackId: "a", sourceId: null, wordIndex: 1 }, "hi", {
        start: 1,
        end: 2,
      }),
      cutWordKey({ trackId: "a", sourceId: null, wordIndex: 1 }, "hi|1,2"),
    ];
    expect(new Set(keys).size).toBe(keys.length);
  });

  it("maps negative cut word indices to their positive transcript index", () => {
    expect(
      cutWordKey({ trackId: "t", sourceId: null, wordIndex: -1 }, "um"),
    ).toBe(cutWordKey({ trackId: "t", sourceId: null, wordIndex: 0 }, "um"));
    expect(
      cutWordKey({ trackId: "t", sourceId: null, wordIndex: -3 }, "uh"),
    ).toBe(cutWordKey({ trackId: "t", sourceId: null, wordIndex: 2 }, "uh"));
  });
});

describe("goneCutWords", () => {
  it("returns an empty map when there are no boundaries", () => {
    expect(goneCutWords([], []).size).toBe(0);
  });

  it("drops nicked edge words that still play while keeping removed words", () => {
    const utterances: CombinedUtterance[] = [
      {
        track_id: "host",
        source_id: null,
        speaker: "Host",
        start: 0,
        end: 2,
        text: "hello world",
        timeline_start: 0,
        timeline_end: 2,
        mappable: true,
        words: [
          {
            text: "hello",
            word_index: 0,
            start: 0,
            end: 0.6,
            timeline_start: 0,
            timeline_end: 0.5,
            mappable: true,
          },
          {
            text: "um",
            word_index: 1,
            start: 0.6,
            end: 1.0,
            timeline_start: null,
            timeline_end: null,
            mappable: false,
          },
        ],
      },
    ];
    const boundary: EditBoundaryView = {
      id: "eb-1",
      track_id: "host",
      left_clip_id: "c1",
      right_clip_id: "c2",
      timeline_join_sec: 0.5,
      cutaway_source_start: 0.5,
      cutaway_source_end: 1.0,
      has_cutaway: true,
      cutaway_word_ids: [
        {
          track_id: "host",
          source_id: null,
          word_index: 0,
          text: "hello",
          start: 0,
          end: 0.6,
        },
        {
          track_id: "host",
          source_id: null,
          word_index: 1,
          text: "um",
          start: 0.6,
          end: 1.0,
        },
      ],
    };
    const gone = goneCutWords(utterances, [boundary]);
    expect(gone.get(boundary)?.map((w) => cutawayRef(w).wordIndex)).toEqual([
      1,
    ]);
  });
});
