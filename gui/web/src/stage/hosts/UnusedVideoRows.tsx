import { useEffect, useId, useLayoutEffect, useRef, useState } from "react";
import { formatBytes } from "../../models";
import type { UnusedGroup } from "../../record";
import { onHostComputer } from "../../services/hostFileAccess";
import { Button, InlineConfirm } from "../../ui";
import { BUSY_REASON } from "../../ui/disabledReason";
import { focusTarget, pastTarget } from "./focusPast";

export type UnusedVideoActions = {
  onAdd?: (segments: UnusedGroup["segments"]) => void;
  onDelete?: (segments: UnusedGroup["segments"]) => void;
  onShow?: (segments: UnusedGroup["segments"]) => void;
};

type Props = UnusedVideoActions & {
  name: string;
  group: UnusedGroup;
  busy: boolean;
};

/** One line of camera video the project does not use, and what the host can do with it. */
export function UnusedVideoRow({
  name,
  group,
  busy,
  onAdd,
  onDelete,
  onShow,
}: Props) {
  const [confirming, setConfirming] = useState(false);
  const lineId = useId();
  const rowRef = useRef<HTMLDivElement>(null);
  const deleteRef = useRef<HTMLButtonElement>(null);
  const refocus = useRef(false);
  const disabledReason = busy ? BUSY_REASON : undefined;
  const shared = {
    "aria-describedby": lineId,
    "aria-busy": busy || undefined,
    disabledReason,
  };

  useEffect(() => {
    if (!confirming && refocus.current) {
      refocus.current = false;
      deleteRef.current?.focus();
    }
  }, [confirming]);

  // A row can leave while it has focus (added, deleted, or gone from the feed):
  // focus then moves to the card, or past it when the card leaves too.
  useLayoutEffect(() => {
    const row = rowRef.current;
    return () => {
      if (!row?.contains(document.activeElement)) {
        return;
      }
      const section = row.closest("section");
      const card = row.closest(".stage-host-record-empty");
      const past = card ? pastTarget(card) : null;
      queueMicrotask(() => focusTarget(section?.isConnected ? section : past));
    };
  }, []);

  return (
    <div ref={rowRef}>
      <p id={lineId} className="stage-host-note stage-host-participant-detail">
        {group.line}
      </p>
      {confirming ? (
        <InlineConfirm
          prompt={`Delete ${group.time} of ${name}'s camera video (${formatBytes(group.sizeBytes)})? This may be the only copy. It can't be undone.`}
          keepLabel="Keep video"
          actionLabel="Delete video"
          disabledReason={disabledReason}
          onKeep={() => {
            refocus.current = true;
            setConfirming(false);
          }}
          onConfirm={() => {
            refocus.current = true;
            setConfirming(false);
            onDelete?.(group.segments);
          }}
        />
      ) : (
        <div className="stage-host-actions stage-host-participant-actions">
          {group.kind === "not_added" && onAdd ? (
            <Button
              {...shared}
              aria-label={`Add to timeline: ${group.time} of ${name}'s camera video`}
              onClick={() => onAdd(group.segments)}
            >
              Add to timeline
            </Button>
          ) : null}
          {onShow && onHostComputer() ? (
            <Button
              {...shared}
              aria-label={`Show in folder: ${group.time} of ${name}'s camera video`}
              onClick={() => onShow(group.segments)}
            >
              Show in folder
            </Button>
          ) : null}
          {onDelete ? (
            <Button
              {...shared}
              ref={deleteRef}
              variant="danger"
              aria-label={`Delete ${group.time} of ${name}'s camera video`}
              onClick={() => setConfirming(true)}
            >
              Delete
            </Button>
          ) : null}
        </div>
      )}
    </div>
  );
}
