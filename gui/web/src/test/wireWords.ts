/**
 * Turns a seated test project into what the server sends: rows without words, and
 * each word once per recording. Fixtures are written seated, as the store holds them.
 */
import type { DocumentSnapshot } from "../document/projectPatch";
import type { Run, TranscriptWords, WordFact } from "../document/seatWords";
import type {
  CombinedUtterance,
  ProjectView,
  TranscriptWordView,
} from "../types/project";

type Held = {
  track_id: string;
  source_id: string | null;
  facts: Map<number, WordFact>;
  times: Map<number, [number, number] | null>;
};

function fact(word: TranscriptWordView): WordFact {
  const flags = [
    word.unsure,
    word.suppressed,
    word.ignored,
    word.suspect_hallucination,
    word.audibility_locked,
  ].reduce((bits, on, at) => (on ? bits | (1 << at) : bits), 0);
  return [word.text, word.start, word.end, word.confidence ?? null, flags];
}

function times(word: TranscriptWordView): [number, number] | null {
  return word.mappable === false ||
    typeof word.timeline_start !== "number" ||
    typeof word.timeline_end !== "number"
    ? null
    : [word.timeline_start, word.timeline_end];
}

export function wireTranscript(transcript: {
  utterances: readonly CombinedUtterance[];
}) {
  const recordings: Held[] = [];
  let worded = false;
  const runs: Run[][] = transcript.utterances.map((row) => {
    const listed: Run[] = [];
    for (const [at, word] of (row.words ?? []).entries()) {
      worded = true;
      const track = word.timing_target?.track_id ?? row.track_id;
      const source =
        word.timing_target?.source_id ?? row.source_id ?? (null as null);
      const index = word.word_index ?? at;
      const value = JSON.stringify([fact(word), times(word)]);
      let slot = recordings.findIndex((r) => {
        if (r.track_id !== track || r.source_id !== source) return false;
        const same = r.facts.get(index);
        return (
          same === undefined ||
          JSON.stringify([same, r.times.get(index)]) === value
        );
      });
      if (slot < 0) {
        slot = recordings.length;
        recordings.push({
          track_id: track,
          source_id: source,
          facts: new Map(),
          times: new Map(),
        });
      }
      recordings[slot]!.facts.set(index, fact(word));
      recordings[slot]!.times.set(index, times(word));
      const last = listed.at(-1);
      if (last && last[0] === slot && last[1] + last[2] === index) last[2]++;
      else listed.push([slot, index, 1]);
    }
    return listed;
  });
  const rows = transcript.utterances.map(({ words: _words, ...row }) => row);
  if (!worded && !transcript.utterances.some((row) => row.words))
    return { ...transcript, utterances: rows };
  const words: TranscriptWords = {
    detail: "full",
    runs,
    recordings: recordings.map((held) => {
      const length = Math.max(-1, ...held.facts.keys()) + 1;
      const facts = Array.from({ length }, (_, i) => held.facts.get(i) ?? null);
      const placed = Array.from(
        { length },
        (_, i) => held.times.get(i) ?? null,
      );
      return {
        track_id: held.track_id,
        source_id: held.source_id,
        rev: JSON.stringify([facts, placed]),
        clock: { kind: "fixed", times: placed },
        facts,
      };
    }),
  };
  return { ...transcript, utterances: rows, words };
}

export function wireView<T extends Partial<ProjectView>>(view: T): T {
  return view.transcript
    ? ({ ...view, transcript: wireTranscript(view.transcript) } as T)
    : view;
}

export function wireSnapshot<T extends DocumentSnapshot>(snap: T): T {
  if (snap?.server_seq === undefined) return snap;
  return {
    ...snap,
    ...(snap.project ? { project: wireView(snap.project) } : {}),
    ...(snap.patch ? { patch: wireView(snap.patch) } : {}),
  };
}
