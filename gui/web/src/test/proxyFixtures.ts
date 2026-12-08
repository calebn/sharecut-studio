import type { VolumePoint } from "../audio/gainCurve";
import type { ProxyArtifactManifest, ProxyManifest } from "../audio/proxyMath";
import type { TransportTrackGainInput } from "../audio/transport/transportPlan";
import type { ClipRow } from "../types/project";

export function clipRow(
  partial: Partial<ClipRow> & Pick<ClipRow, "id">,
): ClipRow {
  return {
    track_id: "host",
    source_start: 0,
    source_end: 10,
    timeline_start: 0,
    timeline_end: 10,
    fade_in_ms: 0,
    fade_out_ms: 0,
    join_in_mode: "fade",
    source_id: null,
    source_duration_sec: null,
    recording_key: null,
    ...partial,
  };
}

export function descriptor(
  hash: string,
  chunkSec: number,
  overlapMs: number,
  count: number,
): ProxyArtifactManifest {
  return {
    hash,
    chunk_sec: chunkSec,
    overlap_ms: overlapMs,
    chunk_count: count,
    duration_sec: chunkSec * count,
    urls: Array.from({ length: count }, (_, i) => `${hash}/chunk${i}.mp3`),
  };
}

export function manifestOf(
  tracks: Record<string, ProxyArtifactManifest>,
  extra: Partial<Pick<ProxyManifest, "artifacts" | "occurrences">> = {},
): ProxyManifest {
  return {
    revision: "revision",
    project_basis: { history_head_id: "root", render_hashes: {}, clips: {} },
    tracks,
    artifacts: extra.artifacts ?? {},
    occurrences: extra.occurrences ?? {},
  };
}

export interface ParityScenario {
  readonly name: string;
  readonly aligned: boolean;
  readonly manifest: ProxyManifest;
  readonly clipsByTrack: Record<string, ClipRow[]>;
  readonly tracks: TransportTrackGainInput[];
  readonly volumeByTrack?: Record<string, VolumePoint[]>;
}

const HOST: TransportTrackGainInput = { id: "host", gain_db: 0, muted: false };
const GUEST: TransportTrackGainInput = {
  id: "guest",
  gain_db: -3,
  fader_db: 2,
  muted: false,
};
const curved = {
  fade_in_curve: "s",
  fade_out_curve: "equal_power",
} as const;

