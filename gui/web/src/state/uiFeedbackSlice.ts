import type { StateCreator } from "zustand";
import { isGuestSession } from "../shareMode";
import { plainError } from "../utils/plainError";
import { joinJobCopy } from "./jobCopy";
import type { DawStore, ToastAction } from "./types";
import {
  endGestureToast,
  feedbackPatch,
  resetFeedbackRepeatForTests,
  spokenResultsPatch,
  toastOwned,
} from "./uiFeedback";

export type UiFeedbackSlice = Pick<
  DawStore,
  | "statusAnnouncement"
  | "statusAnnouncementSeq"
  | "setHighlightStaleRender"
  | "setRenderPreviewBusy"
  | "setRenderPreviewOwnJobId"
  | "setIngestBusy"
  | "setIngestDropTrackId"
  | "rememberPerson"
  | "announceStatus"
  | "endGestureFeedback"
  | "dismissFeedbackToast"
  | "dropFeedbackUndo"
  | "expectJobResult"
  | "settleJobResult"
  | "markJobResultsSpoken"
  | "beginJobResultStart"
  | "bindJobResultStart"
  | "finishJobResult"
  | "releaseJobResultStart"
  | "reconcileJobAnnouncements"
>;

type UiFeedbackCreator = StateCreator<DawStore, [], [], UiFeedbackSlice>;

