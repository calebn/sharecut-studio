import { useCallback, useEffect, useRef, useState } from "react";
import {
  cancelPipelineRun,
  followJobToOk,
  JobCancelledError,
  setTrackMetaCommand,
  startSplitSpeakersJob,
  type TrackNamesSeen,
} from "../../api";
import {
  executePointerCommand,
  runPointerCommand,
} from "../../commands/pointer";
import { refreshDocumentProject } from "../../document/applyDocumentUpdate";
import { namesShown } from "../../hooks/trackMeta";
import { mediaFilesFromDrop } from "../../ingest/dropLabels";
import { ingestFiles } from "../../ingest/ingestFiles";
import { useModelResume } from "../../models";
import { useDawStore } from "../../state/dawStore";
import { projectScopedSignal } from "../../state/projectScopedSignal";
import { seedStudioJob } from "../../state/seedStudioJob";
import type { PipelineJobSnapshot } from "../../types/pipeline";
import type { HistoryEntryId, TrackView } from "../../types/project";
import {
  errorMessage,
  isAbortError,
  isModelNeeded,
  type ModelNeeded,
  notDownloadedLine,
} from "../../utils/apiError";
import { plainError } from "../../utils/plainError";
import {
  parseSplitSpeakersPreviewResult,
  parseSplitSpeakersResult,
  type SplitSpeakersPreviewResult,
  type SplitSpeakersResult,
  splitSpeakersDoneCopy,
} from "../../utils/speakerSplit";
import { toastCopy } from "../../utils/toastCatalog";
import { utteranceSeekSec } from "../../utils/transcript";
import { type SplitProgress, sourceTracks } from "./prepareSessions";
import type { SourceActions } from "./prepareTypes";
import { startSoloSpanPreview, stopSoloSpanPreview } from "./soloSpanPreview";
import { splitDraftSignature, splittableTracksOf } from "./splitSpeakersModel";

const NAME_SAVE_MS = 600;
const HEAR_SEC = 4;

type Keyed<T> = Readonly<Record<string, T>>;

export type SplitRequest = {
  projectPath: string;
  projectEpoch: number;
  trackId: string;
  speakerCount: number;
  names: string[] | null;
  enrollment: Record<string, Array<[number, number]>> | null;
  mode: "preview" | "apply";
  label: string;
  signature: string;
};

export type StoredSplitPreview = {
  result: SplitSpeakersPreviewResult;
  signature: string;
};

export type ActiveSplitProgress = SplitProgress & {
  mode: "preview" | "apply";
};

type SplitOperation = {
  request: SplitRequest;
  state:
    | { kind: "starting" }
    | { kind: "cancelling" }
    | { kind: "running"; jobId: string }
    | { kind: "cancelling-job"; jobId: string };
};

function ownsSplit(request: SplitRequest) {
  const store = useDawStore.getState();
  return (
    store.projectPath === request.projectPath &&
    store.projectEpoch === request.projectEpoch
  );
}

function without<T>(map: Keyed<T>, id: string): Keyed<T> {
  return Object.fromEntries(Object.entries(map).filter(([key]) => key !== id));
}

/** A name as the host saves it: on one line, without the spaces around it. */
const oneLine = (name: string) => name.trim().replace(/\s+/g, " ");

