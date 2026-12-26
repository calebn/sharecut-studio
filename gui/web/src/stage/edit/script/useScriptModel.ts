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

/** The drawn words of a landed cut, by index. */
export function useStruckWords(
  turns: readonly ScriptTurn[],
): readonly number[] | undefined {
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
          word.key !== undefined &&
          word.mark?.kind !== "muted" &&
          struck.has(word.key)
            ? [word.index]
            : [],
        ),
      ),
    [turns, struck],
  );
}
