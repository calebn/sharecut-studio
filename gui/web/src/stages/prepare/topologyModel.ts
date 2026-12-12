import type {
  PreviewClipWire,
  TopologyActionWire,
  TrackTopologyReport,
} from "../../api";
import type { TrackView } from "../../types/project";

export const STRONG_BLEED_THRESHOLD_DB = -15;

export type TopologyCardAction = {
  id: TopologyActionWire["id"];
  label: string;
  recommended: boolean;
  note: string | null;
  trackId: string;
  peerId: string;
  disabledReason?: string;
};

export type TopologyPreviewClip = {
  id: string;
  voice: PreviewClipWire["voice"];
  label: string;
  start: number;
  end: number;
};

export type TopologyCardModel = {
  key: string;
  kind: "combined_call_recording" | "duplicate" | "strong_bleed";
  trackId: string;
  peerId: string;
  title: string;
  message: string;
  previewTrackId: string;
  previewClips: readonly TopologyPreviewClip[];
  actions: readonly TopologyCardAction[];
};

function trackName(track: TrackView): string {
  const trimmed = track.label.trim();
  return trimmed || track.id;
}

function previewClipLabel(
  voice: PreviewClipWire["voice"],
  total: number,
  ownName: string,
  peerName: string,
): string {
  if (total === 1 && voice === "both") return "Listen";
  if (voice === "peer") return `Hear ${peerName}`;
  if (voice === "own") return `Hear ${ownName}`;
  return "Hear both";
}

function mapPreviewClips(
  cardKey: string,
  clips: readonly PreviewClipWire[],
  ownName: string,
  peerName: string,
): TopologyPreviewClip[] {
  const valid = clips.filter((clip) => clip.end > clip.start);
  return valid.map((clip, index) => ({
    id: `${cardKey}:${index}:${clip.voice}`,
    voice: clip.voice,
    label: previewClipLabel(clip.voice, valid.length, ownName, peerName),
    start: clip.start,
    end: clip.end,
  }));
}

function directedKey(trackId: string, peerId: string): string {
  return `${trackId}::${peerId}`;
}

/**
 * Filter a topology report into plain-language Prepare cards (#5839).
 *
 * Shows cards only for:
 * - `combined_call_recording` findings
 * - `duplicate` findings
 * - `bleed` pairs whose `peer_level_db` reaches `-15 dB` or louder
 *
 * Independent, unknown, and faint bleed pairs below `-15 dB` never render a card.
 */
export function buildTopologyCards(
  report: TrackTopologyReport | null,
  tracks: readonly TrackView[],
): TopologyCardModel[] {
  if (!report) return [];
  const byId = new Map(tracks.map((track) => [track.id, track] as const));
  const covered = new Set<string>();
  const cards: TopologyCardModel[] = [];

  for (const finding of report.findings) {
    const own = byId.get(finding.track_id);
    const peer = byId.get(finding.peer_id);
    if (!own || !peer) continue;
    const ownName = trackName(own);
    const peerName = trackName(peer);
    covered.add(directedKey(finding.track_id, finding.peer_id));
    if (finding.kind === "duplicate") {
      covered.add(directedKey(finding.peer_id, finding.track_id));
    }
    const key = `${finding.kind}:${finding.track_id}:${finding.peer_id}`;
    cards.push({
      key,
      kind: finding.kind,
      trackId: finding.track_id,
      peerId: finding.peer_id,
      title:
        finding.kind === "duplicate"
          ? "Duplicate recording"
          : "Combined recording",
      message: finding.message,
      previewTrackId: finding.preview.track_id,
      previewClips: mapPreviewClips(
        key,
        finding.preview.clips,
        ownName,
        peerName,
      ),
      actions: finding.actions.map((action) => ({
        id: action.id,
        label: action.label,
        recommended: action.recommended,
        note: action.note,
        trackId: finding.track_id,
        peerId: finding.peer_id,
        ...(action.id === "mute_one_copy" && peer.muted
          ? { disabledReason: `${peerName} is already muted.` }
          : {}),
      })),
    });
  }

  for (const pair of report.pairs) {
    if (
      pair.kind !== "bleed" ||
      pair.peer_level_db == null ||
      pair.peer_level_db < STRONG_BLEED_THRESHOLD_DB
    ) {
      continue;
    }
    if (covered.has(directedKey(pair.track_id, pair.peer_id))) continue;
    const own = byId.get(pair.track_id);
    const peer = byId.get(pair.peer_id);
    if (!own || !peer) continue;
    covered.add(directedKey(pair.track_id, pair.peer_id));
    const ownName = trackName(own);
    const peerName = trackName(peer);
    const key = `strong_bleed:${pair.track_id}:${pair.peer_id}`;
    const rawClips: PreviewClipWire[] =
      pair.preview?.clips ??
      (report.window.end > report.window.start
        ? [
            {
              voice: "both",
              start: report.window.start,
              end: Math.min(report.window.end, report.window.start + 10),
            },
          ]
        : []);
    cards.push({
      key,
      kind: "strong_bleed",
      trackId: pair.track_id,
      peerId: pair.peer_id,
      title: "Strong bleed",
      message: `“${ownName}” also carries loud bleed from ${peerName}.`,
      previewTrackId: pair.track_id,
      previewClips: mapPreviewClips(key, rawClips, ownName, peerName),
      actions: [
        {
          id: "replace_with_solo_file",
          label: "Replace with solo file",
          recommended: true,
          note: `Best quality, if you have a recording of only ${ownName}'s mic.`,
          trackId: pair.track_id,
          peerId: pair.peer_id,
        },
        {
          id: "extract_with_peer",
          label: `Extract automatically using “${peerName}”`,
          recommended: false,
          note: `Where both talk at once, some of ${peerName}'s voice can remain.`,
          trackId: pair.track_id,
          peerId: pair.peer_id,
        },
      ],
    });
  }

  return cards;
}
