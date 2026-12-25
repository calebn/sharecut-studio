import { asksHost, recoveryName } from "./recoveryModel";
import type { RecordSessionParticipant, SessionRoomTone } from "./types";

export const ROOM_TONE_ASK_STATES = [
  "held",
  "sending",
  "saved",
  "failed",
  "ask",
  "kept",
] as const;

export type RoomToneState = (typeof ROOM_TONE_ASK_STATES)[number];

export function roomToneStateOf(
  roomTone: SessionRoomTone | null | undefined,
): RoomToneState | null {
  const state: string | undefined = roomTone?.state;
  return ROOM_TONE_ASK_STATES.find((known) => known === state) ?? null;
}

export function roomToneAskCopy(name: string, session?: string): string {
  return `${name} recorded new room tone in ${session ?? "this session"}. Your current room tone stays until you choose.`;
}

export const ROOM_TONE_USE_NEW_LABEL = "Use new room tone";
export const ROOM_TONE_KEEP_LABEL = "Keep current";
export const ROOM_TONE_ASKED_TOAST =
  "New room tone is waiting for your choice. Your current room tone stays until you choose.";

export type RoomToneAskView = {
  trackId: string;
  sessionId: string;
  participantId: string;
  text: string;
};

export function roomToneAskOf(
  sessionId: string,
  person: RecordSessionParticipant,
): RoomToneAskView | null {
  const trackId = person.room_tone?.track_id;
  if (!asksHost(person) || !trackId) return null;
  return {
    trackId,
    sessionId,
    participantId: person.participant_id,
    text: roomToneAskCopy(recoveryName(person)),
  };
}
