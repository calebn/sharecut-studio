import { useMemo } from "react";
import { transcriptWordPresenceAnchor } from "../../../presence/anchors";
import { selectPersonIdentities } from "../../../presence/personIdentity";
import { useShowOthersPointers } from "../../../presence/pointerPreference";
import { sessionClientList } from "../../../presence/roster";
import { useLivePresenceClients } from "../../../presence/useLivePresenceClients";
import { useDawStore } from "../../../state/dawStore";
import type { ScriptCaret } from "../../../system/scriptPieces";
import type { SessionClient } from "../../../types/session";
import type { ScriptModel } from "./scriptModel";

/**
 * The word anchor a remote person is at: their pointer's (unless this viewer
 * hides other people's pointers), else the start of their word selection.
 */
function wordAnchorOf(
  client: SessionClient,
  showPointers: boolean,
): string | null {
  const anchor = showPointers ? client.meta?.cursor?.anchor : undefined;
  if (anchor?.startsWith("transcript:word:")) return anchor;
  const selection = client.meta?.selection;
  if (
    selection?.track_id &&
    selection.word_index != null &&
    (selection.kind === "transcriptWord" ||
      selection.kind === "transcriptRange")
  ) {
    return transcriptWordPresenceAnchor(
      selection.track_id,
      selection.source_id ?? null,
      selection.word_index,
    );
  }
  return null;
}

/**
 * The carets the pane draws: your own, then one before the word each other
 * live person is at. The local client is never among them. A person whose word
 * the Script does not show (another stage, a cut word) has none. With
 * Settings › Show other people's pointers off, a caret follows only a person's
 * word selection, never their pointer.
 */
export function useScriptCarets(
  model: ScriptModel,
  own: readonly ScriptCaret[],
): readonly ScriptCaret[] {
  const roster = useDawStore((s) => s.sessionClients);
  const people = useDawStore(selectPersonIdentities);
  const localClientId = useDawStore((s) => s.localClientId);
  const { others } = useLivePresenceClients(
    sessionClientList(roster),
    localClientId,
  );
  const showPointers = useShowOthersPointers();
  const alone = others.length === 0;
  const byAnchor = useMemo(() => {
    const map = new Map<string, number>();
    if (alone) return map;
    for (const turn of model.turns) {
      for (const word of turn.words) {
        if (word.anchor) map.set(word.anchor, word.index);
      }
    }
    return map;
  }, [model, alone]);
  return useMemo(() => {
    const remote: ScriptCaret[] = [];
    for (const client of others) {
      const anchor = wordAnchorOf(client, showPointers);
      const before = anchor === null ? undefined : byAnchor.get(anchor);
      if (before === undefined) continue;
      remote.push({
        before,
        person: {
          name: people.get(client.client_id)?.name ?? client.client_id,
          colorIndex: client.meta?.color_index ?? 0,
        },
      });
    }
    return remote.length === 0 ? own : [...own, ...remote];
  }, [others, people, byAnchor, own, showPointers]);
}
