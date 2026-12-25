import type {
  EditFacts,
  EditKind,
  PendingSuggestedAction,
} from "../edit/editSelection";
import type { SystemIconName } from "./icons";
import { ariaShortcutOf, hintOf, verbOf } from "./verbDisplay";
import { VERBS, type VerbId } from "./verbs";

export type MoreCommandId =
  | "selectWord"
  | "paste"
  | "copy"
  | "saveSegment"
  | "insertSegment"
  | "level"
  | "moveTrackUp"
  | "moveTrackDown"
  | "smoothJoins"
  | "moveToSpeaker"
  | "fillRoomTone"
  | "gain"
  | "fade"
  | "moveToTrack"
  | "adjustBounds"
  | "seek"
  | "angle"
  | "markReviewed";

export type SegmentedBarId = "joinType";

export type BarId = VerbId | MoreCommandId | SegmentedBarId;

export type MoreRowId = MoreCommandId | "mute";

export type Guard =
  | "holdsCut"
  | "hasGap"
  | "host"
  | "clipboardHasAudio"
  | "tappedWord"
  | "shotUnreviewed";

type Rule<Id> = { readonly id: Id; readonly when?: Guard };

export type ActionSet = {
  readonly bar: readonly Rule<BarId>[];
  readonly more: readonly Rule<MoreRowId>[];
};

/** Design-system element 7 order, with the ids it leaves unplaced put where every set reads in spec order. */
export const EDIT_ORDER: readonly BarId[] = [
  "selectWord",
  "angle",
  "markReviewed",
  "hear",
  "joinType",
  "hearBefore",
  "hearAfter",
  "keep",
  "split",
  "addChapter",
  "comment",
  "fixText",
  "record",
  "paste",
  "export",
  "insertSegment",
  "cut",
  "remove",
  "more",
  "inspect",
];

const READ_ONLY_BAR: readonly BarId[] = ["hear", "comment"];
const READ_ONLY_EXACT_RANGE_BAR: readonly BarId[] = ["hear", "comment", "keep"];
const READ_ONLY_WORD_BAR: readonly BarId[] = ["hear", "comment", "more"];
const READ_ONLY_WORD_MORE: readonly MoreRowId[] = ["copy"];

const bar = (id: BarId, when?: Guard): Rule<BarId> => ({ id, when });
const row = (id: MoreRowId, when?: Guard): Rule<MoreRowId> => ({ id, when });

