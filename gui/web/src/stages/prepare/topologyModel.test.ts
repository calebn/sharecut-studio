import { describe, expect, it } from "vitest";
import type { TrackTopologyReport } from "../../api";
import { at, first } from "../../test/at";
import { sampleTrack } from "../../test/fixtures";
import { buildTopologyCards } from "./topologyModel";

function reportOf(
  over: Partial<TrackTopologyReport> = {},
): TrackTopologyReport {
  return {
    schema: "track_topology.v1",
    window: { clock: "timeline", start: 0, end: 10, truncated: false },
    pairs: [],
    findings: [],
    summary: { pair_count: 1, finding_count: 0 },
    ...over,
  };
}

describe("buildTopologyCards", () => {
  const tracks = [
    sampleTrack({ id: "t1", label: "Alice", muted: false }),
    sampleTrack({ id: "t2", label: "Bob", muted: false }),
  ];

  it("hides independent, unknown, and faint bleed pairs below -15 dB", () => {
    const cards = buildTopologyCards(
      reportOf({
        pairs: [
          {
            track_id: "t1",
            peer_id: "t2",
            kind: "independent",
            lag_ms: null,
            peer_level_db: null,
            tracking_frac: 0,
            uncarried_frac: 0,
            peer_voice_sec: 0,
          },
          {
            track_id: "t2",
            peer_id: "t1",
            kind: "unknown",
            lag_ms: null,
            peer_level_db: null,
            tracking_frac: 0,
            uncarried_frac: 0,
            peer_voice_sec: 0,
          },
          {
            track_id: "t2",
            peer_id: "t1",
            kind: "bleed",
            lag_ms: 4,
            peer_level_db: -20.5,
            tracking_frac: 0.7,
            uncarried_frac: 0.1,
            peer_voice_sec: 8,
          },
        ],
      }),
      tracks,
    );
    expect(cards).toEqual([]);
  });

  it("builds a Strong bleed card for bleed >= -15 dB using selector-picked preview clips", () => {
    const cards = buildTopologyCards(
      reportOf({
        pairs: [
          {
            track_id: "t2",
            peer_id: "t1",
            kind: "bleed",
            lag_ms: 3,
            peer_level_db: -12,
            tracking_frac: 0.85,
            uncarried_frac: 0.12,
            peer_voice_sec: 10,
            preview: {
              track_id: "t2",
              clips: [
                { voice: "peer", start: 2, end: 7 },
                { voice: "own", start: 18, end: 23 },
              ],
            },
          },
        ],
      }),
      tracks,
    );
    expect(cards).toHaveLength(1);
    const card = first(cards);
    expect(card).toMatchObject({
      kind: "strong_bleed",
      title: "Strong bleed",
      previewTrackId: "t2",
    });
    expect(card.actions.map((a) => a.id)).toEqual([
      "replace_with_solo_file",
      "extract_with_peer",
    ]);
    expect(card.previewClips.map((c) => c.label)).toEqual([
      "Hear Alice",
      "Hear Bob",
    ]);
    expect(first(card.previewClips)).toMatchObject({
      start: 2,
      end: 7,
    });
  });

  it("builds combined recording cards with multi-clip voice labels and avoids duplicate bleed cards", () => {
    const cards = buildTopologyCards(
      reportOf({
        pairs: [
          {
            track_id: "t2",
            peer_id: "t1",
            kind: "contains_peer",
            lag_ms: 0,
            peer_level_db: -0.2,
            tracking_frac: 0.99,
            uncarried_frac: 0.01,
            peer_voice_sec: 12,
          },
        ],
        findings: [
          {
            kind: "combined_call_recording",
            track_id: "t2",
            peer_id: "t1",
            message:
              "“Bob” also carries Alice's voice at full level, like a combined call recording.",
            actions: [
              {
                id: "replace_with_solo_file",
                label: "Replace with solo file",
                recommended: true,
                tool: "track_set_media_tool",
                note: "Best quality.",
              },
              {
                id: "extract_with_peer",
                label: "Extract automatically using “Alice”",
                recommended: false,
                tool: "debleed_tracks_tool",
                note: "Some bleed can remain.",
              },
            ],
            preview: {
              track_id: "t2",
              clips: [
                { voice: "peer", start: 4, end: 9 },
                { voice: "own", start: 18, end: 23 },
              ],
            },
          },
        ],
      }),
      tracks,
    );
    expect(cards).toHaveLength(1);
    const card = first(cards);
    expect(card.title).toBe("Combined recording");
    expect(card.previewClips.map((c) => c.label)).toEqual([
      "Hear Alice",
      "Hear Bob",
    ]);
  });

  it("disables Mute action when peer is already muted on duplicate findings", () => {
    const cards = buildTopologyCards(
      reportOf({
        findings: [
          {
            kind: "duplicate",
            track_id: "t1",
            peer_id: "t2",
            message: "Duplicate.",
            actions: [
              {
                id: "replace_with_solo_file",
                label: "Replace with solo files",
                recommended: true,
                tool: "track_set_media_tool",
                note: null,
              },
              {
                id: "mute_one_copy",
                label: "Mute “Bob”",
                recommended: false,
                tool: "track_set_mute_tool",
                note: "Plays from one copy.",
              },
            ],
            preview: {
              track_id: "t1",
              clips: [{ voice: "both", start: 2, end: 12 }],
            },
          },
        ],
      }),
      [
        sampleTrack({ id: "t1", label: "Alice", muted: false }),
        sampleTrack({ id: "t2", label: "Bob", muted: true }),
      ],
    );
    expect(cards).toHaveLength(1);
    expect(at(first(cards).actions, 1).disabledReason).toBe(
      "Bob is already muted.",
    );
  });
});
