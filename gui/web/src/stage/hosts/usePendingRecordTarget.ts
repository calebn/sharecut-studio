import { useEffect, useRef } from "react";
import { resolveParkedTarget } from "../../edit/pickupTarget";
import type {
  RecordRoomLookup,
  RecordRoomState,
  RecordSnapshot,
  SessionTarget,
} from "../../record";
import { useDawStore } from "../../state/dawStore";
import { toastCopy } from "../../utils/toastCatalog";
import { targetLocked } from "./recordStageModel";

type PendingRecordTargetRoom = {
  snapshot: RecordSnapshot | null;
  state: RecordRoomState | undefined;
  /** This project's room lookup finished (a room made since leaves it `none`); an earlier project's snapshot may still be in the store before that. */
  lookup: RecordRoomLookup;
  /** The host can drive the room. */
  controlled: boolean;
  busy: boolean;
};

export function usePendingRecordTarget(
  room: PendingRecordTargetRoom,
  send: (target: SessionTarget) => void,
): void {
  const pending = useDawStore((s) => s.pendingRecordTarget);
  const sendRef = useRef(send);
  useEffect(() => {
    sendRef.current = send;
  });
  const { snapshot, state, lookup, controlled, busy } = room;
  const ready =
    snapshot !== null &&
    (lookup === "found" || lookup === "none") &&
    controlled &&
    !busy;
  const open =
    ready && state === "lobby" && snapshot !== null && !targetLocked(snapshot);
  useEffect(() => {
    if (!pending || !ready) {
      return;
    }
    // Read and clear in the store, so a replayed effect finds it already gone.
    const store = useDawStore.getState();
    const target = store.pendingRecordTarget;
    if (!target) {
      return;
    }
    store.setPendingRecordTarget(null);
    if (open) {
      const resolved = resolveParkedTarget(target, store.project);
      if (resolved.kind === "gone") {
        store.setRecordScript(null);
        store.announceStatus(
          toastCopy(
            "record.pickupGone",
            target.kind === "insert" ? "insert" : "replace",
          ),
        );
        return;
      }
      const wire = resolved.wire;
      if (target.kind === "replace" && wire.kind === "replace") {
        store.setRecordScript(
          target.script
            ? {
                fromSec: wire.from_sec,
                toSec: wire.to_sec,
                trackIds: [...wire.track_ids],
                text: target.script,
              }
            : null,
        );
      } else {
        store.setRecordScript(null);
      }
      sendRef.current(wire);
    } else {
      store.setRecordScript(null);
      store.announceStatus(
        toastCopy(
          "record.pickupNotSet",
          snapshot !== null && targetLocked(snapshot)
            ? "take"
            : state === "recording" || state === "paused"
              ? "live"
              : state === "lobby"
                ? "take"
                : "ended",
        ),
      );
    }
  }, [pending, ready, open, snapshot, state]);
}