export const ACTION_SETS: Readonly<Record<EditKind, ActionSet>> = {
  playhead: {
    bar: [
      bar("selectWord", "tappedWord"),
      bar("split"),
      bar("addChapter"),
      bar("record", "host"),
      bar("paste", "clipboardHasAudio"),
      bar("export", "host"),
      bar("insertSegment", "host"),
    ],
    more: [],
  },
  words: {
    bar: [
      bar("hear"),
      bar("keep", "holdsCut"),
      bar("split"),
      bar("comment"),
      bar("fixText"),
      bar("record", "host"),
      bar("more"),
      bar("inspect"),
    ],
    more: [
      row("mute"),
      row("moveToSpeaker"),
      row("copy"),
      row("saveSegment", "host"),
    ],
  },
  range: {
    bar: [
      bar("hear"),
      bar("split"),
      bar("comment"),
      bar("record", "host"),
      bar("export", "host"),
      bar("more"),
      bar("inspect"),
    ],
    more: [
      row("mute"),
      row("fillRoomTone", "hasGap"),
      row("moveToSpeaker"),
      row("copy"),
      row("saveSegment", "host"),
      row("insertSegment", "host"),
    ],
  },
  clip: {
    bar: [
      bar("hear"),
      bar("split"),
      bar("comment"),
      bar("cut"),
      bar("more"),
      bar("inspect"),
    ],
    more: [
      row("mute"),
      row("gain"),
      row("fade"),
      row("moveToTrack"),
      row("saveSegment", "host"),
      row("insertSegment", "host"),
    ],
  },
  seam: {
    bar: [
      bar("hear"),
      bar("joinType"),
      bar("keep", "holdsCut"),
      bar("comment"),
      bar("inspect"),
    ],
    more: [],
  },
  appliedMute: {
    bar: [bar("hear"), bar("keep"), bar("inspect")],
    more: [],
  },
  suggestion: {
    bar: [
      bar("hearBefore"),
      bar("hearAfter"),
      bar("keep"),
      bar("comment"),
      bar("more"),
      bar("inspect"),
    ],
    more: [row("adjustBounds"), row("seek")],
  },
  chapter: {
    bar: [bar("hear"), bar("fixText"), bar("remove"), bar("inspect")],
    more: [],
  },
  social: {
    bar: [bar("hear"), bar("comment"), bar("remove"), bar("inspect")],
    more: [],
  },
  comment: {
    bar: [bar("comment"), bar("remove"), bar("inspect")],
    more: [],
  },
  track: {
    bar: [
      bar("hear"),
      bar("export", "host"),
      bar("remove"),
      bar("more"),
      bar("inspect"),
    ],
    more: [
      row("level"),
      row("moveTrackUp"),
      row("moveTrackDown"),
      row("smoothJoins"),
    ],
  },
  envelope: {
    bar: [bar("inspect")],
    more: [],
  },
  envelopePoint: {
    bar: [bar("hear"), bar("remove"), bar("inspect")],
    more: [],
  },
  bleed: {
    bar: [bar("hearBefore"), bar("hearAfter"), bar("keep"), bar("inspect")],
    more: [],
  },
  shot: {
    bar: [bar("angle"), bar("markReviewed", "shotUnreviewed"), bar("inspect")],
    more: [],
  },
  overlay: {
    bar: [bar("hear"), bar("remove"), bar("inspect")],
    more: [],
  },
};

const hasNoBounds = (facts: EditFacts) =>
  facts.kind === "suggestion" && (facts.exactRange || facts.pendingSplit);

const GUARDS: Readonly<Record<Guard, (facts: EditFacts) => boolean>> = {
  holdsCut: (facts) => facts.holdsCut,
  hasGap: (facts) => facts.hasGap,
  host: (facts) => facts.role === "host",
  clipboardHasAudio: (facts) => facts.clipboardHasAudio,
  tappedWord: (facts) => facts.tappedWord,
  shotUnreviewed: (facts) => facts.shotUnreviewed,
};

/** The verb a cut, shorten or lower suggestion's table default names; a suggestion that removes audio is Cut; every other suggestion is Approve. */
const SUGGESTION_PRIMARY: Readonly<
  Record<Exclude<NonNullable<PendingSuggestedAction>, "leave">, VerbId>
> = {
  cut: "cut",
  shorten: "shorten",
  lower: "lower",
};

export type ResolvedBar = {
  readonly leading: "scope" | "count" | null;
  /** In `EDIT_ORDER`, guards applied, primary excluded. */
  readonly bar: readonly BarId[];
  readonly more: readonly MoreRowId[];
  readonly primary: VerbId | null;
};

function primaryOf(facts: EditFacts): VerbId | null {
  if (facts.role === "readOnly") return null;
  switch (facts.kind) {
    case "words":
    case "range":
      return "cut";
    case "suggestion":
      if (facts.pendingOffersCut && facts.suggestedAction)
        return SUGGESTION_PRIMARY[
          facts.suggestedAction as keyof typeof SUGGESTION_PRIMARY
        ];
      return facts.pendingCutsAudio ? "cut" : "approve";
    case "social":
      return facts.socialApproved ? null : "approve";
    case "comment":
      return facts.commentResolved ? null : "resolve";
    default:
      return null;
  }
}

