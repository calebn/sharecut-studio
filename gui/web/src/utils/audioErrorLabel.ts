import { MIX_MISSING_LABEL } from "./staleRender";

/**
 * Raised when Full mix has nothing rendered to play. The status pill already
 * says "No mix yet" and carries the fix, so the transport does not repeat it as
 * a second pill (#1113).
 */
export const NO_PREVIEW_ERROR = MIX_MISSING_LABEL;
/** An edit is saved, and the host still makes its sound. Nothing failed. */
export const WAITING_FOR_SNAPSHOT =
  "Audio is waiting for a matching project snapshot.";
export const RECONNECT_FOR_SAVED_AUDIO = "Reconnect for audio";
export const SHARED_AUDIO_UNAVAILABLE =
  "Shared audio unavailable. Ask the host to check the link.";
export const RELEASED_AUDIO_PRESS_PLAY =
  "A recording for this episode is not on the host's computer. Press Play to fetch it back.";
export const RELEASED_AUDIO_ASK_HOST =
  "A recording for this episode is not on the host's computer. Ask the host to restore it.";
/** This link's own job cancelled the fetch, so only a new Play press fetches it again. */
export const RELEASED_AUDIO_FETCH_CANCELLED =
  "Fetching this recording was cancelled from this link. Press Play to fetch it again.";
export const PAUSED_WITHOUT_SOUND =
  "The host paused this link without its sound. Ask the host to resume it.";
export const AUDIO_ENGINE_UNSUPPORTED =
  "This browser can't play shared audio. Update it or try another browser.";
export const AUDIO_ENGINE_LOAD_FAILED =
  "Couldn't start audio. Check your connection, then press Play to try again.";
export const AUDIO_ENGINE_STOPPED =
  "Audio stopped unexpectedly. Press Play to restart it.";
export const PLAYBACK_AUDIO_UNAVAILABLE =
  "Playback audio isn't ready yet. Try again in a moment.";
export const PLAYBACK_TRACK_MISMATCH =
  "Audio tracks don't match the open project. Reload the page to refresh playback.";

/** Playback is held because audio cannot be fetched for now; it goes on by itself. */
export const AUDIO_WAITING_HOST =
  "The host's computer is asleep. Playback resumes by itself when it's back.";
export const AUDIO_WAITING_PAUSED =
  "Sharing for this link is paused for now because it has reached its limit. Playback resumes by itself when the pause lifts.";
export const AUDIO_WAITING_DEVICE =
  "You're offline. Playback resumes by itself when your connection is back.";
export const AUDIO_WAITING_SERVER =
  "Couldn't reach the server. Playback resumes by itself when it answers.";
export const AUDIO_WAITING_SLOW =
  "The host's computer is busy. Playback resumes by itself when it answers.";
export const AUDIO_WAITING_BUSY =
  "This link is busy right now. Playback resumes by itself in a moment.";

const WAITING_LABELS: ReadonlyMap<string, string> = new Map([
  [AUDIO_WAITING_HOST, "Host's computer is asleep"],
  [AUDIO_WAITING_PAUSED, "Link paused for now"],
  [AUDIO_WAITING_DEVICE, "You're offline"],
  [AUDIO_WAITING_SERVER, "Can't reach the server"],
  [AUDIO_WAITING_BUSY, "Link is busy"],
  [AUDIO_WAITING_SLOW, "Host is busy"],
]);

export function isAudioWaiting(message: string | null): boolean {
  return message !== null && WAITING_LABELS.has(message);
}

export function transportUnavailableMessage(error: {
  readonly reason: string;
}): string {
  switch (error.reason) {
    case "unsupported":
    case "node-construct-failed":
      return AUDIO_ENGINE_UNSUPPORTED;
    case "module-load-failed":
      return AUDIO_ENGINE_LOAD_FAILED;
    default:
      return AUDIO_ENGINE_STOPPED;
  }
}

/**
 * What the missing mix means for Full mix and who can fix it; a guest cannot
 * refresh. Sits on the Full mix segment and in the phone Menu.
 */
export function noPreviewReason(mayRefresh: boolean): string {
  return mayRefresh
    ? "Full mix is silent until you refresh the mix."
    : "Full mix is silent until the host refreshes the mix.";
}

const WHOLE_MESSAGES: ReadonlySet<string> = new Set([
  RELEASED_AUDIO_PRESS_PLAY,
  RELEASED_AUDIO_ASK_HOST,
  RELEASED_AUDIO_FETCH_CANCELLED,
  PAUSED_WITHOUT_SOUND,
  AUDIO_ENGINE_UNSUPPORTED,
  AUDIO_ENGINE_LOAD_FAILED,
  AUDIO_ENGINE_STOPPED,
  PLAYBACK_AUDIO_UNAVAILABLE,
  PLAYBACK_TRACK_MISMATCH,
  ...WAITING_LABELS.keys(),
]);

/** The error in a sentence, where there is room for one. */
export function audioErrorSentence(message: string): string {
  return WHOLE_MESSAGES.has(message) ? message : `${audioErrorLabel(message)}.`;
}

/**
 * Short, self-explaining pill label for a transport audio error. The same
 * label is used in the tooltip when the bar only has room for an icon.
 */
export function audioErrorLabel(message: string): string {
  if (message === RECONNECT_FOR_SAVED_AUDIO) return message;
  const waiting = WAITING_LABELS.get(message);
  if (waiting !== undefined) return waiting;
  if (message === RELEASED_AUDIO_PRESS_PLAY) return "Press Play to fetch audio";
  if (message === RELEASED_AUDIO_ASK_HOST)
    return "Ask the host to restore audio";
  if (message === RELEASED_AUDIO_FETCH_CANCELLED)
    return "Fetch cancelled: press Play";
  if (message === PAUSED_WITHOUT_SOUND) return "Paused without sound";
  if (message === AUDIO_ENGINE_UNSUPPORTED) return "Browser can't play audio";
  if (message === AUDIO_ENGINE_LOAD_FAILED) return "Audio didn't start";
  if (message === AUDIO_ENGINE_STOPPED) return "Audio stopped";
  if (message === PLAYBACK_AUDIO_UNAVAILABLE) return "Audio isn't ready";
  if (message === PLAYBACK_TRACK_MISMATCH) return "Reload to refresh audio";
  if (/^Failed to load audio/i.test(message)) {
    return "Audio failed to load";
  }
  if (/autoplay/i.test(message)) {
    return "Tap Play to start";
  }
  return "Audio error";
}
