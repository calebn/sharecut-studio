import { useDaw } from "../../state/useDaw";
import { SAVED_MUTE_READ_ONLY_NOTE } from "../../tracks/trackMuteCopy";
import { useVolumeEnvelopeDb } from "../../tracks/useVolumeEnvelopeDb";
import type { TrackView } from "../../types/project";
import {
  formatGainDb,
  trackFaderDb,
  trackOutputGainDb,
} from "../../utils/audio";
import { editOffReason } from "../../utils/pausedShares";

function withoutCleanedFiles(missing: TrackView["missing_cleaned_files"]) {
  const gaps = missing?.includes("gate_fill");
  if (missing?.includes("debleed"))
    return `Plays the raw recording, because its bleed removal ${gaps ? "and gap fill files are" : "file is"} missing. Run Prepare to make ${gaps ? "them" : "it"} again.`;
  return gaps
    ? "Plays without its gap fill, because that file is missing. Run Prepare to make it again."
    : null;
}

export function TrackLevelNote({
  track,
  editable,
  muteNoteId,
}: {
  track: TrackView;
  editable: boolean;
  muteNoteId?: string;
}) {
  const projectPath = useDaw((s) => s.projectPath);
  const envelopeDb = useVolumeEnvelopeDb(track.id);
  const fader = trackFaderDb(track);
  const cleanedNote = withoutCleanedFiles(track.missing_cleaned_files);
  const balance = track.role === "dialogue" ? track : null;
  return (
    <>
      <p className="sys-inspector-note">
        {editable
          ? ""
          : `${editOffReason(projectPath, "Only the host and editors can change the volume.")} `}
        Staging gain {formatGainDb(track.gain_db)}; plays at{" "}
        {formatGainDb(
          trackOutputGainDb({ gain_db: track.gain_db, fader_db: fader }) +
            (envelopeDb ?? 0),
        )}
        {envelopeDb === undefined
          ? ""
          : ` with the volume envelope at ${formatGainDb(envelopeDb)} at the playhead`}
      </p>
      {editable && cleanedNote ? (
        <p className="sys-inspector-note">{cleanedNote}</p>
      ) : null}
      {!editable && track.muted ? (
        <p className="sys-inspector-note" id={muteNoteId}>
          {SAVED_MUTE_READ_ONLY_NOTE}
        </p>
      ) : null}
      {balance ? (
        <p className="sys-inspector-note">
          Balance{" "}
          {balance.balance_stale == null
            ? "not measured"
            : balance.balance_stale
              ? "stale"
              : "current"}
          {balance.balance_measured_lufs == null
            ? ""
            : ` · ${balance.balance_measured_lufs.toFixed(1)} LUFS${balance.balance_ungated ? " · includes pauses" : ""}`}
        </p>
      ) : null}
    </>
  );
}
