import type { MuteState } from "../utils/audio";

/** M on a track muted in the mix, for a guest who can't edit it. */
export const SAVED_MUTE_READ_ONLY =
  "Muted in the mix. Only the host and editors can unmute it";

export const SAVED_MUTE_READ_ONLY_NOTE = `${SAVED_MUTE_READ_ONLY}.`;

/** Visible text on the M / S buttons. Accessible names must start with it (WCAG 2.5.3). */
export const MUTE_GLYPH = "M";
export const SOLO_GLYPH = "S";

/** Accessible name for the M button, naming the track it acts on. */
export function muteButtonLabel(label: string): string {
  return `Mute ${label}`;
}

/** Accessible name for the S button, naming the track it acts on. */
export function soloButtonLabel(label: string): string {
  return `Solo ${label}`;
}

/** Live-region announcement after toggling the mute of one or several tracks. */
export function muteAnnouncement(
  tracks: readonly { id: string; label?: string }[],
  muted: boolean,
  scope: "mix" | "listen",
): string {
  const [first] = tracks;
  const name =
    tracks.length === 1 && first
      ? first.label?.trim() || first.id
      : `${tracks.length} tracks`;
  if (scope === "listen") {
    return muted
      ? `${name} muted for you only.`
      : `${name} unmuted for you only.`;
  }
  return muted ? `${name} muted in the mix.` : `${name} unmuted in the mix.`;
}

const MUTE_ACTION: Record<MuteState, string> = {
  saved: "Unmute",
  listen: "Unmute",
  implied: "Mute",
  off: "Mute",
};

/** Tooltip for the M button: the action and its shortcut, then what it means. */
export function muteButtonTitle(
  state: MuteState,
  editsMix: boolean,
  shortcut = "",
): string {
  const action = shortcut
    ? `${MUTE_ACTION[state]} (${shortcut})`
    : MUTE_ACTION[state];
  switch (state) {
    case "saved":
      return editsMix
        ? `${action}. Muted in the mix, for everyone and every export`
        : SAVED_MUTE_READ_ONLY;
    case "listen":
      return `${action}. Muted for you only`;
    case "implied":
      return `${action}. Not muted: silent because you soloed another track, and only you hear it that way`;
    case "off":
      return editsMix
        ? `${action}. Mutes the track in the mix, for everyone`
        : `${action}. Mutes the track for you only`;
  }
}

/**
 * The global Solo on button, shown while any track is soloed; one press
 * clears solo. It reads "Solo on · Clear solo": the state, then the action.
 */
export const SOLO_CHIP_STATE = "Solo on";
export const SOLO_CHIP_ACTION = "Clear solo";

/** Live-region text when this listener's solo turns on or off. */
export const SOLO_ON_ANNOUNCEMENT =
  "Solo on. Other tracks are silent for you only.";
export const SOLO_OFF_ANNOUNCEMENT = "Solo off. Every track plays again.";

/** Live-region text after a solo of several tracks at once. */
export function soloSeveralAnnouncement(count: number, on: boolean): string {
  return on
    ? `${count} tracks soloed. Other tracks are silent for you only.`
    : `${count} tracks no longer soloed.`;
}

const SOLO_TAIL = "Other tracks are silent for you only.";

function joinNames(names: readonly string[]): string {
  if (names.length < 2) return names.join("");
  return `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
}

export function soloPillCopy(
  names: readonly string[],
  unnamed: number,
): { label: string; detail: string } {
  const count = names.length + unnamed;
  const firstName = names[0];
  if (firstName === undefined) {
    return { label: "on", detail: `Solo on. ${SOLO_TAIL}` };
  }
  const rest =
    unnamed === 0
      ? []
      : [`${unnamed} other ${unnamed === 1 ? "track" : "tracks"}`];
  return {
    label: count === 1 ? firstName : `${count} tracks`,
    detail: `Solo ${joinNames([...names, ...rest])}. ${SOLO_TAIL}`,
  };
}

/** Tooltip for the S button: the action and its shortcut, then what it means. */
export function soloButtonTitle(solo: boolean, shortcut = ""): string {
  const label = solo ? "Unsolo" : "Solo";
  const action = shortcut ? `${label} (${shortcut})` : label;
  return solo
    ? `${action}. Soloed for you only`
    : `${action}. Solos the track for you only`;
}
