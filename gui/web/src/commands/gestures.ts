import { canApplyPass12, canComment, guestMayRange } from "../shareMode";
import { usesListenLayout } from "../state/stageRoutes";
import type { ShellBreakpoint } from "../state/types";
import type { TouchGestureId } from "../timeline/inputContract";
import type { ProjectView } from "../types/project";
import { COMMANDS } from "./catalog";

export type GestureNeed =
  | "edit"
  | "timeline"
  | "phoneUndo"
  | "create"
  | "selectWords"
  | "shots"
  | "decide"
  | "decidePhone"
  | "homeRowLayout";

type GestureBase = {
  /** Stable id, e.g. "two-finger-tap". */
  id: string;
  scope: "project" | "home";
  /** What the hand does, shown first. */
  gesture: string;
  /** What happens, in the app's verbs. */
  result: string;
  /** Shown only where this holds; none = always in its scope. */
  needs?: GestureNeed;
  /** Extra search words; never shown. */
  keywords?: readonly string[];
};

type CatalogGesture = GestureBase & {
  /** The manifest's touch column names it so for each command. */
  touch: TouchGestureId;
  commandIds: readonly (keyof typeof COMMANDS)[];
};

export type GestureDef = GestureBase | CatalogGesture;

/**
 * Shipped touch affordances shown as the palette's Gestures rows on touch. Command-backed
 * rows refer to the shared catalog; each `needs` is a gate the row's gesture really has.
 */
export const MOBILE_GESTURES: readonly GestureDef[] = [
  {
    id: "two-finger-tap",
    scope: "project",
    gesture: "Two-finger tap",
    result: "Undo",
    needs: "phoneUndo",
    touch: "two-finger-tap",
    commandIds: ["history.undo"],
    keywords: ["undo"],
  },
  {
    id: "pinch",
    scope: "project",
    gesture: "Pinch",
    result: "Zoom the timeline",
    needs: "timeline",
    touch: "pinch",
    commandIds: ["view.zoomIn", "view.zoomOut"],
    keywords: ["zoom"],
  },
  {
    id: "hold-drag",
    scope: "project",
    gesture: "Hold a clip or handle, then drag",
    result: "Move, trim or fade it",
    needs: "edit",
    keywords: [
      "long-press",
      "long press",
      "move",
      "trim",
      "fade",
      "volume point",
      "seam",
    ],
  },
  {
    id: "hold-overlap",
    scope: "project",
    gesture: "Hold where items overlap",
    result: "Choose which one",
    needs: "timeline",
    keywords: ["long-press", "long press", "chooser", "choose", "pick"],
  },
  {
    id: "hold-empty",
    scope: "project",
    gesture: "Hold empty timeline",
    result: "Open the Create menu",
    needs: "create",
    keywords: [
      "long-press",
      "long press",
      "split",
      "comment",
      "chapter",
      "paste",
      "record",
    ],
  },
  {
    id: "hold-word",
    scope: "project",
    gesture: "Hold a word, then drag",
    result: "Select a range of words",
    needs: "selectWords",
    touch: "long-press-arm-drag",
    commandIds: ["transcript.extendRange"],
    keywords: ["long-press", "long press", "script", "range", "select"],
  },
  {
    id: "double-tap-word",
    scope: "project",
    gesture: "Double-tap a word",
    result: "Fix its text",
    needs: "edit",
    touch: "double-tap",
    commandIds: ["transcript.editWordInline"],
    keywords: ["script", "fix", "correct"],
  },
  {
    id: "double-tap-shot",
    scope: "project",
    gesture: "Double-tap a camera shot or overlay",
    result: "Open its details",
    needs: "shots",
    touch: "double-tap",
    commandIds: ["edit.inspect"],
    keywords: ["video", "angle", "b-roll", "title"],
  },
  {
    id: "swipe-right-comment",
    scope: "project",
    gesture: "Swipe right on a comment",
    result: "Resolve it",
    needs: "decide",
    keywords: ["review", "resolve"],
  },
  {
    id: "swipe-right-suggestion",
    scope: "project",
    gesture: "Swipe right on a suggestion",
    result: "Do its main action",
    needs: "decide",
    keywords: ["review", "cut", "shorten", "approve", "apply"],
  },
  {
    id: "swipe-left-suggestion",
    scope: "project",
    gesture: "Swipe left on a suggestion",
    result: "Keep or skip it",
    needs: "decide",
    keywords: ["review", "keep", "skip"],
  },
  {
    id: "swipe-up-card",
    scope: "project",
    gesture: "Swipe up on a Review card",
    result: "Later",
    needs: "decidePhone",
    keywords: ["review", "next", "later"],
  },
  {
    id: "home-hold-project",
    scope: "home",
    gesture: "Hold a project",
    result: "Open its menu",
    keywords: ["long-press", "long press", "duplicate", "reveal", "remove"],
  },
  {
    id: "home-swipe-project",
    scope: "home",
    gesture: "Swipe left on a project",
    result: "Show Remove from list",
    needs: "homeRowLayout",
    keywords: ["remove"],
  },
];

/** The rows of `scope` whose gate holds, in list order. */
export function gesturesFor(
  scope: "project" | "home",
  can: Readonly<Record<GestureNeed, boolean>>,
): GestureDef[] {
  return MOBILE_GESTURES.filter(
    (def) => def.scope === scope && (!def.needs || can[def.needs]),
  );
}

type GestureSession = {
  project: ProjectView | null;
  projectPath: string;
  guestMode: string | null;
  shareCapabilities: string[] | null | undefined;
};

/** The phone's two-finger Undo: a phone, in a project, on a link that can edit. */
export function twoFingerUndoAvailable(
  shell: ShellBreakpoint,
  { project, projectPath, guestMode, shareCapabilities }: GestureSession,
): boolean {
  return (
    shell === "phone" &&
    project != null &&
    canApplyPass12(projectPath, guestMode, shareCapabilities)
  );
}

/** Which gates hold for this session and shell; each predicate is the gesture's own. */
export function gestureNeeds(
  shell: ShellBreakpoint,
  session: GestureSession & {
    frozenReview: boolean;
    handheld: boolean;
    /** Edit has the row of camera shots. */
    shotRow: boolean;
  },
  homeRowLayout: boolean,
): Record<GestureNeed, boolean> {
  const {
    project,
    projectPath,
    guestMode,
    shareCapabilities,
    frozenReview,
    handheld,
    shotRow,
  } = session;
  const edit =
    project != null &&
    canApplyPass12(projectPath, guestMode, shareCapabilities);
  const timeline =
    project != null && (edit || !usesListenLayout(shell, guestMode, handheld));
  const decide = project != null && guestMode == null;
  return {
    edit,
    timeline,
    phoneUndo: twoFingerUndoAvailable(shell, session),
    create:
      timeline &&
      (edit || canComment(projectPath, guestMode, shareCapabilities)),
    selectWords:
      project != null &&
      (guestMode == null ||
        guestMayRange(projectPath, guestMode, shareCapabilities, frozenReview)),
    shots: project != null && shotRow,
    decide,
    decidePhone: decide && shell === "phone",
    homeRowLayout,
  };
}

export function referencedGestureCommandIds(): string[] {
  return MOBILE_GESTURES.flatMap((gesture) =>
    "commandIds" in gesture ? gesture.commandIds : [],
  );
}
