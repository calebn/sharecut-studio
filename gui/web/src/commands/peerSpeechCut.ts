import type { AppliedEditRecord } from "../types/project";

type PeerWord = { text: string; timeline_start: number };
type PeerTrack = { speaker: string; track_id: string; words?: PeerWord[] };

function peerTracks(record: AppliedEditRecord): PeerTrack[] {
  const speech = record.params.cut_speech as
    | { tracks?: PeerTrack[] }
    | undefined;
  return Array.isArray(speech?.tracks) ? speech.tracks : [];
}

export function peerSpeechCutLine(
  records: readonly AppliedEditRecord[],
  knownIds: ReadonlySet<string>,
  chosen: readonly string[] = [],
): string | null {
  const words = new Map<string, Set<string>>();
  for (const record of records) {
    if (knownIds.has(record.id) || record.params.mode !== "ripple") continue;
    for (const track of peerTracks(record)) {
      if (chosen.includes(track.track_id)) continue;
      const seen = words.get(track.speaker) ?? new Set<string>();
      for (const word of track.words ?? [])
        seen.add(`${track.track_id}:${word.timeline_start}:${word.text}`);
      words.set(track.speaker, seen);
    }
  }
  const parts = [...words]
    .filter(([, seen]) => seen.size > 0)
    .map(
      ([speaker, seen]) =>
        `${seen.size} ${seen.size === 1 ? "word" : "words"} from ${speaker}`,
    );
  return parts.length === 0 ? null : `Also cut ${parts.join(" and ")}`;
}
