import { useEffect, useSyncExternalStore } from "react";
import { CHECKING } from "../../edit/bleedRestoreReason";
import { clipBleedSession } from "../../edit/clipBleedSession";
import { cancelClipPlacement } from "../../edit/clipPlacement";
import { useDawStore } from "../../state/dawStore";
import { InlineError, ToggleButton } from "../../ui";
import { BUSY_REASON } from "../../ui/disabledReason";
import { note } from "./sheetNote";

const HOST_ONLY_INSPECT_REASON =
  "Only the project host can inspect automatic reduction.";

type ClipAutoReductionRowProps = {
  clipId: string;
  trackId: string;
  clipLabel: string;
  enabled: boolean;
  editable: boolean;
  host: boolean;
  locked: boolean;
  busy: boolean;
  waitDescribedBy: { "aria-describedby"?: string };
  onToggle: (next: boolean) => void;
};

/**
 * Per-clip Auto reduction switch plus Show regions toggle that keeps the Clip
 * inspector open while revealing OVL-BLEED bands on the timeline (#5910).
 */
export function ClipAutoReductionRow({
  clipId,
  trackId,
  clipLabel,
  enabled,
  editable,
  host,
  locked,
  busy,
  waitDescribedBy,
  onToggle,
}: ClipAutoReductionRowProps) {
  const snapshot = useSyncExternalStore(
    clipBleedSession.subscribe,
    clipBleedSession.getSnapshot,
    clipBleedSession.getSnapshot,
  );
  const sessionActive =
    host &&
    snapshot?.occurrence.clipId === clipId &&
    snapshot.occurrence.trackId === trackId;

  useEffect(() => {
    return () => {
      const current = clipBleedSession.getSnapshot();
      if (
        current?.occurrence.clipId !== clipId ||
        current.occurrence.trackId !== trackId
      )
        return;
      const next = useDawStore.getState().selection;
      if (
        next?.kind === "bleedAttenuation" &&
        next.id === clipId &&
        next.trackId === trackId
      )
        return;
      clipBleedSession.retire();
    };
  }, [clipId, trackId]);

  if (!editable) return <span>{enabled ? "On" : "Off"}</span>;

  const toggleRegions = () => {
    cancelClipPlacement();
    if (sessionActive) clipBleedSession.retire();
    else void clipBleedSession.open({ trackId, clipId, clipLabel });
  };

  let regionsFeedback = null;
  if (sessionActive && snapshot) {
    if (snapshot.read.state === "loading") {
      regionsFeedback = note(CHECKING, "status");
    } else if (snapshot.read.state === "error") {
      regionsFeedback = (
        <InlineError message={snapshot.read.message} origin="state" />
      );
    } else if (snapshot.read.inspection.regions.length > 0) {
      regionsFeedback = note(
        "Select a highlighted region on the clip to hear or restore it.",
      );
    } else if (!enabled) {
      regionsFeedback = note("Automatic reduction is off for this clip.");
    } else {
      regionsFeedback = note("No automatic reduction regions in this clip.");
    }
  }

  return (
    <div className="clip-auto-reduction">
      <div className="track-toggle-row">
        <label className="track-sheet-switch">
          <input
            type="checkbox"
            role="switch"
            className="sys-adv-switch"
            checked={enabled}
            aria-checked={enabled}
            disabled={locked}
            {...waitDescribedBy}
            aria-label="Auto reduction"
            onChange={(ev) => onToggle(ev.target.checked)}
          />
        </label>
        <ToggleButton
          pressed={sessionActive}
          disabledReason={
            host ? (busy ? BUSY_REASON : undefined) : HOST_ONLY_INSPECT_REASON
          }
          {...(host ? waitDescribedBy : {})}
          onClick={toggleRegions}
        >
          Show regions
        </ToggleButton>
      </div>
      {regionsFeedback}
    </div>
  );
}