/** What the Source cards show and do that the project does not hold. */
export function usePrepareSources(input: {
  projectPath: string;
  tracks: readonly TrackView[];
  /** The job the Activity chip follows, for the split's progress. */
  activityJob: PipelineJobSnapshot | null;
  isPlaying: boolean;
  /** False for a guest or a share link: a card then takes no drop. */
  canIngest: boolean;
  /** Host management permission for Split speakers entry. */
  mayManage: boolean;
}) {
  const { projectPath, tracks, activityJob, isPlaying, canIngest, mayManage } =
    input;
  const [names, setNames] = useState<Keyed<string>>({});
  const latestNames = useRef(names);
  latestNames.current = names;
  const landed = useRef(new Set<string>());
  const savingNames = useRef(new Map<string, number>());
  /** What each name being typed replaces: the one shown at the first key, then our own last save. */
  const seenNames = useRef(new Map<string, TrackNamesSeen>());
  const [splitting, setSplitting] = useState<Keyed<ActiveSplitProgress>>({});
  const [splitFailed, setSplitFailed] = useState<Keyed<string>>({});
  const [previews, setPreviews] = useState<Keyed<StoredSplitPreview>>({});
  const [splitPanelOpen, setSplitPanelOpen] = useState(false);
  const [activeSplitTrackId, setActiveSplitTrackId] = useState<string | null>(
    null,
  );
  const [playingId, setPlayingId] = useState<string | null>(null);
  const splitOperations = useRef(new Map<string, SplitOperation>());
  const retrySplits = useRef(new Map<string, SplitRequest>());
  const splitUndos = useRef(new Map<string, HistoryEntryId>());
  const [splitNeeds, setSplitNeeds] = useState<Keyed<ModelNeeded>>({});
  const pendingSplits = useRef(
    new Map<string, { request: SplitRequest; model: ModelNeeded }>(),
  );
  const drainingSplits = useRef<SplitRequest | null>(null);
  /** Tracks whose split already ran again after a model landed, so a second refusal says so. */
  const resumed = useRef(new Set<string>());
  const startSplitRef = useRef<(request: SplitRequest) => Promise<boolean>>(
    async () => false,
  );
  const { stopFor, clear } = useModelResume((model) => {
    const waiting = [...pendingSplits.current.values()].filter(
      (pending) =>
        ownsSplit(pending.request) &&
        pending.model.id === model.id &&
        pending.model.variant === model.variant,
    );
    const operation = waiting[0]?.request;
    if (!operation || drainingSplits.current) return;
    drainingSplits.current = operation;
    for (const { request } of waiting) {
      setSplitNeeds((current) => without(current, request.trackId));
      setSplitting((current) => ({
        ...current,
        [request.trackId]: {
          mode: request.mode,
          detail: "Waiting for another split",
        },
      }));
    }
    void (async () => {
      try {
        for (const pending of pendingSplits.current.values()) {
          if (drainingSplits.current !== operation || !ownsSplit(operation))
            return;
          if (
            pending.model.id !== model.id ||
            pending.model.variant !== model.variant
          )
            continue;
          const { request } = pending;
          if (!ownsSplit(request)) return;
          if (pendingSplits.current.get(request.trackId) !== pending) continue;
          resumed.current.add(request.trackId);
          const completed = await startSplitRef.current(request);
          if (drainingSplits.current !== operation || !ownsSplit(operation))
            return;
          if (!completed) {
            for (const remaining of pendingSplits.current.values()) {
              const id = remaining.request.trackId;
              if (
                !ownsSplit(remaining.request) ||
                pendingSplits.current.get(id) !== remaining
              )
                continue;
              pendingSplits.current.delete(id);
              retrySplits.current.set(id, remaining.request);
              setSplitting((current) => without(current, id));
              setSplitFailed((current) => ({
                ...current,
                [id]: "Another split did not finish. Try again.",
              }));
            }
            return;
          }
        }
      } finally {
        if (drainingSplits.current === operation) drainingSplits.current = null;
      }
    })();
  });
  const timers = useRef(new Map<string, { timer: number; name: string }>());
  const latest = useRef({ projectPath, tracks, mayManage });
  latest.current = { projectPath, tracks, mayManage };
  const previewToken = useRef<number | null>(null);

  // A typed name is shown at once and saved a moment after the last key.
  const saveName = useCallback((trackId: string, name: string) => {
    const { projectPath: path } = latest.current;
    const trimmed = name.trim();
    if (!trimmed) return;
    // The rename becomes the newest history entry, so a standing Undo would be refused as stale.
    const toast = useDawStore.getState().feedbackToast;
    if (toast?.undo) useDawStore.getState().dropFeedbackUndo(toast.id);
    const saving = savingNames.current;
    saving.set(trackId, (saving.get(trackId) ?? 0) + 1);
    const seen = seenNames.current.get(trackId);
    const named = { label: trimmed, speaker: trimmed };
    seenNames.current.set(trackId, named);
    void setTrackMetaCommand(path, trackId, named, seen)
      .catch((error: unknown) => {
        // The next key starts from the name shown by then, so typing on is a choice to replace it.
        seenNames.current.delete(trackId);
        useDawStore
          .getState()
          .announceStatus(
            toastCopy("prepare.saveTrackNameFailed", errorMessage(error)),
            {
              tone: "error",
            },
          );
      })
      .finally(() => {
        const left = (saving.get(trackId) ?? 1) - 1;
        saving.set(trackId, left);
        const saved = latest.current.tracks.find(({ id }) => id === trackId);
        const draft = latestNames.current[trackId];
        if (left > 0 || timers.current.has(trackId) || draft === undefined)
          return;
        if (saved?.speaker === oneLine(draft)) landed.current.add(trackId);
      });
  }, []);

  // A draft ends once the project holds what it says. While only a space sets them apart, as
  // between two names, it stays until the project's name becomes another one.
  useEffect(() => {
    const drafts = latestNames.current;
    const settled = Object.keys(drafts).filter((id) => {
      const track = tracks.find((candidate) => candidate.id === id);
      const saved = track?.speaker ?? "";
      if (!track || saved === drafts[id]) return true;
      if (saved !== oneLine(drafts[id] ?? "")) return landed.current.has(id);
      if (!timers.current.has(id) && !savingNames.current.get(id))
        landed.current.add(id);
      return false;
    });
    if (settled.length === 0) return;
    for (const id of settled) {
      landed.current.delete(id);
      seenNames.current.delete(id);
    }
    setNames((current) =>
      Object.fromEntries(
        Object.entries(current).filter(
          ([id, name]) => !settled.includes(id) || name !== drafts[id],
        ),
      ),
    );
  }, [tracks]);

  // Leaving Prepare saves a name still waiting for its timer.
  useEffect(
    () => () => {
      for (const [id, pending] of timers.current) {
        window.clearTimeout(pending.timer);
        saveName(id, pending.name);
      }
      timers.current.clear();
    },
    [saveName],
  );

  // Hearing a voice solos it for a moment; the solo goes back when it stops.
  useEffect(() => {
    if (isPlaying || playingId === null) return;
    if (previewToken.current !== null) {
      stopSoloSpanPreview(previewToken.current);
    } else {
      setPlayingId(null);
    }
  }, [isPlaying, playingId]);

  useEffect(
    () => () => {
      if (previewToken.current !== null) {
        stopSoloSpanPreview(previewToken.current);
      }
    },
    [],
  );

  const hear = useCallback((id: string) => {
    const store = useDawStore.getState();
    if (store.isPlaying && previewToken.current !== null) {
      store.setIsPlaying(false);
      return;
    }
    const start =
      store.project?.transcript?.utterances
        .filter((row) => row.track_id === id)
        .map(utteranceSeekSec)
        .find((sec) => sec !== null) ?? 0;
    const preview = startSoloSpanPreview({
      trackId: id,
      start,
      end: start + HEAR_SEC,
      onStop: () => {
        previewToken.current = null;
        setPlayingId(null);
      },
    });
    if (preview.status === "disabled") {
      store.announceStatus(preview.reason, { tone: "error" });
      return;
    }
    previewToken.current = preview.token;
    setPlayingId(id);
  }, []);

  const cancelSplit = useCallback(
    (operation: SplitOperation, jobId: string) => {
      void cancelPipelineRun(jobId).catch(() => {
        const { request } = operation;
        if (
          !ownsSplit(request) ||
          splitOperations.current.get(request.trackId) !== operation
        )
          return;
        operation.state = { kind: "running", jobId };
        useDawStore
          .getState()
          .announceStatus(toastCopy("prepare.cancelSplitFailed"), {
            tone: "error",
          });
      });
    },
    [],
  );

  const finishAppliedSplit = useCallback(
    async (
      request: SplitRequest,
      operation: SplitOperation,
      jobId: string,
      result: SplitSpeakersResult,
    ): Promise<boolean> => {
      const owns = () =>
        splitOperations.current.get(request.trackId) === operation &&
        ownsSplit(request);
      await refreshDocumentProject(request.projectPath);
      if (!owns()) return false;
      const after = useDawStore.getState();
      after.announceStatus(splitSpeakersDoneCopy(result, request.label), {
        undo: result.history_head_id,
      });
      if (result.history_head_id) {
        splitUndos.current.set(request.trackId, result.history_head_id);
      }
      setPreviews((current) => without(current, request.trackId));
      setSplitPanelOpen(false);
      setActiveSplitTrackId(null);
      after.markJobResultsSpoken([jobId]);
      resumed.current.delete(request.trackId);
      return true;
    },
    [],
  );

  const startSplit = useCallback(
    async (request: SplitRequest): Promise<boolean> => {
      if (!ownsSplit(request)) return false;
      const {
        projectPath: path,
        trackId,
        speakerCount,
        names: reqNames,
        enrollment,
        mode,
        signature,
      } = request;
      if (splitOperations.current.has(trackId)) return false;
      if (!latest.current.tracks.some((track) => track.id === trackId))
        return false;
      pendingSplits.current.delete(trackId);
      retrySplits.current.delete(trackId);
      const operation: SplitOperation = {
        request,
        state: { kind: "starting" },
      };
      splitOperations.current.set(trackId, operation);
      const ownsOperation = () =>
        ownsSplit(request) &&
        splitOperations.current.get(trackId) === operation;
      setSplitFailed((current) => without(current, trackId));
      setSplitNeeds((current) => without(current, trackId));
      setSplitting((current) => ({
        ...current,
        [trackId]: { mode, detail: "Starting" },
      }));
      const scope = projectScopedSignal(path);
      let jobId: string | null = null;
      try {
        const job = await startSplitSpeakersJob(path, {
          trackId,
          speakerCount,
          names: reqNames,
          enrollment,
          dryRun: mode === "preview",
        });
        jobId = job.id;
        const cancelled = operation.state.kind === "cancelling";
        operation.state = cancelled
          ? { kind: "cancelling-job", jobId: job.id }
          : { kind: "running", jobId: job.id };
        if (cancelled) cancelSplit(operation, job.id);
        if (!ownsOperation()) return false;
        const store = useDawStore.getState();
        store.expectJobResult(job.id);
        seedStudioJob(job);
        const done = await followJobToOk(
          job.id,
          mode === "preview" ? "Preview failed" : "Split failed",
          { signal: scope.signal },
        );
        if (!ownsOperation()) return false;
        if (mode === "preview") {
          const preview = parseSplitSpeakersPreviewResult(done.result);
          if (preview == null) {
            throw new Error(
              "The preview finished without returning speaker turns",
            );
          }
          setPreviews((current) => ({
            ...current,
            [trackId]: { result: preview, signature },
          }));
          useDawStore.getState().markJobResultsSpoken([job.id]);
          resumed.current.delete(trackId);
          return true;
        }
        const result = parseSplitSpeakersResult(done.result);
        if (result == null) {
          throw new Error("The split finished without saying what it made");
        }
        return await finishAppliedSplit(request, operation, job.id, result);
      } catch (error) {
        if (jobId !== null) useDawStore.getState().settleJobResult(jobId);
        if (!ownsOperation()) return false;
        if (mode === "apply" && error instanceof JobCancelledError) {
          const committed = parseSplitSpeakersResult(error.job.result);
          if (committed != null) {
            return await finishAppliedSplit(
              request,
              operation,
              error.job.id,
              committed,
            );
          }
        }
        if (
          operation.state.kind === "cancelling" ||
          operation.state.kind === "cancelling-job"
        )
          return false;
        if (isAbortError(error) || error instanceof JobCancelledError)
          return false;
        if (isModelNeeded(error) && !resumed.current.has(trackId)) {
          pendingSplits.current.set(trackId, { request, model: error.model });
          setSplitNeeds((current) => ({ ...current, [trackId]: error.model }));
          stopFor(error.model);
        } else if (isModelNeeded(error)) {
          resumed.current.delete(trackId);
          setSplitFailed((current) => ({
            ...current,
            [trackId]: notDownloadedLine(error.model),
          }));
        } else {
          resumed.current.delete(trackId);
          retrySplits.current.set(trackId, request);
          setSplitFailed((current) => ({
            ...current,
            [trackId]: plainError(errorMessage(error)),
          }));
        }
        return false;
      } finally {
        scope.dispose();
        if (ownsOperation()) {
          if (
            operation.state.kind === "cancelling" ||
            operation.state.kind === "cancelling-job"
          )
            resumed.current.delete(trackId);
          splitOperations.current.delete(trackId);
          setSplitting((current) => without(current, trackId));
        }
      }
    },
    [stopFor, cancelSplit, finishAppliedSplit],
  );
  startSplitRef.current = startSplit;

  const openSplitPanel = useCallback((trackId?: string) => {
    const eligible = splittableTracksOf(
      latest.current.tracks,
      latest.current.mayManage,
    );
    const chosen =
      trackId && eligible.some((t) => t.id === trackId)
        ? trackId
        : (eligible[0]?.id ?? null);
    if (!chosen) return;
    setActiveSplitTrackId(chosen);
    setSplitPanelOpen(true);
  }, []);

  const closeSplitPanel = useCallback(() => {
    setSplitPanelOpen(false);
  }, []);

  const runSplitRequest = useCallback(
    (opts: {
      trackId: string;
      speakerCount: number;
      names: string[] | null;
      enrollment: Record<string, Array<[number, number]>> | null;
      mode: "preview" | "apply";
    }) => {
      const { projectPath: path, tracks: all } = latest.current;
      const track = all.find((candidate) => candidate.id === opts.trackId);
      if (!track) return;
      void startSplit({
        projectPath: path,
        projectEpoch: useDawStore.getState().projectEpoch,
        trackId: opts.trackId,
        speakerCount: opts.speakerCount,
        names: opts.names,
        enrollment: opts.enrollment,
        mode: opts.mode,
        label: track.speaker?.trim() || track.label || opts.trackId,
        signature: splitDraftSignature(
          opts.trackId,
          opts.speakerCount,
          opts.names,
          opts.enrollment,
        ),
      });
    },
    [startSplit],
  );

  const retryTrackSplit = useCallback(
    (trackId: string) => {
      const pending = pendingSplits.current.get(trackId);
      const retry = retrySplits.current.get(trackId);
      const request = pending?.request ?? retry;
      if (request) void startSplit(request);
    },
    [startSplit],
  );

  const projectEpoch = useDawStore((s) => s.projectEpoch);
  useEffect(() => {
    const pending = pendingSplits.current;
    const operations = splitOperations.current;
    const retries = retrySplits.current;
    drainingSplits.current = null;
    setSplitNeeds({});
    setSplitFailed({});
    setSplitting({});
    setPreviews({});
    setSplitPanelOpen(false);
    setActiveSplitTrackId(null);
    pendingSplits.current.clear();
    splitOperations.current.clear();
    retrySplits.current.clear();
    resumed.current.clear();
    clear();
    return () => {
      drainingSplits.current = null;
      pending.clear();
      operations.clear();
      retries.clear();
    };
  }, [projectPath, projectEpoch, clear]);

  // The split's own progress, from the job the Activity chip follows.
  const shownSplitting: Keyed<ActiveSplitProgress> = Object.fromEntries(
    Object.entries(splitting).map(([id, progress]) => {
      const state = splitOperations.current.get(id)?.state;
      const jobId =
        state?.kind === "running" || state?.kind === "cancelling-job"
          ? state.jobId
          : null;
      const job = activityJob?.id === jobId ? activityJob : null;
      const total = job?.total ?? 0;
      return [
        id,
        job && total > 0
          ? {
              mode: progress.mode,
              detail: `Finding voices · ${job.current ?? 0} of ${total}`,
              progress: (job.current ?? 0) / total,
            }
          : progress,
      ];
    }),
  );

  const moveTo = (id: string, targetId: string | undefined) => {
    const all = latest.current.tracks;
    const here = all.findIndex((track) => track.id === id);
    const to = all.findIndex((track) => track.id === targetId);
    if (here < 0 || to < 0) return;
    void executePointerCommand("track.reorder", { trackId: id, index: to });
  };

  const cancelTrackSplit = useCallback(
    (id: string) => {
      pendingSplits.current.delete(id);
      setSplitNeeds((current) => without(current, id));
      retrySplits.current.delete(id);
      const operation = splitOperations.current.get(id);
      if (!operation) {
        setSplitting((current) => without(current, id));
      } else if (operation.state.kind === "starting") {
        operation.state = { kind: "cancelling" };
      } else if (operation.state.kind === "running") {
        const { jobId } = operation.state;
        operation.state = { kind: "cancelling-job", jobId };
        cancelSplit(operation, jobId);
      }
    },
    [cancelSplit],
  );

  const actions: SourceActions = {
    onName: (id, name) => {
      const toast = useDawStore.getState().feedbackToast;
      if (toast?.undo && toast.undo === splitUndos.current.get(id)) {
        useDawStore.getState().dropFeedbackUndo(toast.id);
      }
      landed.current.delete(id);
      if (!seenNames.current.has(id)) {
        const track = latest.current.tracks.find((t) => t.id === id);
        const seen = namesShown(track, { label: name, speaker: name });
        if (seen) seenNames.current.set(id, seen);
      }
      setNames((current) => ({ ...current, [id]: name }));
      window.clearTimeout(timers.current.get(id)?.timer);
      timers.current.set(id, {
        name,
        timer: window.setTimeout(() => {
          timers.current.delete(id);
          saveName(id, name);
        }, NAME_SAVE_MS),
      });
    },
    onRemove: (id) => runPointerCommand("track.remove", { trackId: id }),
    onMerge: (id, intoId) =>
      runPointerCommand("track.mergeLane", {
        trackId: id,
        intoTrackId: intoId,
      }),
    onHear: hear,
    onSplit: openSplitPanel,
    onCancelSplit: cancelTrackSplit,
    onRetry: (id) => {
      if (splitFailed[id] || pendingSplits.current.has(id)) retryTrackSplit(id);
      else runPointerCommand("media.import", { trackId: id });
    },
    onDetails: (id) => {
      const cause = splitFailed[id];
      if (cause) useDawStore.getState().announceStatus(cause);
    },
    onReplace: (id) => runPointerCommand("media.import", { trackId: id }),
    onDropAudio: canIngest
      ? (id, dropped) => {
          const { announceStatus } = useDawStore.getState();
          if (dropped.length > 1) {
            announceStatus(toastCopy("prepare.dropMultipleOnCard"));
            return;
          }
          const files = mediaFilesFromDrop(dropped);
          if (files.length === 0) {
            announceStatus(toastCopy("prepare.dropNonAudioOnCard"));
          } else {
            void ingestFiles(files, { kind: "track", id });
          }
        }
      : undefined,
    onMove: (id, direction) => {
      const mine = sourceTracks(latest.current.tracks);
      const at = mine.findIndex((track) => track.id === id);
      moveTo(id, mine[direction === "up" ? at - 1 : at + 1]?.id);
    },
    onReorder: moveTo,
  };

  return {
    actions,
    names,
    splitting: shownSplitting,
    splitFailed,
    splitNeeds,
    playingId,
    previews,
    splitPanelOpen,
    activeSplitTrackId,
    setActiveSplitTrackId,
    openSplitPanel,
    closeSplitPanel,
    runSplitRequest,
    cancelTrackSplit,
  };
}
