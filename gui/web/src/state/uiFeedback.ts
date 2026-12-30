import { isGuestSession } from "../shareMode";
import type { HistoryEntryId } from "../types/project";
import { plainError } from "../utils/plainError";
import { toastCopy } from "../utils/toastCatalog";
import type {
  AnnounceOptions,
  DawStore,
  FeedbackToast,
  JobFeedback,
  MergedEdits,
  ToastAction,
  ToastKind,
  ToastTone,
} from "./types";

/** Most job ids `useJobStatusAnnouncement` remembers as spoken (oldest dropped first, #704). */
export const SPOKEN_JOB_RESULT_LIMIT = 16;

/** A repeat of the last announcement within this window is the same outcome told twice. */
const REPEAT_WINDOW_MS = 1000;
let lastSpoken: {
  message: string;
  at: number;
  /** The toast it raised, or null when it was spoken only (`toast: false`). */
  toastId: number | null;
  tone: ToastTone;
} | null = null;

/** True when `message` (as shown, after the error filter) was announced within the repeat window. */
export function justAnnounced(message: string, guest = false): boolean {
  return (
    lastSpoken != null &&
    Date.now() - lastSpoken.at < REPEAT_WINDOW_MS &&
    (lastSpoken.message === message ||
      lastSpoken.message === plainError(message, { guest }))
  );
}

/**
 * A repeat is absorbed only when it adds nothing: the same text is still
 * standing as a toast, or a handler spoke its refusal without a toast and the
 * caller re-announces the same result.
 */
function repeatsStanding(
  message: string,
  tone: ToastTone,
  standing: FeedbackToast | null,
  guest = false,
): boolean {
  if (!lastSpoken || !justAnnounced(message, guest)) return false;
  if (tone === "error" && lastSpoken.tone !== "error") return false;
  return lastSpoken.toastId != null
    ? standing?.id === lastSpoken.toastId
    : lastSpoken.tone === "error";
}

export function resetFeedbackRepeatForTests(): void {
  lastSpoken = null;
}

export type FeedbackInput =
  | { kind: "public"; rawMessage: string; options: AnnounceOptions }
  | {
      kind: "jobs";
      message: string;
      toastCopy: string;
      toastFailure: boolean;
      returnFocus: (() => HTMLElement | null) | null;
      action: ToastAction | null;
      failure: boolean;
      ownedOutcome: boolean;
    };

const MERGE_CAP = 25;

/** How soon after its Undo lapsed a toast still takes the next edit of its kind (the head moves before the producer announces). */
const LAPSE_MERGE_MS = 1500;

const MERGE_NOUNS: Record<ToastKind, readonly [string, string]> = {
  cut: ["cut", "cuts"],
  delete: ["delete", "deletes"],
  split: ["split", "splits"],
  review: ["switch marked reviewed", "switches marked reviewed"],
};

/** The standing toast's edits plus this one, when both are plain edits of one kind that follow each other. */
function mergedEdits(
  standing: FeedbackToast | null,
  options: AnnounceOptions,
  tone: ToastTone,
  baseHead: HistoryEntryId | null,
): MergedEdits | null {
  if (
    !standing ||
    !options.kind ||
    !options.undo ||
    tone !== "status" ||
    options.action ||
    options.reverse ||
    options.gesture ||
    standing.kind !== options.kind ||
    standing.tone !== "status" ||
    standing.undo === options.undo ||
    standing.action ||
    standing.reverse ||
    standing.gesture
  )
    return null;
  const lapsed =
    !standing.undo &&
    standing.lapsed &&
    !standing.lapsed.undone &&
    baseHead === options.undo &&
    Date.now() - standing.lapsed.at < LAPSE_MERGE_MS
      ? standing.lapsed.entries
      : null;
  if (!standing.undo && !lapsed) return null;
  if (
    standing.undo &&
    baseHead !== standing.undo &&
    baseHead !== standing.baseHead &&
    baseHead !== options.undo
  )
    return null;
  const earlier = lapsed ?? standing.merged?.entries ?? [standing.undo!];
  if (earlier.length >= MERGE_CAP) return null;
  return { entries: [options.undo, ...earlier] };
}

export function mergedToastLabel(kind: ToastKind, count: number): string {
  return `${count} ${MERGE_NOUNS[kind][1]}`;
}

