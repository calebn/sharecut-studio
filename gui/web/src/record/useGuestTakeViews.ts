import { useMemo } from "react";
import type { TakeInput } from "../system/takesTrayModel";
import { guestTakes } from "./guestRoomModel";
import { type OwnTakeOutcome, ownTakeOutcome } from "./guestTakeOutcome";
import type { TakeClipping } from "./keeper/clipRegions";
import type { RecordParticipant, RecordSnapshot } from "./types";
import type { LocalKeeper } from "./upload/useLocalKeeper";
import type { RecordUploadProgress } from "./upload/useRecordUpload";

/** What the guest's takes came to: the one outcome every surface reads, and the Takes tray rows. A producer has neither. */
export function useGuestTakeViews(input: {
  producer: boolean;
  snapshot: RecordSnapshot | null;
  me: RecordParticipant | null;
  upload: RecordUploadProgress;
  local: LocalKeeper;
  captureSettled: boolean;
  accessEnded: boolean;
  clippings: Readonly<Record<number, TakeClipping>>;
}): { outcome: OwnTakeOutcome | null; clippedTakes: TakeInput[] } {
  const {
    producer,
    snapshot,
    me,
    upload,
    local,
    captureSettled,
    accessEnded,
    clippings,
  } = input;
  const outcome = useMemo(
    () =>
      producer
        ? null
        : ownTakeOutcome({
            snapshot,
            me,
            upload,
            local,
            captureSettled,
            accessEnded,
          }),
    [producer, snapshot, me, upload, local, captureSettled, accessEnded],
  );
  const { segments, remote } = upload;
  const clippedTakes = useMemo(
    () =>
      producer
        ? []
        : guestTakes(snapshot, me, segments, clippings, local, remote),
    [producer, snapshot, me, segments, remote, clippings, local],
  );
  return { outcome, clippedTakes };
}
