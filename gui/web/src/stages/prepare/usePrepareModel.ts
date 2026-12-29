import { useEffect, useMemo, useRef, useState } from "react";
import { useShallow } from "zustand/react/shallow";
import {
  executePointerCommand,
  runPointerCommand,
} from "../../commands/pointer";
import { offerStageHandoff } from "../../commands/stageHandoff";
import { usePipelineWorkingSet } from "../../hooks/usePipelineWorkingSet";
import { ingestFiles, pickAudioFiles } from "../../ingest/ingestFiles";
import { canIngestMedia, canManageProjects } from "../../shareMode";
import { useDawStore } from "../../state/dawStore";
import { mediaKeyOf } from "../../state/jobMedia";
import type { TrackView } from "../../types/project";
import { errorMessage } from "../../utils/apiError";
import { getByPath } from "../../utils/configPath";
import { isPipelineKindJob, isPipelineRunning } from "../../utils/pipeline";
import { jobFailureLine } from "../../utils/pipelineProgress";
import { toastCopy } from "../../utils/toastCatalog";
import type { AdvancedStepsProps } from "./AdvancedSteps";
import {
  advancedGroups,
  paramPath,
  stagedLanguage,
  withParam,
  withStepSwitch,
} from "./advancedModel";
import type { StoppedRun } from "./agentRun";
import { takeSoundScanStartFailure } from "./applySoundScanStart";
import type { PrepareViewProps } from "./PrepareView";
import {
  enrichCleanRowWithAutoEditLink,
  firstRestorableTrackAutoEditTrackId,
} from "./prepareAutoEditLinks";
import { readyRows, readySummary } from "./prepareMappers";
import {
  languagePlanOf,
  planNote,
  type RerunPlan,
  reuseNote,
} from "./preparePlan";
import {
  countSourceFiles,
  hasMedia,
  prepareSessions,
  sourceTracks,
  trackLabel,
  transcriptIndex,
} from "./prepareSessions";
import {
  handoffProps,
  handoffStage,
  prepareHandoff,
  preparePhase,
} from "./prepareSettings";
import type { ReadyActionArgs, ReadyRowId } from "./ReadyList";
import type { SplitSpeakersEntryProps } from "./SplitSpeakersPanel";
import {
  readSoundScanStart,
  SOUND_SCAN_PATH,
  SOUND_SCAN_STEP,
  soundScanTime,
  writeSoundScanStart,
} from "./soundScan";
import { splittableTracksOf } from "./splitSpeakersModel";
import { useCleanup } from "./useCleanup";
import { useJobCoverage } from "./useJobCoverage";
import { useKeptWords } from "./useKeptWords";
import { useLanguageStatus } from "./useLanguageStatus";
import { usePrepareDrop } from "./usePrepareDrop";
import { usePrepareRun } from "./usePrepareRun";
import { usePrepareSources } from "./usePrepareSources";
import { useVocabulary } from "./useVocabulary";

type PrepareModel = {
  view: PrepareViewProps;
  splitSpeakers: SplitSpeakersEntryProps;
  advanced: {
    open: boolean;
    onClose: () => void;
    props: AdvancedStepsProps;
  };
};

/**
 * "Split speakers…" elsewhere sets a track to look at: scroll to its card
 * once, and let go of it when the person leaves Prepare.
 */
function usePrepareFocus(trackId: string | null, ready: boolean): void {
  const done = useRef<string | null>(null);
  useEffect(() => {
    if (!trackId || !ready || done.current === trackId) return;
    const card = document.querySelector<HTMLElement>(
      `[data-source-id="${CSS.escape(trackId)}"]`,
    );
    if (!card) return;
    done.current = trackId;
    card.scrollIntoView?.({ block: "center" });
    card.focus({ preventScroll: true });
  }, [trackId, ready]);
  useEffect(
    () => () => useDawStore.getState().setPrepareFocusTrackId(null),
    [],
  );
}

const NO_ROWS: ReadonlySet<ReadyRowId> = new Set();
const NO_TRACKS: readonly TrackView[] = [];