const readOnlyExactRange = (facts: EditFacts) =>
  facts.role === "readOnly" && facts.kind === "suggestion" && facts.exactRange;

export function resolveBar(facts: EditFacts): ResolvedBar {
  if (readOnlyExactRange(facts))
    return {
      leading: null,
      bar: READ_ONLY_EXACT_RANGE_BAR,
      more: [],
      primary: facts.pendingCutsAudio ? "cut" : "approve",
    };
  if (facts.role === "readOnly")
    return facts.kind === "words"
      ? {
          leading: null,
          bar: READ_ONLY_WORD_BAR,
          more: READ_ONLY_WORD_MORE,
          primary: null,
        }
      : { leading: null, bar: READ_ONLY_BAR, more: [], primary: null };
  const set = ACTION_SETS[facts.kind];
  const allowed = <Id extends string>(rule: Rule<Id>) =>
    !rule.when || GUARDS[rule.when](facts);
  const more = set.more
    .filter(allowed)
    .filter((rule) => rule.id !== "adjustBounds" || !hasNoBounds(facts))
    .map((rule) => rule.id);
  const ids = set.bar
    .filter(allowed)
    .map((rule) => rule.id)
    .filter((id) => id !== "more" || more.length > 0)
    .sort((a, b) => EDIT_ORDER.indexOf(a) - EDIT_ORDER.indexOf(b));
  const leading =
    facts.kind === "words" || facts.kind === "range"
      ? "scope"
      : facts.count > 1
        ? "count"
        : null;
  return { leading, bar: ids, more, primary: primaryOf(facts) };
}

const MORE_COMMANDS: Readonly<
  Record<MoreCommandId, { label: string; icon: SystemIconName | null }>
> = {
  selectWord: { label: "Select", icon: "text-select" },
  paste: { label: "Paste", icon: "clipboard-paste" },
  copy: { label: "Copy", icon: "copy" },
  saveSegment: { label: "Save as segment", icon: null },
  insertSegment: {
    label: "Insert segment",
    icon: "between-horizontal-start",
  },
  level: { label: "Level", icon: null },
  moveTrackUp: { label: "Move track up", icon: null },
  moveTrackDown: { label: "Move track down", icon: null },
  smoothJoins: { label: "Smooth all joins", icon: null },
  moveToSpeaker: { label: "Move to speaker", icon: null },
  fillRoomTone: { label: "Fill room tone", icon: null },
  gain: { label: "Gain", icon: null },
  fade: { label: "Fade", icon: null },
  moveToTrack: { label: "Move to track", icon: null },
  adjustBounds: { label: "Adjust bounds", icon: null },
  seek: { label: "Seek to start", icon: null },
  angle: { label: "Angle", icon: "camera" },
  markReviewed: { label: "Mark reviewed", icon: "circle-check" },
};

const SEGMENTED_DISPLAY: Readonly<
  Record<SegmentedBarId, { label: string; icon: SystemIconName | null }>
> = {
  joinType: { label: "Join type", icon: null },
};

const isVerbId = (id: BarId): id is VerbId =>
  VERBS.some((verb) => verb.id === id);

const isSegmentedId = (id: BarId): id is SegmentedBarId =>
  id in SEGMENTED_DISPLAY;

export type BarDisplay = {
  readonly label: string;
  readonly icon: SystemIconName | null;
  /** The first key as a tooltip suffix: ` (X)`, or empty. */
  readonly hint: string;
  readonly shortcut?: string;
};

export function barDisplay(id: BarId): BarDisplay {
  if (isSegmentedId(id)) return { ...SEGMENTED_DISPLAY[id], hint: "" };
  if (!isVerbId(id)) return { ...MORE_COMMANDS[id], hint: "" };
  const def = verbOf(id);
  const shortcut = ariaShortcutOf(def);
  return {
    label: def.label,
    icon: def.icon,
    hint: hintOf(def),
    ...(shortcut ? { shortcut } : {}),
  };
}
