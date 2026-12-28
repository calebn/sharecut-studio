import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";
import { useShallow } from "zustand/react/shallow";
import { proposeSocialClips, undoHistory } from "../../api";
import { runPointerCommand } from "../../commands/pointer";
import {
  type DocumentScope,
  documentScope,
} from "../../document/authorityState";
import { useTranscriptDetail } from "../../document/useTranscriptDetail";
import { primaryAutoEditSelection } from "../../edit/trackAutoEdits";
import { useHasFeature } from "../../extensions/FeaturesContext";
import { FEATURE_SHARE_UI_MENU } from "../../extensions/features";
import { useNowSec } from "../../hooks/useNowSec";
import { useStaleRenderBreakdown } from "../../hooks/useStaleRenderBreakdown";
import { useSystemShareUrl } from "../../hooks/useSystemShareUrl";
import { useViewportClass } from "../../hooks/useViewportClass";
import { hostFileAccess } from "../../services/hostFileAccess";
import { useOfflineAttention } from "../../services/offlineQueue/offlineAttention";
import { canApplyPass12 } from "../../shareMode";
import { DawSession } from "../../stages/deliver/DawSession";
import type { NamedExportFiles } from "../../stages/deliver/deliverFiles";
import {
  type Chapter,
  type Clip,
  type ExportRequest,
  exportBlocker,
  exportRequest,
} from "../../stages/deliver/deliverLogic";
import { listenFactsOf } from "../../stages/deliver/outputFacts";
import type { OptionalOutputId } from "../../stages/deliver/outputLogic";
import { shareCopyKey, shareRowsOf } from "../../stages/deliver/shareLogic";
import { useDeliverExportStatus } from "../../stages/deliver/useDeliverExportStatus";
import { useDawStore } from "../../state/dawStore";
import { StatusRow } from "../../system/StatusRow";
import { lowConfidenceStops } from "../../transcript/lowConfidence";
import type { LoudnessId } from "../../types/pipeline";
import type { HistoryEntryId } from "../../types/project";
import { useCommand } from "../../ui/useCommand";
import { isChapterRefusal } from "../../utils/apiError";
import { shownTitle } from "../../utils/clipTitle";
import { toastCopy } from "../../utils/toastCatalog";
import { mediaSignature } from "../../waveform/mediaRef";
import { ListenLinkRow } from "../frame/invite/ListenLinkRow";
import { useBounceRun } from "./bounceRunnerContext";
import { DeliverFeedScope } from "./DeliverFeedScope";
import {
  type DeliverPage,
  patchDeliverDraft,
  sendDeliverEdit,
  useDeliverDraft,
} from "./deliverDraft";
import {
  exportOptionsOf,
  exportStateOf,
  wholeExportStateOf,
} from "./deliverExport";
import {
  exportVisitPending,
  playFrom,
  runFix,
  saveChapterOp,
  saveClipOp,
} from "./deliverHostOps";
import {
  chapterOps,
  chaptersOf,
  clipOps,
  clipsOf,
  clipWordsOf,
  deliverFacts,
  deliverPeakFacts,
  editHeadOf,
  fixRoute,
  sameChapters,
  sameClips,
} from "./deliverModel";
import { listenVerbOf, shareOptionsOf } from "./deliverShare";
import { makeSkipOutputHandler } from "./deliverSkipHandler";
import { useExportFlow } from "./exportFlowContext";
import { openFeedSource } from "./feedSource";
import { HostBody } from "./HostBody";
import { hostStateOf, type LoadFailure } from "./hostModels";
import { useShareFlow } from "./shareFlowContext";
import { namedExportFiles, useDeliverFiles } from "./useDeliverFiles";
import { useEpisodePeaks } from "./useEpisodePeaks";
import { useStallAnnouncement } from "./useStallAnnouncement";
import { useTranscriptFlow } from "./useTranscriptFlow";
import { useTypingHold } from "./useTypingHold";

export type DeliverStageProps = {
  loadFailure?: LoadFailure | null;
};

let liveHosts = 0;

