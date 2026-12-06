import type { ClipRow, JoinMode } from "../types/project";

export type EditType =
  | "cut"
  | "fade"
  | "crossfade"
  | "mute"
  | "split"
  | "chapter"
  | "ducking"
  | "envelope";

export type EditMarkerKind =
  | "join-cut"
  | "join-fade"
  | "join-crossfade"
  | "pending-remove"
  | "pending-mute"
  | "pending-split"
  | "pending-chapter"
  | "pending-ducking"
  | "pending-envelope"
  | "applied-seam"
  | "applied-edge"
  | "applied-mute";

export type JoinMarkerKind = Extract<EditMarkerKind, `join-${string}`>;
type PendingMarkerKind = Extract<EditMarkerKind, `pending-${string}`>;
type AppliedMarkerKind = Extract<EditMarkerKind, `applied-${string}`>;

interface EditMarkerSpec {
  type: EditType;
  label: string;
}

export const EDIT_MARKERS = {
  "join-cut": { type: "cut", label: "Cut" },
  "join-fade": {
    type: "fade",
    label: "Fade",
  },
  "join-crossfade": {
    type: "crossfade",
    label: "Crossfade",
  },
  "pending-remove": { type: "cut", label: "Cut" },
  "pending-mute": { type: "mute", label: "Mute" },
  "pending-split": { type: "split", label: "Split" },
  "pending-chapter": { type: "chapter", label: "Chapter" },
  "pending-ducking": { type: "ducking", label: "Music ducking" },
  "pending-envelope": { type: "envelope", label: "Volume envelope" },
  "applied-seam": { type: "cut", label: "Cut" },
  "applied-edge": { type: "split", label: "Edge" },
  "applied-mute": { type: "mute", label: "Mute" },
} as const satisfies Record<EditMarkerKind, EditMarkerSpec>;

export function markerLabel(kind: EditMarkerKind): string {
  return EDIT_MARKERS[kind].label;
}

export function markerVariant(kind: EditMarkerKind): string {
  return kind.slice(kind.indexOf("-") + 1);
}

export function joinKind(right: Pick<ClipRow, "join_in_mode">): JoinMarkerKind {
  if (right.join_in_mode === "cut") {
    return "join-cut";
  }
  return right.join_in_mode === "crossfade" ? "join-crossfade" : "join-fade";
}

export function joinModeOf(right: Pick<ClipRow, "join_in_mode">): JoinMode {
  return EDIT_MARKERS[joinKind(right)].type;
}

const PENDING_KIND_OF_TYPE: Record<string, PendingMarkerKind> = {
  remove: "pending-remove",
  mute: "pending-mute",
  split: "pending-split",
  add_chapter: "pending-chapter",
  apply_ducking: "pending-ducking",
  set_envelope: "pending-envelope",
};

export function knownPendingKind(type: string): PendingMarkerKind | null {
  return (
    (Object.hasOwn(PENDING_KIND_OF_TYPE, type)
      ? PENDING_KIND_OF_TYPE[type]
      : undefined) ?? null
  );
}

export function pendingKind(type: string): PendingMarkerKind {
  return knownPendingKind(type) ?? "pending-remove";
}

export function appliedKind(tick: { mute: boolean }): AppliedMarkerKind {
  return tick.mute ? "applied-mute" : "applied-edge";
}
