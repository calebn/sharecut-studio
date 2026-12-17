import { useCallback, useEffect, useRef, useState } from "react";
import type { RecordParticipant, RecordSnapshot } from "./types";
import {
  RECORD_SYNC_ERROR_FALLBACK_COPY,
  recordSyncErrorCopy,
} from "./useRecordSync";

export type ProducerGuestsSeeNotesInput = {
  producer: boolean;
  me: RecordParticipant | null;
  bootstrap: { capabilities?: readonly string[] } | null;
  snapshot: RecordSnapshot | null;
  connected: boolean;
  error: string | null;
  failure?: { code: string } | null;
  send: (
    commandType: string,
    payload: Record<string, unknown>,
    commandId?: string,
  ) => boolean | void;
};

export type ProducerGuestsSeeNotesResult = {
  guestsSeeNotes: boolean;
  onGuestsSeeNotesChange?: (enabled: boolean) => void;
  guestsSeeNotesBusy: boolean;
  guestsSeeNotesError: string | null;
};

export function useProducerGuestsSeeNotes({
  producer,
  me,
  bootstrap,
  snapshot,
  connected,
  error,
  failure,
  send,
}: ProducerGuestsSeeNotesInput): ProducerGuestsSeeNotesResult {
  const canToggle =
    producer &&
    me !== null &&
    bootstrap?.capabilities?.includes("comment") === true;
  const roomValue = snapshot?.guests_see_notes;
  const guestsSeeNotes = roomValue === true;

  const [pendingExpected, setPendingExpected] = useState<boolean | null>(null);
  const [guestsSeeNotesError, setGuestsSeeNotesError] = useState<string | null>(
    null,
  );

  const prevRoomValueRef = useRef(roomValue);
  useEffect(() => {
    if (prevRoomValueRef.current !== roomValue) {
      prevRoomValueRef.current = roomValue;
      setGuestsSeeNotesError(null);
    }
  }, [roomValue]);

  useEffect(() => {
    if (pendingExpected === null) {
      return;
    }
    if (!canToggle) {
      setPendingExpected(null);
      return;
    }
    if (roomValue === pendingExpected) {
      setPendingExpected(null);
      return;
    }
    if (!connected) {
      setPendingExpected(null);
      setGuestsSeeNotesError("Disconnected from the room. Try again.");
    }
  }, [canToggle, connected, pendingExpected, roomValue]);

  const errorSignal = failure ?? error;
  const prevErrorSignalRef = useRef(errorSignal);
  useEffect(() => {
    if (prevErrorSignalRef.current === errorSignal) {
      return;
    }
    prevErrorSignalRef.current = errorSignal;
    if (pendingExpected !== null && error !== null) {
      setPendingExpected(null);
      setGuestsSeeNotesError(
        recordSyncErrorCopy(error) ?? RECORD_SYNC_ERROR_FALLBACK_COPY,
      );
    }
  }, [error, errorSignal, pendingExpected]);

  useEffect(() => {
    if (!canToggle) {
      setPendingExpected(null);
      setGuestsSeeNotesError(null);
    }
  }, [canToggle]);

  const onGuestsSeeNotesChange = useCallback(
    (enabled: boolean) => {
      if (!canToggle || pendingExpected !== null) {
        return;
      }
      setGuestsSeeNotesError(null);
      if (!connected || send("SetGuestsSeeNotes", { enabled }) === false) {
        setGuestsSeeNotesError("Not connected to the room. Try again.");
        return;
      }
      setPendingExpected(enabled);
    },
    [canToggle, connected, pendingExpected, send],
  );

  return {
    guestsSeeNotes,
    onGuestsSeeNotesChange: canToggle ? onGuestsSeeNotesChange : undefined,
    guestsSeeNotesBusy: pendingExpected !== null,
    guestsSeeNotesError,
  };
}