const HOST_SKIPPABLE: readonly OptionalOutputId[] = [
  "chapters",
  "listen",
  "feed",
  "clips",
];

const DELIVER_COMMANDS = new Set([
  "AddChapter",
  "UpdateChapter",
  "DeleteChapter",
  "UpdateSocialClip",
  "UpdateSocialClipDetails",
  "DeleteSocialClip",
]);

function DeliverStageAdapter({ loadFailure }: DeliverStageProps) {
  const {
    project,
    projectPath,
    projectEpoch,
    selection,
    exportRequested,
    setExportRequested,
  } = useDawStore(
    useShallow((s) => ({
      project: s.project,
      projectPath: s.projectPath,
      projectEpoch: s.projectEpoch,
      selection: s.selection,
      exportRequested: s.chrome.exportRequested,
      setExportRequested: s.setExportRequested,
    })),
  );
  const wordDetail = useTranscriptDetail();
  const exportFlow = useExportFlow();
  const { reload: reloadExportSettings, start: startExport } = exportFlow;
  const bouncing = useBounceRun().kind === "running";
  const shareFlow = useShareFlow();
  const canShareLink = useSystemShareUrl();
  const shareOffered = useHasFeature(FEATURE_SHARE_UI_MENU);
  const nowSec = useNowSec(exportFlow.run.kind === "running");
  const announceStatus = useDawStore((s) => s.announceStatus);
  const inviteOpen = useDawStore((s) => s.openSheet === "invite");
  useStallAnnouncement(
    [
      {
        running:
          exportFlow.run.kind === "running" && !exportFlow.run.cancelling,
        tracked: exportFlow.job != null,
        lastProgressAt: exportFlow.job?.last_progress_at,
      },
    ],
    nowSec,
    (message) => announceStatus(message, { toast: false }),
  );
  const exportDoneAt =
    exportFlow.run.kind === "done" || exportFlow.run.kind === "cancelled"
      ? exportFlow.run.finishedAt
      : exportFlow.run.kind === "failed"
        ? "failed"
        : 0;
  const exportCmd = useCommand("export.deliverables");
  const shell = useViewportClass();
  const breakdown = useStaleRenderBreakdown(project);
  const shareCmd = useCommand("share.manage");
  const shareOptions = shareOptionsOf(shareFlow, {
    blockedReason: shareCmd.whenReason,
  });
  const listenToken = shareRowsOf(shareFlow.rows).listen?.token ?? null;
  const listenBlocked =
    listenToken !== null &&
    shareFlow.blockedKey === shareCopyKey("link", listenToken);
  const prevListenBlocked = useRef(false);
  useEffect(() => {
    if (listenBlocked && !prevListenBlocked.current && !inviteOpen) {
      useDawStore.getState().setDeliverView({
        open: "listen",
        pageOpen: true,
        personOpened: true,
        fromFeed: false,
        origin: null,
      });
    }
    prevListenBlocked.current = listenBlocked;
  }, [listenBlocked, inviteOpen]);
  const offline = useOfflineAttention(projectPath);
  const state = hostStateOf(project, loadFailure);

  const draft = useDeliverDraft(projectPath);
  const seedKey = `${state === "ready"}|${draft.epoch}`;
  const docChapters = project?.chapters;
  const docClips = project?.social_clips;
  const seed = useMemo(
    () => ({
      key: seedKey,
      chapters: chaptersOf(docChapters ?? []),
      clips: clipsOf(docClips ?? []),
    }),
    [seedKey, docChapters, docClips],
  );
  const page = draft.page?.key === seedKey ? draft.page : seed;
  const refused = offline.conflicts.filter(
    (c) =>
      c.kind === "refused" &&
      !c.dismissed &&
      DELIVER_COMMANDS.has(c.command.type) &&
      c.command.created_at >= draft.since &&
      c.command.created_at > draft.ackedAt,
  );
  const unsaved = draft.unsaved || refused.length > 0;
  const settling =
    draft.pending > 0 ||
    unsaved ||
    !offline.loaded ||
    offline.pending > 0 ||
    offline.settling;

  const wantedSettings = useRef<number | null>(null);
  useEffect(() => {
    wantedSettings.current = reloadExportSettings();
  }, [reloadExportSettings]);
  const exportBlockedReason =
    exportCmd.whenReason ??
    (draft.pending > 0 || offline.pending > 0
      ? "Saving your changes first."
      : unsaved
        ? "Some chapter or clip changes are not saved."
        : undefined);
  const chosenFormats = exportFlow.selected;
  const episodeSettings = useMemo(
    () => ({
      formats: chosenFormats,
      loudness: "podcast" as const,
      part: { mode: "whole" as const },
    }),
    [chosenFormats],
  );
  const edits = project ? editHeadOf(project.history) : undefined;
  const transcriptUtterances = project?.transcript?.utterances;
  const clipWords = useMemo(
    () => clipWordsOf(transcriptUtterances),
    [transcriptUtterances],
  );
  const peaks = useEpisodePeaks(
    state === "ready" ? projectPath : null,
    project?.timeline_duration_sec ?? 0,
    `${project?.history.head_id}|${mediaSignature(project)}`,
  );
  const transcriptFlow = useTranscriptFlow({
    projectPath,
    enabled: state === "ready",
    hasTranscript: project?.transcript != null,
    revision: project?.history.head_id,
  });
  const reloadTranscript = transcriptFlow.reload;
  const files = useDeliverFiles(projectPath, {
    access: hostFileAccess(),
    refreshKey: `${projectEpoch}|${project?.history.head_id}|${exportDoneAt}|${transcriptFlow.written}`,
  });
  const exportStatus = useDeliverExportStatus(
    state === "ready" ? projectPath : null,
    `${projectEpoch}|${project?.history.head_id}|${exportDoneAt}|${exportFlow.run.kind}`,
  );
  const exportRunning = exportFlow.run.kind === "running";
  const receipt = "receipt" in exportFlow.run ? exportFlow.run.receipt : null;
  const exportDone =
    exportFlow.run.kind === "done" && receipt?.kind === "canonical";
  const isPartExport = !!exportFlow.request?.range;
  const wholeReceipt = isPartExport
    ? exportFlow.completedWhole?.receipt
    : receipt;
  const namedFiles: NamedExportFiles | undefined =
    wholeReceipt?.kind === "named"
      ? namedExportFiles(wholeReceipt, files)
      : !isPartExport && exportFlow.request?.namedTarget
        ? { state: "unpublished" }
        : undefined;
  useEffect(() => {
    if (exportDone) reloadTranscript();
  }, [exportDone, reloadTranscript]);
  const exportOptions = exportOptionsOf(exportFlow);
  const { loadedGeneration, loading: initialSettingsLoading } = exportFlow;
  const settingsPending = exportVisitPending(
    wantedSettings.current,
    loadedGeneration,
    initialSettingsLoading,
  );
  const formatsBlocker =
    settingsPending || exportFlow.settings === null
      ? undefined
      : exportBlocker(episodeSettings, undefined, {
          wavAlwaysWritten: exportFlow.settings.wav,
          formats: exportOptions.formats,
        });
  const feedExportBlockedReason =
    exportBlockedReason ??
    (settingsPending
      ? exportBlocker(episodeSettings, undefined, { loading: true })
      : formatsBlocker);
  const guardedStart = useCallback(
    (
      keys: readonly string[],
      request: ExportRequest,
      ownsDraft?: () => boolean,
    ) => {
      if (
        formatsBlocker ||
        exportBlockedReason ||
        exportVisitPending(
          wantedSettings.current,
          loadedGeneration,
          initialSettingsLoading,
        )
      )
        return;
      if (ownsDraft) startExport(keys, request, ownsDraft);
      else startExport(keys, request);
    },
    [
      formatsBlocker,
      exportBlockedReason,
      loadedGeneration,
      initialSettingsLoading,
      startExport,
    ],
  );
  const currentRequest = useCallback(
    (namedTarget: LoudnessId | null) =>
      exportRequest(
        episodeSettings,
        page.clips,
        page.chapters,
        undefined,
        edits,
        namedTarget,
      ),
    [episodeSettings, page.clips, page.chapters, edits],
  );
  useEffect(() => {
    liveHosts += 1;
    return () => {
      liveHosts -= 1;
      window.setTimeout(() => {
        if (liveHosts > 0) return;
        useDawStore.getState().setExportRequested(false);
      }, 0);
    };
  }, []);
  useEffect(() => {
    const { chrome, deliverView, setDeliverView } = useDawStore.getState();
    if (chrome.exportRequested)
      setDeliverView({ open: "episode", rowFocus: deliverView.rowFocus + 1 });
  }, []);
  useEffect(() => {
    if (exportRequested && (unsaved || offline.pending > 0))
      setExportRequested(false);
  }, [exportRequested, unsaved, offline.pending, setExportRequested]);
  useEffect(() => {
    if (
      !exportRequested ||
      state !== "ready" ||
      settingsPending ||
      exportBlockedReason
    )
      return;
    setExportRequested(false);
    useDawStore.getState().setDeliverView({ open: "episode" });
    guardedStart(chosenFormats, currentRequest(exportFlow.loudness));
  }, [
    exportRequested,
    state,
    exportFlow.loudness,
    settingsPending,
    exportBlockedReason,
    setExportRequested,
    guardedStart,
    chosenFormats,
    currentRequest,
  ]);
  const removedAt = useRef(
    new Map<string, { head: HistoryEntryId; scope: DocumentScope }>(),
  );
  const [findingClips, setFindingClips] = useState(false);
  useEffect(() => {
    if (!projectPath || state !== "ready" || draft.page?.key === seedKey)
      return;
    patchDeliverDraft(projectPath, () => ({ page: seed }));
  }, [projectPath, state, draft.page, seedKey, seed]);
  const { typing, handlers: typingHandlers } = useTypingHold(page.key);
  useEffect(() => {
    if (!projectPath || settling || typing || state !== "ready") return;
    if (
      !sameChapters(page.chapters, chaptersOf(docChapters ?? [])) ||
      !sameClips(page.clips, clipsOf(docClips ?? []))
    ) {
      patchDeliverDraft(projectPath, (d) => ({ epoch: d.epoch + 1 }));
    }
  }, [projectPath, page, docChapters, docClips, settling, typing, state]);

  const commit = (patch: Partial<Pick<DeliverPage, "chapters" | "clips">>) => {
    if (projectPath)
      patchDeliverDraft(projectPath, () => ({ page: { ...page, ...patch } }));
  };
  const onChapters = (next: readonly Chapter[]) => {
    if (!projectPath) return;
    const ops = chapterOps(page.chapters, next);
    commit({ chapters: [...next] });
    sendDeliverEdit(projectPath, async (path) => {
      try {
        for (const op of ops) await saveChapterOp(path, op);
      } catch (err) {
        if (!isChapterRefusal(err)) throw err;
        useDawStore.getState().announceStatus(err.message);
        patchDeliverDraft(path, (d) => ({ epoch: d.epoch + 1 }));
      }
    });
  };
  const onClips = (next: readonly Clip[]) => {
    if (!projectPath) return;
    const ops = clipOps(page.clips, next);
    commit({ clips: next.map((c) => ({ ...c, title: shownTitle(c.title) })) });
    if (ops.length === 0) return;
    const scope = documentScope();
    const rememberRemoval = (id: string, head: HistoryEntryId | null) => {
      if (head) removedAt.current.set(id, { head, scope });
    };
    sendDeliverEdit(projectPath, async (path) => {
      for (const op of ops) await saveClipOp(path, op, rememberRemoval);
    });
  };
  const onClipRestore = (clip: Clip) => {
    if (!projectPath) return;
    const daw = useDawStore.getState();
    if (
      !canApplyPass12(daw.projectPath, daw.guestMode, daw.shareCapabilities)
    ) {
      daw.announceStatus(toastCopy("deliver.undoNeedsEditor"), {
        tone: "error",
      });
      return;
    }
    sendDeliverEdit(projectPath, async (path) => {
      const removal = removedAt.current.get(clip.id);
      removedAt.current.delete(clip.id);
      if (!removal) throw new Error("The removal has no history entry.");
      await undoHistory(path, {
        expectedHeadId: removal.head,
        scope: removal.scope,
      });
    });
  };

  const onFindClips = () => {
    if (!projectPath || findingClips) return;
    setFindingClips(true);
    // The project refreshes through document sync; the body remounts with the new clips.
    sendDeliverEdit(projectPath, async (path) => {
      try {
        await proposeSocialClips(path);
      } finally {
        setFindingClips(false);
      }
    });
  };

  if (state !== "ready" || !project) {
    return (
      <HostBody
        stage="deliver"
        shell={shell}
        state={state}
        failure={loadFailure}
      >
        {null}
      </HostBody>
    );
  }

  const facts = deliverFacts({
    pendingReviewCount: project.edit_impact.pending_review_count,
    appliedEditCount: project.applied_edits.count,
    comments: project.comments ?? [],
    unsureWordsLeft:
      wordDetail.kind === "ready" && !wordDetail.shown.refreshing
        ? lowConfidenceStops(project.transcript?.utterances ?? []).length
        : wordDetail.kind === "failed"
          ? "failed"
          : "pending",
    mixUpToDate: !breakdown.stale && !breakdown.premixMissing,
    transcriptOutOfDate: breakdown.reconcileStale,
    chapterCount: page.chapters.length,
    removedSeconds: project.edit_impact.total_removed_sec,
    hasRestorableEdits:
      project.edit_impact.pending_review_count === 0 &&
      project.applied_edits.count > 0 &&
      primaryAutoEditSelection(project) !== null,
    ...deliverPeakFacts(
      exportFlow.settings?.master.truePeakDb,
      exportStatus?.master_qc,
    ),
  });
  const playClip = (id: string) => {
    const clip = page.clips.find((c) => c.id === id);
    if (clip) playFrom(clip.start);
  };
  const selectedChapterId =
    selection?.kind === "chapter"
      ? (page.chapters.find(
          (c) =>
            c.title === selection.id && Math.abs(c.at - selection.time) < 1e-6,
        )?.id ?? null)
      : null;
  const selectedClipId = selection?.kind === "social" ? selection.id : null;
  return (
    <HostBody stage="deliver" shell={shell} state={state} failure={loadFailure}>
      <div className="stage-host-deliver" {...typingHandlers}>
        {unsaved ? (
          <div className="stage-host-status" role="alert">
            <StatusRow
              density="alert"
              state="failed"
              title="Could not save your changes"
              detail="They are still on this page, but not in the project."
              action={{
                label: "Show the saved version",
                onAction: () =>
                  projectPath &&
                  patchDeliverDraft(projectPath, (d) => ({
                    unsaved: false,
                    epoch: d.epoch + 1,
                    ackedAt: Date.now(),
                  })),
              }}
            />
          </div>
        ) : offline.pending > 0 ? (
          <div className="stage-host-status" role="status">
            <StatusRow
              density="alert"
              state="queued"
              title="Not saved yet"
              detail={`${offline.pending} waiting to send. Kept on this device.`}
            />
          </div>
        ) : null}
        <DeliverFeedScope
          key={projectPath ?? ""}
          projectPath={projectPath}
          bodyKey={`${projectPath}|${page.key}`}
          feed={{
            refreshKey: `${project.history.head_id}|${exportDoneAt}`,
            files,
            filesRunning: exportRunning,
            exportBlockedReason: feedExportBlockedReason,
            onCommand: (fix) => {
              if (fix.kind === "command" && fix.command === "export_episode")
                guardedStart(chosenFormats, currentRequest(null));
            },
            onOpenSource: openFeedSource,
          }}
          facts={facts}
          total={project.timeline_duration_sec}
          initialSettings={episodeSettings}
          initialChapters={page.chapters}
          initialClips={page.clips}
          exportState={exportStateOf(exportFlow, nowSec, settingsPending)}
          exportStatus={exportStatus}
          exportScope={
            isPartExport
              ? {
                  current: "part",
                  previousWhole: wholeExportStateOf(
                    exportFlow,
                    settingsPending,
                  ),
                }
              : { current: "whole" }
          }
          exportOptions={{
            ...exportOptions,
            loading: settingsPending,
            blockedReason: exportBlockedReason,
            edits,
            onFormats: exportFlow.setSelected,
          }}
          dawSession={
            projectPath ? (
              <DawSession
                key={`${projectPath}|${projectEpoch}`}
                projectPath={projectPath}
                files={files}
                fileLoad={files.currentLoad}
                reload={files.reload}
                filesRunning={exportRunning || bouncing}
                saveBlocker={
                  unsaved
                    ? "Some changes are not saved."
                    : settling
                      ? "Saving your changes first."
                      : undefined
                }
              />
            ) : undefined
          }
          transcript={{
            preview: transcriptFlow.preview,
            run: transcriptFlow.run,
            choices: transcriptFlow.choices,
            onChoices: transcriptFlow.setChoices,
            exportRunning: exportFlow.run.kind === "running" || bouncing,
            copyState: transcriptFlow.copyState,
            onExport: transcriptFlow.exportNow,
            onCopy: transcriptFlow.copyText,
            onRetry: transcriptFlow.reload,
            onPrepare: () => runPointerCommand("stage.prepare"),
          }}
          listen={
            shareOffered
              ? ({ highlight, phone, share, returnFocus }) => (
                  <ListenLinkRow
                    options={
                      inviteOpen
                        ? { ...shareOptions, linkWarning: null }
                        : shareOptions
                    }
                    highlight={highlight}
                    share={share}
                    compact={phone}
                    showWarning
                    variant="deliver"
                    exportCurrency={exportStatus?.currency ?? null}
                    onStop={(token) => shareOptions.onStop(token, returnFocus)}
                  />
                )
              : undefined
          }
          files={files}
          filesLoad={files.currentLoad}
          namedFiles={namedFiles}
          getPlayheadSec={() => useDawStore.getState().playheadSec}
          words={clipWords}
          peaks={peaks}
          layout={shell === "phone" ? "phone" : "wide"}
          listenFacts={shareOffered ? listenFactsOf(shareOptions) : null}
          deliverSkip={project?.deliver_skip}
          deliverEmpty={project?.deliver_empty}
          skippableOutputs={HOST_SKIPPABLE}
          onSkipOutput={makeSkipOutputHandler(projectPath)}
          onOutputVerb={listenVerbOf(
            shareOptions,
            shareFlow.reload,
            canShareLink,
          )}
          showLink={shareOffered}
          showPlayer={false}
          onClipRestore={onClipRestore}
          clipTitleCommit
          onChapters={onChapters}
          onClips={onClips}
          onFix={(stage, target) => runFix(fixRoute(stage, target))}
          onExport={(request, ownsDraft) =>
            guardedStart(request.settings.formats, request, ownsDraft)
          }
          onCancel={exportFlow.cancel}
          onPlayFrom={playFrom}
          onPlayClip={playClip}
          findingClips={findingClips}
          onFindClips={onFindClips}
          selectedChapterId={selectedChapterId}
          selectedClipId={selectedClipId}
          onSelectChapter={(chapter) =>
            useDawStore
              .getState()
              .setSelection(
                chapter
                  ? { kind: "chapter", id: chapter.title, time: chapter.at }
                  : null,
                null,
              )
          }
          onSelectClip={(id) =>
            useDawStore
              .getState()
              .setSelection(id ? { kind: "social", id } : null, null)
          }
          onOpenClipInEdit={(id) => {
            playClip(id);
            useDawStore.getState().setSelection({ kind: "social", id }, null);
            runPointerCommand("stage.edit");
          }}
        />
      </div>
    </HostBody>
  );
}

/**
 * The Deliver stage host: the Deliver stage on the open project, with chapter
 * and clip edits written back to the document, and the export run by the
 * flows in `DawApp`. The Listen link row is one output of the rail; the
 * header Invite opens the sheet with every link. Host only.
 */
export const DeliverStage = memo(DeliverStageAdapter);