export const PARITY_SCENARIOS: readonly ParityScenario[] = [
  {
    name: "one clip in one chunk",
    aligned: true,
    manifest: manifestOf({ host: descriptor("aaaa", 60, 200, 1) }),
    clipsByTrack: {
      host: [
        clipRow({
          id: "c1",
          source_end: 5,
          timeline_end: 5,
          fade_in_ms: 20,
          fade_out_ms: 30,
        }),
      ],
    },
    tracks: [HOST],
  },
  {
    name: "a clip across three chunks",
    aligned: true,
    manifest: manifestOf({ host: descriptor("bbbb", 4, 200, 4) }),
    clipsByTrack: {
      host: [
        clipRow({
          id: "c1",
          source_start: 1,
          source_end: 11,
          timeline_start: 3,
          timeline_end: 13,
          fade_in_ms: 250,
          fade_out_ms: 500,
          ...curved,
        }),
      ],
    },
    tracks: [HOST],
  },
  {
    name: "a timed clip with a hole",
    aligned: true,
    manifest: manifestOf({ host: descriptor("cccc", 8, 50, 2) }),
    clipsByTrack: {
      host: [
        clipRow({
          id: "t1",
          source_start: 0,
          source_end: 10,
          timeline_start: 0,
          timeline_end: 11.5,
          fade_in_ms: 100,
          fade_out_ms: 100,
          timing: {
            steps: [{ at: 4, delta_sec: 1.5 }],
            method: "x",
            micro_fade_ms: 10,
          },
        }),
      ],
    },
    tracks: [HOST],
  },
  {
    name: "a crossfade join with borrow",
    aligned: true,
    manifest: manifestOf({ host: descriptor("dddd", 3, 200, 4) }),
    clipsByTrack: {
      host: [
        clipRow({
          id: "a",
          source_end: 5,
          timeline_end: 5,
          fade_in_ms: 100,
          fade_out_ms: 400,
          ...curved,
        }),
        clipRow({
          id: "b",
          source_start: 5,
          source_end: 10,
          timeline_start: 5,
          timeline_end: 10,
          join_left_clip_id: "a",
          join_in_mode: "crossfade",
          join_render_mode: "crossfade",
          join_crossfade_ms: 200,
          join_borrow_sec: 0.1,
          fade_in_ms: 200,
          fade_out_ms: 100,
          ...curved,
        }),
      ],
    },
    tracks: [HOST],
  },
  {
    name: "volume points and clip gain",
    aligned: true,
    manifest: manifestOf({ host: descriptor("eeee", 4, 200, 3) }),
    clipsByTrack: {
      host: [
        clipRow({
          id: "c1",
          source_end: 10,
          timeline_end: 10,
          gain_db: -4.5,
          fade_in_ms: 50,
        }),
      ],
    },
    volumeByTrack: {
      host: [
        { time: 2, value: 1 },
        { time: 3, value: 0.25 },
        { time: 6, value: 0.25 },
        { time: 6, value: 1 },
        { time: 8, value: 0.5 },
      ],
    },
    tracks: [HOST],
  },
  {
    name: "mute and automatic mute spans",
    aligned: true,
    manifest: manifestOf({ host: descriptor("ffff", 5, 200, 2) }),
    clipsByTrack: {
      host: [
        clipRow({
          id: "c1",
          source_end: 10,
          timeline_end: 10,
          mute_regions: [{ start_s: 1, end_s: 2, gain_db: -12 }],
          ignored_word_regions: [{ start_s: 3, end_s: 3.5 }],
          off_speaker_mute_regions: [
            { start_s: 6, end_s: 8, fade_out_ms: 20, fade_in_ms: 30 },
          ],
        }),
      ],
    },
    tracks: [HOST],
  },
  {
    name: "baked mutes on an occurrence",
    aligned: true,
    manifest: manifestOf(
      {},
      {
        artifacts: { occ: descriptor("gggg", 4, 200, 3) },
        occurrences: {
          c1: { artifactId: "occ", outputTrackId: "host", bakesMutes: true },
        },
      },
    ),
    clipsByTrack: {
      host: [
        clipRow({
          id: "c1",
          source_end: 9,
          timeline_end: 9,
          mute_regions: [{ start_s: 1, end_s: 2 }],
          off_speaker_mute_regions: [{ start_s: 4, end_s: 5 }],
        }),
      ],
    },
    tracks: [HOST],
  },
  {
    name: "two tracks and a slice on an unknown track",
    aligned: true,
    manifest: manifestOf({
      host: descriptor("hhhh", 4, 200, 3),
      guest: descriptor("iiii", 4, 200, 3),
      ghost: descriptor("jjjj", 4, 200, 3),
    }),
    clipsByTrack: {
      host: [clipRow({ id: "h1", source_end: 6, timeline_end: 6 })],
      guest: [
        clipRow({
          id: "g1",
          track_id: "guest",
          source_start: 2,
          source_end: 9,
          timeline_start: 1,
          timeline_end: 8,
          fade_in_ms: 30,
        }),
      ],
      ghost: [
        clipRow({
          id: "x1",
          track_id: "ghost",
          source_end: 4,
          timeline_end: 4,
        }),
      ],
    },
    tracks: [HOST, GUEST],
  },
  {
    name: "stacked clips on one track",
    aligned: true,
    manifest: manifestOf({ host: descriptor("kkkk", 60, 200, 1) }),
    clipsByTrack: {
      host: [
        clipRow({ id: "s1", source_end: 4, timeline_end: 4, fade_in_ms: 100 }),
        clipRow({
          id: "s2",
          source_end: 4,
          timeline_end: 4,
          fade_out_ms: 200,
          gain_db: -6,
        }),
      ],
    },
    tracks: [HOST],
  },
  {
    name: "frames that do not land on whole samples",
    aligned: false,
    manifest: manifestOf({ host: descriptor("llll", 4, 200, 4) }),
    clipsByTrack: {
      host: [
        clipRow({
          id: "c1",
          source_start: 0.3333333,
          source_end: 9.7777777,
          timeline_start: 1.1111111,
          timeline_end: 10.5555555,
          fade_in_ms: 37,
          fade_out_ms: 61,
          ...curved,
        }),
      ],
    },
    tracks: [HOST],
  },
];

export interface GainScenario {
  readonly name: string;
  readonly tracks: TransportTrackGainInput[];
  readonly listenMute: Record<string, boolean>;
  readonly solo: Record<string, boolean>;
}

const THREE: TransportTrackGainInput[] = [
  { id: "host", gain_db: -2, fader_db: -4, muted: false },
  { id: "guest", gain_db: 0, muted: true },
  { id: "cohost", gain_db: 3, fader_db: 1.5, muted: false },
];

export const GAIN_SCENARIOS: readonly GainScenario[] = [
  { name: "plain", tracks: THREE, listenMute: {}, solo: {} },
  {
    name: "solo a muted track",
    tracks: THREE,
    listenMute: {},
    solo: { guest: true },
  },
  {
    name: "solo a live track",
    tracks: THREE,
    listenMute: {},
    solo: { cohost: true },
  },
  {
    name: "listen-mute beats solo",
    tracks: THREE,
    listenMute: { cohost: true },
    solo: { cohost: true },
  },
  {
    name: "listen-mute and solo on different tracks",
    tracks: THREE,
    listenMute: { host: true },
    solo: { cohost: true, host: true },
  },
];