export function usePrepareModel(): PrepareModel {
  const {
    project,
    projectPath,
    guestMode,
    shareCapabilities,
    pipelineJob,
    setupWaiting,
    activityJob,
    ingestBusy,
    ingestFileCount,
    isPlaying,
    openStage,
    focusTrackId,
  } = useDawStore(
    useShallow((s) => ({
      project: s.project,
      projectPath: s.projectPath,
      guestMode: s.guestMode,
      shareCapabilities: s.shareCapabilities,
      pipelineJob: s.pipelineJob,
      setupWaiting: s.setupWaitingProject === s.projectPath,
      activityJob: s.activityJob,
      ingestBusy: s.ingestBusy,
      ingestFileCount: s.ingestFileCount,
      isPlaying: s.isPlaying,
      openStage: s.openStage,
      focusTrackId: s.prepareFocusTrackId,
    })),
  );
  const canIngest = canIngestMedia(projectPath, guestMode, shareCapabilities);
  const mayManage = canManageProjects(projectPath);
  const allTracks = project?.tracks;
  const job = isPipelineKindJob(pipelineJob) ? pipelineJob : null;
  const running = isPipelineRunning(job ?? undefined);
  const waitingForSetup = setupWaiting && !running;

  const { isKept, keepWords } = useKeptWords(projectPath);
  const { transcribed } = useMemo(
    () => transcriptIndex(project?.transcript?.utterances, allTracks, isKept),
    [project?.transcript, allTracks, isKept],
  );
  const workingSet = usePipelineWorkingSet(projectPath, true);
  const languageStatus = useLanguageStatus(
    projectPath,
    workingSet.cfg ? stagedLanguage(workingSet.cfg.config) : null,
    job && !running ? `${job.id}:${job.status}` : "",
  );
  const redoStatus =
    running || !workingSet.cfg?.enabled_steps.includes("transcribe_tracks")
      ? null
      : languageStatus;
  const sourcesNow = sourceTracks(allTracks ?? []);
  const untranscribed = sourcesNow.filter((t) => !transcribed.has(t.id));
  const mediaKey = mediaKeyOf(sourcesNow);

  const jobCoversMedia = useJobCoverage(job?.id ?? null, mediaKey);

  const run = usePrepareRun({
    projectPath,
    workingSet,
    untranscribed: untranscribed.length,
    transcribed: sourcesNow.length - untranscribed.length,
    mediaKey,
    ingestBusy,
    canRun: canIngest && !waitingForSetup,
    languageStatus,
    nameOf: (id) => {
      const track = allTracks?.find((t) => t.id === id);
      return track ? track.speaker?.trim() || trackLabel(track) : id;
    },
    onKeepFixes: (ids) =>
      keepWords(
        (allTracks ?? []).filter(
          (track) => track.transcript_stale && ids.includes(track.id),
        ),
      ),
  });
  const sourceState = usePrepareSources({
    projectPath,
    tracks: allTracks ?? NO_TRACKS,
    activityJob,
    isPlaying,
    canIngest,
    mayManage,
  });
  const { cleanup, cleanupDisabledReason, onCleanup } = useCleanup(workingSet);
  const vocabulary = useVocabulary(
    projectPath,
    job && !running ? `${job.id}:${job.status}` : "",
  );
  const drop = usePrepareDrop(canIngest);

  const [skippedRows, setSkippedRows] =
    useState<ReadonlySet<ReadyRowId>>(NO_ROWS);
  const [soundScanStart, setSoundScanStart] = useState(readSoundScanStart);
  const newTracks = untranscribed.filter(hasMedia);
  const planWaits =
    canIngest &&
    !ingestBusy &&
    newTracks.length > 0 &&
    sourcesNow.length > newTracks.length &&
    !jobCoversMedia;
  const planShown =
    planWaits &&
    !running &&
    !run.starting &&
    !run.waiting &&
    !waitingForSetup &&
    !run.model &&
    !run.keepFixes &&
    !run.startError;
  if (!planShown && skippedRows.size > 0) setSkippedRows(NO_ROWS);

  const tracks = (allTracks ?? []).map((track) => {
    const speaker = sourceState.names[track.id];
    return speaker === undefined ? track : { ...track, speaker };
  });
  const cardSplitNeeds =
    sourceState.splitPanelOpen && sourceState.activeSplitTrackId
      ? Object.fromEntries(
          Object.entries(sourceState.splitNeeds).filter(
            ([id]) => id !== sourceState.activeSplitTrackId,
          ),
        )
      : sourceState.splitNeeds;
  const sessions = prepareSessions({
    tracks,
    transcribed,
    mayManage,
    ingestBusy,
    playingId: sourceState.playingId,
    splitting: sourceState.splitting,
    splitFailed: sourceState.splitFailed,
    splitNeeds: cardSplitNeeds,
    job,
    newTrackIds: planShown ? new Set(newTracks.map((t) => t.id)) : undefined,
  });
  const [splitFocusCount, setSplitFocusCount] = useState(0);
  const { openSplitPanel } = sourceState;
  const openSplitFromFocus =
    focusTrackId && sessions.length > 0 ? focusTrackId : null;
  useEffect(() => {
    if (!openSplitFromFocus) return;
    openSplitPanel(openSplitFromFocus);
    setSplitFocusCount((c) => c + 1);
    useDawStore.getState().setPrepareFocusTrackId(null);
  }, [openSplitFromFocus, openSplitPanel]);
  usePrepareFocus(focusTrackId, sessions.length > 0);
  useEffect(() => {
    if (!takeSoundScanStartFailure(projectPath)) return;
    useDawStore
      .getState()
      .announceStatus(toastCopy("prepare.soundScanStartUnconfirmed"), {
        tone: "error",
      });
  }, [projectPath]);
  const sourceCount = sessions.reduce(
    (sum, one) => sum + one.sources.length,
    0,
  );
  const cfg = workingSet.cfg;
  const nameOfTrack = (id: string) => {
    const track = tracks.find((t) => t.id === id);
    return track ? track.speaker?.trim() || trackLabel(track) : id;
  };
  const languagePlan = planShown
    ? languagePlanOf(
        redoStatus,
        new Set(sourcesNow.map((t) => t.id)),
        new Set(newTracks.map((t) => t.id)),
      )
    : null;
  const scanTime =
    cfg?.enabled_steps.includes(SOUND_SCAN_STEP) &&
    getByPath(cfg.config, SOUND_SCAN_PATH) === true &&
    sourcesNow.length > 0 &&
    sourcesNow.every((t) => t.duration_sec != null)
      ? soundScanTime(
          sourcesNow.reduce((sum, t) => sum + (t.duration_sec ?? 0), 0),
        )
      : null;
  const plan: RerunPlan | null = planShown
    ? {
        newNames: newTracks.map((t) => nameOfTrack(t.id)),
        newFileCount: countSourceFiles(newTracks),
        replaced: newTracks.filter((t) => t.transcript_stale).length,
        kept:
          sourcesNow.length - newTracks.length - (languagePlan?.restale ?? 0),
        ...(languagePlan?.restale
          ? {
              restale: {
                count: languagePlan.restale,
                language: languagePlan.language,
              },
            }
          : {}),
        ...(languagePlan?.handFixes
          ? { handFixes: { language: languagePlan.handFixes } }
          : {}),
        skipped: skippedRows,
        settings: cfg,
        settingsError: workingSet.loadError,
        soundScanTime: scanTime,
      }
    : null;
  const rows = enrichCleanRowWithAutoEditLink(
    readyRows({
      sourceCount,
      fileCount: countSourceFiles(sourcesNow),
      enabledSteps: cfg?.enabled_steps,
      ingestBusy,
      transcribed: sourceCount > 0 && untranscribed.length === 0,
      jobCoversMedia,
      starting: run.starting,
      waiting: run.waiting,
      waitingForSetup,
      startError: run.startError,
      job,
      pendingSuggestions: project?.edit_impact.pending_review_count ?? 0,
      model: run.model ?? (waitingForSetup ? run.setupModel : null),
      approximateTiming: run.approximateTiming,
      wordTimingUnsupported: run.wordTimingUnsupported,
      keepFixes: run.keepFixes,
      plan,
      soundScanTime: scanTime,
    }),
    project,
  );
  const stoppedRun: StoppedRun | undefined =
    !planShown &&
    !run.starting &&
    !run.waiting &&
    !waitingForSetup &&
    !run.model &&
    !run.keepFixes &&
    !run.startError &&
    !(job?.agent_run && job.steps.length === 0) &&
    (job?.status === "error" || job?.status === "cancelled")
      ? {
          status: job.status === "cancelled" ? "cancelled" : "error",
          // Spoken, so the same plain words as the job's other lines.
          error:
            job.error &&
            (jobFailureLine({ ...job, message: job.error }) ?? null),
          ...(job.agent_run ? { retry: false } : {}),
        }
      : undefined;
  const { phase, failure } = preparePhase({
    sources: sourceCount,
    ingestBusy,
    checking: run.starting && job === null,
    model: run.model,
    waiting: run.waiting,
    waitingForSetup,
    plan: planShown,
    stoppedRun,
    rows,
  });
  const target = prepareHandoff({
    pendingReviewCount: project?.edit_impact.pending_review_count ?? 0,
    newAudio: planShown,
  });
  const processNewAudio = () => {
    if (!cfg) return;
    const skipped = skippedRows;
    setSkippedRows(NO_ROWS);
    void run.run("run", false, undefined, skipped);
  };

  const onRowAction = (...[row, action, outcome]: ReadyActionArgs) => {
    switch (action) {
      case "skip":
      case "include":
        setSkippedRows((current) => {
          const next = new Set(current);
          if (action === "skip") next.add(row);
          else next.delete(row);
          return next;
        });
        break;
      case "get-word-timing":
        if (run.approximateTiming)
          run.awaitAligner(run.approximateTiming, outcome);
        break;
      case "try-again":
        run.tryAgain();
        break;
      case "keep-fixes":
        run.keepMyFixes();
        break;
      case "replace":
        run.replaceFixes();
        break;
      case "inspect-auto-edits": {
        const trackId = firstRestorableTrackAutoEditTrackId(project);
        if (trackId) {
          const daw = useDawStore.getState();
          daw.setSelection({ kind: "track", trackId }, null);
          daw.setInspectorOpen(true);
        }
        void executePointerCommand("stage.edit");
        break;
      }
      default:
        break;
    }
  };

  const [advancedOpen, setAdvancedOpen] = useState(false);
  const [selectedStep, setSelectedStep] = useState<string | undefined>();
  const busyRow = rows.find((row) => row.state === "running");
  const failed = (error: unknown) =>
    useDawStore
      .getState()
      .announceStatus(
        toastCopy("prepare.saveSettingsFailed", errorMessage(error)),
        {
          tone: "error",
        },
      );
  const advancedProps: AdvancedStepsProps = {
    groups: cfg ? advancedGroups(cfg, job, { soundScanStart }, redoStatus) : [],
    selectedId: selectedStep,
    running: running
      ? { title: busyRow?.title ?? "Getting ready", detail: busyRow?.detail }
      : undefined,
    onSelect: setSelectedStep,
    onBack: () => setSelectedStep(undefined),
    onToggle: (id, enabled) =>
      void workingSet
        .update((current) => withStepSwitch(current, id, enabled))
        .catch(failed),
    onParam: (stepId, paramId, value) => {
      const path = paramPath(stepId, paramId);
      if (!path) return;
      void workingSet
        .update((current) => ({
          config: withParam(current.config, path, value),
        }))
        .catch(failed);
    },
    onPersonal: (stepId, on) => {
      if (stepId !== SOUND_SCAN_STEP) return;
      writeSoundScanStart(on);
      setSoundScanStart(on);
    },
    onReset: (stepId, paramId) => {
      const path = paramPath(stepId, paramId);
      if (!path) return;
      const fallback = cfg ? getByPath(cfg.defaults, path) : undefined;
      const value =
        typeof fallback === "number" || typeof fallback === "string"
          ? fallback
          : "auto";
      void workingSet
        .update((current) => ({
          config: withParam(current.config, path, value),
        }))
        .catch(failed);
    },
    runDisabledReason: waitingForSetup ? "Waiting for setup" : undefined,
    onRunFromHere: (id) => {
      setAdvancedOpen(false);
      if (id === "transcribe_tracks") run.retranscribe();
      else void run.run("run", false, id);
    },
    onCancel: () => void run.cancel(),
  };

  const view: PrepareViewProps = {
    phase,
    sessions,
    rows,
    readySummary: readySummary(rows, planShown, stoppedRun),
    readyNote: plan
      ? planNote(plan)
      : job && !running && jobCoversMedia
        ? reuseNote(job)
        : undefined,
    // No field until the saved list is in: a term typed before it would be dropped.
    terms: vocabulary.ready ? vocabulary.terms : undefined,
    onTermsChange: vocabulary.onTermsChange,
    reservedChars: vocabulary.reservedChars,
    needsRetranscribe: !waitingForSetup && vocabulary.needsRetranscribe,
    onRetranscribe: run.retranscribe,
    cleanup,
    cleanupDisabledReason,
    onCleanup,
    handoff:
      planShown && !cfg
        ? {
            label: target.label,
            stage: handoffStage(target.target),
            disabledReason: workingSet.loadError
              ? "Open Advanced to try loading saved steps again"
              : "Loading saved steps",
          }
        : handoffProps(phase, target),
    addCount: ingestBusy && ingestFileCount > 0 ? ingestFileCount : undefined,
    dropActive: drop.active,
    dropCount: drop.count,
    failure,
    sourceActions: {
      ...sourceState.actions,
      onSplit: (id) => {
        useDawStore.getState().setPrepareFocusTrackId(null);
        sourceState.actions.onSplit(id);
        setSplitFocusCount((c) => c + 1);
      },
    },
    onImport: () => {
      void pickAudioFiles(true).then((files) => {
        if (files.length > 0) void ingestFiles(files, { kind: "new" });
      });
    },
    onRecord: () => runPointerCommand("stage.record"),
    onAdvanced: () => {
      if (!cfg && workingSet.loadError) workingSet.reload();
      setSelectedStep(undefined);
      setAdvancedOpen(true);
    },
    onRowAction,
    onHandoff: () =>
      target.target === "process"
        ? processNewAudio()
        : openStage(target.target),
  };
  const { handoff, onHandoff } = view;
  const runHandoff = useRef(onHandoff);
  useEffect(() => {
    runHandoff.current = onHandoff;
  });
  useEffect(
    () =>
      offerStageHandoff({
        disabledReason: handoff.disabledReason,
        run: () => runHandoff.current(),
      }),
    [handoff.disabledReason],
  );
  const splittableTracks = useMemo(
    () => splittableTracksOf(tracks, mayManage),
    [tracks, mayManage],
  );
  return {
    view,
    splitSpeakers: {
      tracks: splittableTracks,
      open: sourceState.splitPanelOpen,
      activeTrackId: sourceState.activeSplitTrackId,
      focusRequestCount: splitFocusCount,
      splitting: sourceState.splitting,
      splitFailed: sourceState.splitFailed,
      splitNeeds: sourceState.splitNeeds,
      previews: sourceState.previews,
      pipelineBusy: running,
      onSelectTrack: sourceState.setActiveSplitTrackId,
      onOpen: (trackId?: string) => {
        sourceState.openSplitPanel(trackId);
        setSplitFocusCount((c) => c + 1);
      },
      onClose: sourceState.closeSplitPanel,
      onRun: sourceState.runSplitRequest,
      onCancel: sourceState.cancelTrackSplit,
    },
    advanced: {
      open: advancedOpen,
      onClose: () => setAdvancedOpen(false),
      props: advancedProps,
    },
  };
}