/** Feedback toast and job-announcement actions for the UI slice. */
export function createUiFeedbackSlice(
  set: Parameters<UiFeedbackCreator>[0],
  get: Parameters<UiFeedbackCreator>[1],
): UiFeedbackSlice {
  return {
    statusAnnouncement: "",
    statusAnnouncementSeq: 0,
    setHighlightStaleRender: (highlightStaleRender) =>
      set({ highlightStaleRender }),
    setRenderPreviewBusy: (renderPreviewBusy, manual = false) =>
      set({
        renderPreviewBusy,
        renderPreviewManual: renderPreviewBusy && manual,
      }),
    setRenderPreviewOwnJobId: (renderPreviewOwnJobId) =>
      set({ renderPreviewOwnJobId }),
    setIngestBusy: (ingestBusy, ingestFileCount = 0) =>
      set({ ingestBusy, ingestFileCount }),
    setIngestDropTrackId: (ingestDropTrackId) => set({ ingestDropTrackId }),
    rememberPerson: (person) =>
      set((s) => ({
        knownPeople: [
          ...s.knownPeople.filter((p) => p.id !== person.id),
          person,
        ],
      })),
    announceStatus: (rawMessage, options = {}) =>
      set((s) => {
        return feedbackPatch(s, { kind: "public", rawMessage, options });
      }),
    endGestureFeedback: () => {
      resetFeedbackRepeatForTests();
      set(endGestureToast);
    },
    dismissFeedbackToast: (id) =>
      set((s) => (s.feedbackToast?.id === id ? { feedbackToast: null } : {})),
    dropFeedbackUndo: (id, undone = false) =>
      set((s) => {
        const toast = s.feedbackToast;
        if (toast?.id !== id) return {};
        if (toast.undo)
          return {
            feedbackToast: {
              ...toast,
              undo: null,
              action: null,
              lapsed: {
                entries: toast.merged?.entries ?? [toast.undo],
                at: Date.now(),
                undone,
              },
            },
          };
        if (undone && toast.lapsed && !toast.lapsed.undone)
          return {
            feedbackToast: {
              ...toast,
              lapsed: { ...toast.lapsed, undone: true },
            },
          };
        return {};
      }),
    expectJobResult: (jobId) =>
      set((s) => ({
        jobFeedback: new Map(s.jobFeedback).set(jobId, { kind: "known" }),
      })),
    settleJobResult: (jobId) =>
      set((s) => {
        if (s.jobFeedback.get(jobId)?.kind !== "known") return {};
        const jobFeedback = new Map(s.jobFeedback);
        jobFeedback.delete(jobId);
        return { jobFeedback };
      }),
    markJobResultsSpoken: (jobIds) =>
      set((s) => {
        const jobFeedback = new Map(s.jobFeedback);
        for (const id of jobIds) {
          if (jobFeedback.get(id)?.kind === "known") jobFeedback.delete(id);
        }
        return { jobFeedback, ...spokenResultsPatch(s, jobIds) };
      }),
    beginJobResultStart: (kind) => {
      const token = { identity: Symbol(), projectEpoch: get().projectEpoch };
      set((s) => ({
        jobResultStarts: new Map(s.jobResultStarts).set(token, kind),
      }));
      return token;
    },
    bindJobResultStart: (owner) => {
      let bound = false;
      set((s) => {
        if (
          owner.start.projectEpoch !== s.projectEpoch ||
          !s.jobResultStarts.has(owner.start)
        )
          return {};
        const jobResultStarts = new Map(s.jobResultStarts);
        jobResultStarts.delete(owner.start);
        bound = true;
        return {
          jobResultStarts,
          jobFeedback: new Map(s.jobFeedback).set(owner.jobId, {
            kind: "following",
            owner,
          }),
        };
      });
      return bound;
    },
    finishJobResult: (owner, outcome) => {
      let finished = false;
      set((s) => {
        const record = s.jobFeedback.get(owner.jobId);
        if (
          owner.start.projectEpoch !== s.projectEpoch ||
          record?.kind !== "following" ||
          record.owner !== owner
        )
          return {};
        const jobFeedback = new Map(s.jobFeedback);
        if (outcome.kind === "cancelled-empty") jobFeedback.delete(owner.jobId);
        else
          jobFeedback.set(
            owner.jobId,
            owner.surface
              ? { kind: "ready", outcome, surface: owner.surface }
              : { kind: "ready", outcome },
          );
        finished = true;
        return { jobFeedback };
      });
      return finished;
    },
    releaseJobResultStart: (start, owner) =>
      set((s) => {
        if (start.projectEpoch !== s.projectEpoch) return {};
        if (s.jobResultStarts.has(start)) {
          const jobResultStarts = new Map(s.jobResultStarts);
          jobResultStarts.delete(start);
          return { jobResultStarts };
        }
        if (!owner) return {};
        const record = s.jobFeedback.get(owner.jobId);
        if (record?.kind !== "following" || record.owner !== owner) return {};
        return {
          jobFeedback: new Map(s.jobFeedback).set(owner.jobId, {
            kind: "unverified",
          }),
        };
      }),
    reconcileJobAnnouncements: (observation, chipId, chipTerminal) =>
      set((s) => {
        const jobFeedback = new Map(s.jobFeedback);
        const live = new Map<string | undefined, string>();
        if (observation) {
          const { id, kind, status, copy } = observation;
          const spoken = id !== undefined && s.spokenJobResultIds.includes(id);
          if (status === "ok" && id !== undefined) {
            const previous = jobFeedback.get(id);
            if (!spoken && !previous) {
              const blockers = new Set(
                [...s.jobResultStarts]
                  .filter(
                    ([token, startKind]) =>
                      token.projectEpoch === s.projectEpoch &&
                      (kind === undefined || startKind === kind),
                  )
                  .map(([token]) => token),
              );
              jobFeedback.set(id, { kind: "deferred", copy, blockers });
            }
          } else if (
            (!spoken || !chipTerminal) &&
            (id === undefined || !toastOwned(jobFeedback.get(id)))
          ) {
            live.set(id, copy);
          }
        }
        const verified: string[] = [];
        let verifiedAction: ToastAction | null = null;
        const delivered: string[] = [];
        let failure = false;
        const toastFailures: string[] = [];
        const toastFocus: ((() => HTMLElement | null) | null)[] = [];
        for (const [id, record] of jobFeedback) {
          if (record.kind === "deferred") {
            if (
              [...record.blockers].some((token) => s.jobResultStarts.has(token))
            )
              continue;
            live.set(id, record.copy);
            jobFeedback.delete(id);
          } else if (record.kind === "ready") {
            if (record.outcome.kind === "verified") {
              if (id === chipId && !chipTerminal) continue;
              verified.push(record.outcome.copy);
              verifiedAction = record.outcome.action ?? null;
              delivered.push(id);
              jobFeedback.delete(id);
              live.set(id, record.outcome.copy);
              if (record.surface === "toast") toastFocus.push(null);
            } else {
              failure = true;
              jobFeedback.set(id, { kind: "failure-delivered" });
              const copy = plainError(record.outcome.copy, {
                guest: isGuestSession(s.projectPath, s.guestMode),
              });
              live.set(id, copy);
              if (record.surface === "toast") {
                toastFailures.push(copy);
                toastFocus.push(record.outcome.returnFocus ?? null);
              }
            }
          }
        }
        const changed =
          jobFeedback.size !== s.jobFeedback.size ||
          [...jobFeedback].some(
            ([id, record]) => record !== s.jobFeedback.get(id),
          );
        if (live.size === 0) return changed ? { jobFeedback } : {};
        return {
          ...feedbackPatch(s, {
            kind: "jobs",
            message: joinJobCopy([...live.values()]),
            toastCopy: joinJobCopy([...verified, ...toastFailures]),
            toastFailure: toastFailures.length > 0,
            returnFocus: toastFocus.length === 1 ? toastFocus[0]! : null,
            action:
              verified.length === 1 && toastFailures.length === 0
                ? verifiedAction
                : null,
            failure,
            ownedOutcome: failure || delivered.length > 0,
          }),
          ...spokenResultsPatch(s, delivered),
          ...(changed ? { jobFeedback } : {}),
        };
      }),
  };
}
