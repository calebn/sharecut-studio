import { useMemo } from "react";
import { selectionSpan } from "../../edit/editSelection";
import { replaceableSpan } from "../../edit/pickupTarget";
import { wordsApart } from "../../edit/selectionClipboard";
import type { RecordSnapshot, SessionTarget } from "../../record";
import { useDawStore } from "../../state/dawStore";
import { SessionTargetChip } from "../../system/SessionTargetChip";
import { BUSY_REASON, useDisabledReasonNote } from "../../ui/disabledReason";
import {
  lastClipEndSec,
  targetLocked,
  targetViewOf,
  wireTargetOf,
} from "./recordStageModel";

const SPAN_EPSILON = 1e-6;

const sameTracks = (a: readonly string[], b: readonly string[]) =>
  a.length === b.length &&
  [...a].sort().join("\0") === [...b].sort().join("\0");

type RecordTargetChipProps = {
  snapshot: RecordSnapshot;
  busy: boolean;
  onSetTarget: (target: SessionTarget) => void;
};

/**
 * The host header's Session target chip. A leaf, so the playhead and the Edit
 * selection it reads re-render only the chip, not the Record stage.
 */
export function RecordTargetChip({
  snapshot,
  busy,
  onSetTarget,
}: RecordTargetChipProps) {
  const project = useDawStore((s) => s.project);
  // Whole seconds, so playback does not re-render the chip on every frame.
  const playheadSec = useDawStore((s) => Math.floor(s.playheadSec));
  const editSelection = useDawStore((s) => s.selection);
  const recordScript = useDawStore((s) => s.recordScript);
  const endSec = lastClipEndSec(project);
  const selected = useMemo(
    () =>
      project && editSelection && !wordsApart(project, editSelection)
        ? selectionSpan(editSelection, project)
        : null,
    [project, editSelection],
  );
  const replaceable = replaceableSpan(selected, project);
  const target = snapshot.target;
  const locked = targetLocked(snapshot);
  const wait = useDisabledReasonNote(
    busy && !locked ? BUSY_REASON : undefined,
    "sys-record-target-wait",
  );
  // Only while the room's target is still the Replace the words were parked with.
  const script =
    recordScript &&
    target?.kind === "replace" &&
    Math.abs(target.from_sec - recordScript.fromSec) < SPAN_EPSILON &&
    Math.abs(target.to_sec - recordScript.toSec) < SPAN_EPSILON &&
    sameTracks(target.track_ids, recordScript.trackIds)
      ? recordScript.text
      : null;
  const chip = (
    <SessionTargetChip
      target={targetViewOf(
        snapshot.target,
        endSec,
        !!project && endSec === undefined,
      )}
      locked={locked}
      endAfterSec={endSec}
      disabledReason={busy ? BUSY_REASON : undefined}
      describedBy={wait.describedBy["aria-describedby"]}
      playheadSec={endSec === undefined ? undefined : playheadSec}
      selection={
        replaceable
          ? { fromSec: replaceable.start, toSec: replaceable.end }
          : undefined
      }
      onChange={(next) => {
        // Re-picking the Replace the line belongs to keeps it.
        const same =
          next.kind === "replace" &&
          recordScript !== null &&
          Math.abs(next.fromSec - recordScript.fromSec) < SPAN_EPSILON &&
          Math.abs(next.toSec - recordScript.toSec) < SPAN_EPSILON &&
          sameTracks(replaceable?.trackIds ?? [], recordScript.trackIds);
        if (!same) useDawStore.getState().setRecordScript(null);
        onSetTarget(wireTargetOf(next, replaceable?.trackIds ?? []));
      }}
    />
  );
  return (
    <>
      {chip}
      {wait.note}
      {script ? <p className="sys-target-script">{script}</p> : null}
    </>
  );
}