export function toastOwned(record: JobFeedback | undefined): boolean {
  if (!record) return false;
  if (record.kind === "failure-delivered") return true;
  if (record.kind === "following") return record.owner.surface === "toast";
  return record.kind === "ready" && record.surface === "toast";
}

function withDroppedChapters(
  message: string,
  titles: readonly string[] | undefined,
): string {
  if (!titles?.length) return message;
  const body = message.endsWith(".") ? message : `${message}.`;
  return `${body} ${toastCopy("edit.droppedChapters", titles)}`;
}

export function feedbackPatch(
  s: DawStore,
  input: FeedbackInput,
): Partial<DawStore> {
  const options: AnnounceOptions =
    input.kind === "public"
      ? input.options
      : input.toastCopy
        ? {
            tone: input.toastFailure ? "error" : "status",
            ...(input.returnFocus ? { returnFocus: input.returnFocus } : {}),
          }
        : { toast: false, tone: input.failure ? "error" : "status" };
  const id = s.statusAnnouncementSeq + 1;
  const tone = options.tone ?? "status";
  const guest = isGuestSession(s.projectPath, s.guestMode);
  const message =
    input.kind === "jobs"
      ? input.message
      : tone === "error"
        ? plainError(input.rawMessage, { guest })
        : withDroppedChapters(
            input.rawMessage,
            options.undo ? options.droppedChapterTitles : undefined,
          );
  const showToast = message !== "" && options.toast !== false;
  if (
    !(input.kind === "jobs" && input.ownedOutcome) &&
    message !== "" &&
    !options.undo &&
    !options.reverse &&
    !options.gesture &&
    !options.action &&
    repeatsStanding(message, tone, s.feedbackToast, guest)
  )
    return {};
  if (message !== "")
    lastSpoken = {
      message,
      at: Date.now(),
      toastId: showToast ? id : null,
      tone,
    };
  const baseHead = s.project?.history?.head_id ?? null;
  const earlierSteps = options.undo ? (options.undoBefore ?? []) : [];
  const merged = !showToast
    ? null
    : earlierSteps.length
      ? { entries: [options.undo!, ...earlierSteps] }
      : mergedEdits(s.feedbackToast, options, tone, baseHead);
  const titles =
    input.kind === "public" &&
    tone === "status" &&
    options.undo &&
    options.droppedChapterTitles?.length
      ? options.droppedChapterTitles
      : [];
  const combinedTitles = merged
    ? [...(s.feedbackToast?.droppedChapterTitles ?? []), ...titles]
    : titles;
  return {
    statusAnnouncement: message,
    statusAnnouncementSeq: id,
    ...(showToast
      ? {
          feedbackToast: {
            id,
            message:
              merged && options.kind
                ? withDroppedChapters(
                    mergedToastLabel(options.kind, merged.entries.length),
                    combinedTitles,
                  )
                : input.kind === "jobs"
                  ? input.toastCopy
                  : message,
            tone,
            undo: options.undo ?? null,
            baseHead,
            reverse: options.reverse ?? null,
            ...(options.undoAriaLabel
              ? { undoAriaLabel: options.undoAriaLabel }
              : {}),
            onUndone: options.onUndone,
            returnFocus: options.returnFocus ?? null,
            dwellMs: options.dwellMs ?? null,
            gesture: options.gesture === true,
            action:
              (input.kind === "jobs" ? input.action : options.action) ?? null,
            ...(options.progressJob
              ? { progressJob: options.progressJob }
              : {}),
            kind: options.kind ?? null,
            ...(combinedTitles.length
              ? { droppedChapterTitles: combinedTitles }
              : {}),
            merged,
            lapsed: null,
          },
        }
      : {}),
  };
}

export function spokenResultsPatch(s: DawStore, jobIds: readonly string[]) {
  const spoken = new Set(jobIds);
  return {
    spokenJobResultIds: [
      ...s.spokenJobResultIds.filter((id) => !spoken.has(id)),
      ...jobIds,
    ].slice(-SPOKEN_JOB_RESULT_LIMIT),
  };
}

/** A toast that narrates a gesture ends with the gesture or the mode. */
export function endGestureToast(
  s: Pick<DawStore, "feedbackToast">,
): Pick<DawStore, "feedbackToast"> | Record<string, never> {
  return s.feedbackToast?.gesture ? { feedbackToast: null } : {};
}
