import { useEffect, useState, useSyncExternalStore } from "react";
import type { RoomAlertInput } from "../system/roomAlertModel";
import {
  lateRoomToneDue,
  readRoomToneMark,
  roomToneMarkKey,
  writeRoomToneMark,
} from "./lateRoomTone";
import {
  ROOM_TONE_HELD_REASON,
  ROOM_TONE_KEPT_REASON,
  type RoomToneDelivery,
  type RoomToneStatus,
} from "./roomTone";
import {
  type RecordParticipant,
  type RecordSnapshot,
  ROOM_TONE_LAND_FAILED_COPY,
  ROOM_TONE_RECORD_AGAIN_LABEL,
  ROOM_TONE_SEND_AGAIN_LABEL,
  ROOM_TONE_TOO_LOUD_COPY,
  ROOM_TONE_TOO_SHORT_COPY,
} from "./types";
import type { RecordUploadTransport } from "./upload/transport";

type RoomToneControls = {
  status: RoomToneStatus;
  delivery: RoomToneDelivery;
  error: string | null;
  captureReady: boolean;
  canResend?: boolean;
  record: () => void;
  resend?: () => void;
  skip: () => void;
};

type ToneResolution = Readonly<{
  key: string;
  done: boolean;
  landFailed?: boolean;
}> | null;

type ToneRow = NonNullable<
  Awaited<ReturnType<RecordUploadTransport["status"]>>["room_tone_status"]
>[number];

function rowLandFailed(row: ToneRow): boolean {
  return (
    row.file_ack === true &&
    row.land_failed === true &&
    row.land_conflict_reason !== ROOM_TONE_HELD_REASON &&
    row.land_conflict_reason !== ROOM_TONE_KEPT_REASON
  );
}

type ToneResolutionBasis = {
  key: string | null;
  participantId: string | null;
  consented: boolean;
  producer: boolean;
  transport: RecordUploadTransport | null;
};

function createRoomToneResolution() {
  let value: ToneResolution = null;
  const listeners = new Set<() => void>();
  const publish = (next: NonNullable<ToneResolution>) => {
    value = next;
    for (const listener of listeners) listener();
  };
  return {
    getSnapshot: () => value,
    subscribe: (listener: () => void) => {
      listeners.add(listener);
      return () => {
        listeners.delete(listener);
      };
    },
    connect: ({
      key,
      participantId,
      consented,
      producer,
      transport,
    }: ToneResolutionBasis) => {
      if (!key || !consented || producer) {
        return;
      }
      const mark = readRoomToneMark(key);
      if (mark === "skipped" || (mark === "recorded" && !transport)) {
        publish({ key, done: true });
        return;
      }
      if (!transport) {
        return;
      }
      let live = true;
      transport
        .status()
        .then((remote) => {
          const rows = (remote.room_tone_status ?? []).filter(
            (row) => row.participant_id === participantId,
          );
          const landFailed = rows.some(rowLandFailed);
          const done =
            mark === "recorded"
              ? !landFailed
              : rows.some((row) => row.file_ack && !rowLandFailed(row));
          if (live) {
            publish({ key, done, landFailed });
          }
        })
        .catch(() => {
          if (live) {
            publish({ key, done: mark === "recorded" });
          }
        });
      return () => {
        live = false;
      };
    },
  };
}

/**
 * A guest who joined after the room-tone countdown is asked once, before the
 * next take, to record the same one-minute bed through the same `useRoomToneCapture`
 * the host-started round uses. Done means recorded or skipped; both survive a reload (this device, or the host's upload
 * status for a recorded bed). While the take runs the alert slot shows the
 * capturing row (`roomToneCapturingAlert`), not this prompt.
 */
export function useLateRoomTone({
  snapshot,
  me,
  producer,
  declined = false,
  transport,
  roomTone,
}: {
  snapshot: RecordSnapshot | null;
  me: RecordParticipant | undefined | null;
  producer: boolean;
  declined?: boolean;
  transport: RecordUploadTransport | null;
  roomTone: RoomToneControls;
}): RoomAlertInput | null {
  const participantId = me?.participant_id ?? null;
  const key = roomToneMarkKey(snapshot?.session_id, participantId);
  const consented = me?.consented === true && !declined;
  const [resolution] = useState(createRoomToneResolution);
  const resolved = useSyncExternalStore(
    resolution.subscribe,
    resolution.getSnapshot,
  );
  const left = snapshot?.countdown_left_ms ?? 0;
  const [settled, setSettled] = useState<RecordSnapshot | null>(null);
  const { status, delivery } = roomTone;

  useEffect(
    () =>
      resolution.connect({
        consented,
        key,
        participantId,
        producer,
        transport,
      }),
    [resolution, consented, key, participantId, producer, transport],
  );

  useEffect(() => {
    if (!key) {
      return;
    }
    if (status === "skipped") {
      writeRoomToneMark(key, "skipped");
    } else if (
      status === "recorded" &&
      (delivery === "sent" || delivery === "saved")
    ) {
      writeRoomToneMark(key, "recorded");
    }
  }, [delivery, key, status]);

  useEffect(() => {
    if (!snapshot || left <= 0) {
      return;
    }
    const timer = setTimeout(() => setSettled(snapshot), left);
    return () => clearTimeout(timer);
  }, [left, snapshot]);

  const running = left > 0 && settled !== snapshot;
  if (
    producer ||
    status === "capturing" ||
    declined ||
    !lateRoomToneDue(snapshot, me) ||
    running ||
    !roomTone.captureReady ||
    status === "recorded" ||
    status === "skipped" ||
    resolved?.key !== key ||
    resolved.done
  ) {
    return null;
  }
  const sendAgain =
    roomTone.resend !== undefined &&
    (status === "error"
      ? roomTone.canResend === true
      : status === "idle" && resolved.landFailed === true);
  if (sendAgain) {
    return {
      kind: "room-tone",
      message:
        status === "error"
          ? (roomTone.error ?? ROOM_TONE_LAND_FAILED_COPY)
          : ROOM_TONE_LAND_FAILED_COPY,
      actionLabel: ROOM_TONE_SEND_AGAIN_LABEL,
      onAction: roomTone.resend,
      secondaryLabel: ROOM_TONE_RECORD_AGAIN_LABEL,
      onSecondaryAction: roomTone.record,
    };
  }
  return {
    kind: "room-tone",
    message:
      status === "too_loud"
        ? ROOM_TONE_TOO_LOUD_COPY
        : status === "too_short"
          ? ROOM_TONE_TOO_SHORT_COPY
          : status === "error"
            ? (roomTone.error ?? undefined)
            : undefined,
    onAction: roomTone.record,
    onSecondaryAction: roomTone.skip,
  };
}
