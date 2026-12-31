import { inheritScriptWordStructure } from "../../../system/scriptPieces";
import { trackMuteState } from "../../../utils/audio";
import type { ScriptHostModel } from "./scriptHostModel";
import { inheritTurnMarks, inheritTurnsWordIndex } from "./scriptModelIndex";

type MixTrack = { id: string; muted?: boolean };

export function mutedTrackKey(
  tracks: readonly MixTrack[],
  viewerMute: Record<string, boolean>,
  soloTracks: Record<string, boolean>,
): string {
  if (
    Object.keys(viewerMute).length === 0 &&
    Object.keys(soloTracks).length === 0 &&
    !tracks.some((track) => track.muted === true)
  ) {
    return "";
  }
  return tracks
    .filter((track) => {
      const state = trackMuteState(
        track.id,
        track.muted === true,
        viewerMute,
        soloTracks,
      );
      return state === "saved" || state === "listen";
    })
    .map((track) => track.id)
    .sort()
    .join("\n");
}

export function withTrackMute(
  host: ScriptHostModel,
  key: string,
): ScriptHostModel {
  if (key === "") return host;
  const muted = new Set(key.split("\n"));
  const turns = host.model.turns.map((turn) =>
    muted.has(turn.speakerId) ? { ...turn, trackMuted: true as const } : turn,
  );
  inheritTurnMarks(host.model.turns, turns);
  inheritTurnsWordIndex(host.model.turns, turns);
  inheritScriptWordStructure(host.model.turns, turns);
  return { ...host, model: { ...host.model, turns } };
}
