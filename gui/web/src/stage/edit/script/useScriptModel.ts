import { useMemo } from "react";
import { useWaitingWords } from "../../../commands/waitingRangeEdits";
import { useDawStore } from "../../../state/dawStore";
import type { ScriptTurn } from "../../../system/scriptPieces";
import {
  NO_BOUNDARIES,
  NO_PENDING,
  NO_TRACKS,
  NO_UTTERANCES,
  type ScriptHostModel,
  scriptModelForInputs,
} from "./scriptHostModel";
import { mutedTrackKey, withTrackMute } from "./scriptTrackMute";

/**
 * The project's transcript as the Script pane's model. One field per store
 * read, and the model is rebuilt only when the utterances, cuts, suggestions
 * or tracks change, never on a playhead tick.
 */
export function useScriptModel(): ScriptHostModel {
  const utterances =
    useDawStore((s) => s.project?.transcript?.utterances) ?? NO_UTTERANCES;
  const boundaries =
    useDawStore((s) => s.project?.edit_boundaries) ?? NO_BOUNDARIES;
  const pending = useDawStore((s) => s.project?.pending_edits) ?? NO_PENDING;
  const tracks = useDawStore((s) => s.project?.tracks) ?? NO_TRACKS;

  const mutedKey = useDawStore((s) =>
    mutedTrackKey(s.project?.tracks ?? NO_TRACKS, s.viewerMute, s.soloTracks),
  );

  const projectPath = useDawStore((s) => s.projectPath);
  const projectEpoch = useDawStore((s) => s.projectEpoch);
  const waiting = useWaitingWords(projectPath, projectEpoch);

  const host = useMemo(
    () => scriptModelForInputs({ utterances, boundaries, pending, tracks }),
    [utterances, boundaries, pending, tracks],
  );

  const withWaiting = useMemo(() => {
    if (waiting.size === 0) return host;
    const turns = host.model.turns.map((turn) =>
      turn.words.some((word) => word.key && waiting.has(word.key))
        ? {
            ...turn,
            words: turn.words.map((word) => {
              const mark = word.key ? waiting.get(word.key) : undefined;
              return mark
                ? {
                    ...word,
                    waiting: mark.verb,
                    ...(mark.suggestion ? { waitingSuggestion: true } : {}),
                  }
                : word;
            }),
          }
        : turn,
    );
    return { ...host, model: { ...host.model, turns } };
  }, [host, waiting]);

  return useMemo(
    () => withTrackMute(withWaiting, mutedKey),
    [withWaiting, mutedKey],
  );
}

/**
 * The drawn words of a landed cut, by index. The pane takes them apart from the
 * turns: new turns would rebuild the model or redraw every line.
 */
export function useStruckWords(
  turns: readonly ScriptTurn[],
): readonly number[] | undefined {
  // Word numbers shift after a cut, so the strike holds only for the
  // transcript it was made on.
  const struck = useDawStore((s) =>
    s.landedCut?.utterances === s.project?.transcript?.utterances
      ? s.landedCut?.keys
      : undefined,
  );
  return useMemo(
    () =>
      struck &&
      turns.flatMap((turn) =>
        turn.words.flatMap((word) =>
          word.key !== undefined && struck.has(word.key) ? [word.index] : [],
        ),
      ),
    [turns, struck],
  );
}
