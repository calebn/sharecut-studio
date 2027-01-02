import type { PersonData } from "./Person";
import { ROOM_TILE_TEXT } from "./personStates";
import { percentOf } from "./progress";
import type { CantHearReason } from "./roomAlertModel";

export type RoomConnection = "good" | "weak" | "lost";
export type RoomSaving =
  | { done: number; total: number }
  | "saved"
  | "partly-saved"
  | "needs-finish"
  | "failed"
  | "not-recorded"
  | "saving";

type Away = {
  presence: "joining" | "notInTake" | "declined" | "left" | "cantRecord";
  person: PersonData;
  /** The room's host: a Record glyph on the tile and "host" in its name. */
  host?: boolean;
  /** The "Quiet please" countdown's 3, 2 or 1, drawn large over the tile. */
  numeral?: 1 | 2 | 3;
};

export type RoomTileProps =
  | { presence: "placeholder"; onInvite: () => void }
  | Away
  | {
      presence: "live";
      person: PersonData;
      /** The room's host: a Record glyph on the tile and "host" in its name. */
      host?: boolean;
      /** 0..1 local meter. Out of range values are clamped. */
      level?: number;
      speaking?: boolean;
      muted?: boolean;
      notWearingHeadphones?: boolean;
      /** The host's view only: their link is out of date (its keys are for another copy of the room), so they can't hear it. */
      staleLink?: boolean;
      /** The host's view only: their page says it can't hear the room, and why (#6557). */
      cantHear?: CantHearReason;
      connection?: RoomConnection;
      /** Listeners show an ear glyph and no level ring. */
      listener?: boolean;
      clipped?: number;
      alert?: boolean;
      /** The self tile adds a meter bar under the name. */
      isMe?: boolean;
      /** The guest page's own tile: "(you)" after the name and a Devices cue. The host studio's does not set it. */
      you?: boolean;
      /** The self tile only: pressing it opens the Device sheet. */
      onPress?: () => void;
      saving?: RoomSaving | null;
      /** The "Quiet please" countdown's 3, 2 or 1, drawn large over the tile. */
      numeral?: 1 | 2 | 3;
    };

export type LiveProps = Extract<RoomTileProps, { presence: "live" }>;

function clamp01(value: number): number {
  return Number.isNaN(value) ? 0 : Math.min(1, Math.max(0, value));
}

export function clampLevel(level: number | undefined): number {
  return clamp01(level ?? 0);
}

/** Saved share of the recording, 0..1; an empty total is 0. */
export function savingFraction(done: number, total: number): number {
  return total > 0 ? clamp01(done / total) : 0;
}

/** What a count of clips means to a listener: "clipped 1 time". Shared by the tile's name and the takes tray. */
export function clippedTimes(count: number): string {
  return `clipped ${count} ${count === 1 ? "time" : "times"}`;
}

/** Whole clips only; anything negative, fractional or not a number is tidied. */
export function clipCount(clipped: number | undefined): number {
  return Number.isFinite(clipped) ? Math.max(0, Math.floor(clipped ?? 0)) : 0;
}

/**
 * What the tile shows, decided once for the picture and the label. The ring
 * rests and nobody reads as speaking when muted or lost (no signal to show),
 * when saving (the take has stopped) and for listeners (they send no level).
 */
export function effectiveLive(props: LiveProps) {
  const lost = props.connection === "lost";
  const resting =
    Boolean(props.muted) ||
    lost ||
    Boolean(props.saving) ||
    Boolean(props.listener);
  return {
    lost,
    level: resting ? 0 : clampLevel(props.level),
    speaking: !resting && Boolean(props.speaking),
  };
}

export function savingPercentText(done: number, total: number): string {
  return `Saving ${percentOf(savingFraction(done, total))}%`;
}

function savingText(saving: RoomSaving): string {
  if (saving === "saving") return "Saving";
  if (saving === "saved") return ROOM_TILE_TEXT.saved;
  if (saving === "partly-saved") return ROOM_TILE_TEXT.partlySaved;
  if (saving === "needs-finish") return ROOM_TILE_TEXT.needsFinish;
  if (saving === "failed") return ROOM_TILE_TEXT.failed;
  if (saving === "not-recorded") return ROOM_TILE_TEXT.notRecorded;
  return savingPercentText(saving.done, saving.total);
}

/** The one sentence a tile prints, or null when it is simply live or a placeholder. */
export function roomTileStatus(props: RoomTileProps): string | null {
  switch (props.presence) {
    case "placeholder":
      return null;
    case "joining":
      return ROOM_TILE_TEXT.joining;
    case "notInTake":
      return ROOM_TILE_TEXT.notInTake;
    case "left":
      return ROOM_TILE_TEXT.left;
    case "declined":
      return ROOM_TILE_TEXT.declined;
    case "cantRecord":
      return ROOM_TILE_TEXT.cantRecord;
    case "live":
      // A failed save is the one thing a lost connection must not hide.
      if (props.saving === "failed" || props.saving === "not-recorded") {
        return savingText(props.saving);
      }
      if (props.connection === "lost") return ROOM_TILE_TEXT.lost;
      return props.saving ? savingText(props.saving) : null;
  }
}

/** Every state in words, for assistive tech. Static: it is not a live region. */
export function roomTileLabel(props: RoomTileProps): string {
  if (props.presence === "placeholder") return ROOM_TILE_TEXT.invite;
  const parts: (string | null)[] = [
    props.person.name,
    props.presence === "live" && props.you ? ROOM_TILE_TEXT.you : null,
    props.host ? ROOM_TILE_TEXT.host : null,
  ];
  if (props.presence !== "live") {
    parts.push(roomTileStatus(props));
    return parts.filter(Boolean).join(", ");
  }
  const { lost, speaking } = effectiveLive(props);
  const clips = clipCount(props.clipped);
  if (lost) parts.push(ROOM_TILE_TEXT.lost);
  if (props.saving) parts.push(savingText(props.saving));
  if (props.listener) parts.push("listening");
  if (props.muted) parts.push("muted");
  if (props.notWearingHeadphones) {
    parts.push(ROOM_TILE_TEXT.notWearingHeadphones);
  }
  if (speaking) parts.push("speaking");
  if (props.staleLink) parts.push(ROOM_TILE_TEXT.staleLink);
  if (props.cantHear) parts.push(cantHearMark(props.cantHear).text);
  if (props.connection === "weak") parts.push(ROOM_TILE_TEXT.weak);
  if (clips) parts.push(clippedTimes(clips));
  if (props.alert) parts.push("needs attention");
  return parts.filter(Boolean).join(", ");
}

/** A tile's glyph and words for a person whose page can't hear the room (#6557). */
export function cantHearMark(reason: CantHearReason): {
  icon: "unlink" | "ear-off";
  text: string;
  title: string;
} {
  if (reason === "no-link-keys") {
    return {
      icon: "unlink",
      text: ROOM_TILE_TEXT.cantHearLink,
      title: ROOM_TILE_TEXT.cantHearLinkTitle,
    };
  }
  return reason === "encrypt-failed"
    ? {
        icon: "ear-off",
        text: ROOM_TILE_TEXT.cantHearEncrypt,
        title: ROOM_TILE_TEXT.cantHearEncryptTitle,
      }
    : {
        icon: "ear-off",
        text: ROOM_TILE_TEXT.cantHearBrowser,
        title: ROOM_TILE_TEXT.cantHearBrowserTitle,
      };
}
