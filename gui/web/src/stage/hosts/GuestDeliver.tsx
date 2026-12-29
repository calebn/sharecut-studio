import { useEffect, useMemo } from "react";
import { useShallow } from "zustand/react/shallow";
import { useTranscriptDetail } from "../../document/useTranscriptDetail";
import { useEditorCutTotal } from "../../hooks/useEditorCutTotal";
import { useSharingPaused } from "../../hooks/useSharingPaused";
import { useStaleRenderBreakdown } from "../../hooks/useStaleRenderBreakdown";
import { useViewportClass } from "../../hooks/useViewportClass";
import { ArchiveLink } from "../../stages/deliver/ArchiveLink";
import { DeliverStage as DeliverStageBody } from "../../stages/deliver/DeliverStage";
import {
  type Chapter,
  type ExportState,
  exportRequest,
} from "../../stages/deliver/deliverLogic";
import { RUNNING_REASON } from "../../stages/deliver/exportedFileModel";
import { canEditFeed, feedAccessOf } from "../../stages/deliver/feedLogic";
import type { OptionalOutputId } from "../../stages/deliver/outputLogic";
import { useFeed } from "../../stages/deliver/useFeed";
import { useDawStore } from "../../state/dawStore";
import { stageRoleOf } from "../../state/stageRoutes";
import { Cover } from "../../system/Cover";
import { StatusRow } from "../../system/StatusRow";
import { SystemIcon } from "../../system/SystemIcon";
import { iconOf, verbOf } from "../../system/verbDisplay";
import { lowConfidenceStops } from "../../transcript/lowConfidence";
import { Button, InlineError } from "../../ui";
import { isChapterRefusal } from "../../utils/apiError";
import { canEditStage } from "../../utils/can";
import { useStageScroll } from "../useStageScroll";
import { DeliverSavingStatus } from "./DeliverSavingStatus";
import {
  type DeliverPage,
  pageKey,
  patchDeliverDraft,
  sendDeliverEdit,
} from "./deliverDraft";
import { playFrom, runFix, saveChapterOp } from "./deliverHostOps";
import {
  chapterOps,
  chaptersOf,
  deliverFacts,
  fixRoute,
  sameChapters,
} from "./deliverModel";
import { makeSkipOutputHandler } from "./deliverSkipHandler";
import { openFeedSource } from "./feedSource";
import { HostBody } from "./HostBody";
import { hostStateOf, type LoadFailure } from "./hostModels";
import { useDeliverFiles } from "./useDeliverFiles";
import { useDeliverSaving } from "./useDeliverSaving";
import { useGuestExport } from "./useGuestExport";
import { useTypingHold } from "./useTypingHold";

type Props = { loadFailure?: LoadFailure | null };

const NO_FILES_ASK = "No exported files yet. Ask the host to export.";
const NO_FILES_EXPORT = "No exported files yet. Use Export to make them.";
const EXPORT_OFF = "The host has not turned on exports from share links.";
const EXPORT_STARTING = "Starting export.";
const EXPORT_REPLACES =
  "Export replaces files with the same name, including the feed.";

const EDITOR_SETTINGS = {
  formats: ["mp3", "wav"],
  loudness: "podcast" as const,
  part: { mode: "whole" as const },
};

/**
 * What a share link sees of Deliver: an Editor adopts the Deliver rail/page
 * layout with Episode file, editable Chapters, Show notes and feed, and the
 * 4-check Readiness summary; Viewer and Commenter links cannot deliver.
 */
export function GuestDeliver({ loadFailure }: Props) {
  const {
    project,
    projectPath,
    guestMode,
    selection,
    exportRequested,
    setExportRequested,
    setGuestExportGate,
  } = useDawStore(
    useShallow((s) => ({
      project: s.project,
      projectPath: s.projectPath,
      guestMode: s.guestMode,
      selection: s.selection,
      exportRequested: s.chrome.exportRequested,
      setExportRequested: s.setExportRequested,
      setGuestExportGate: s.setGuestExportGate,
    })),
  );
  const removedSeconds = useEditorCutTotal();
  const shell = useViewportClass();
  const scrollRef = useStageScroll("deliver", "body", ".dv-page");
  const state = hostStateOf(project, loadFailure);
  const role = stageRoleOf(guestMode);
  const paused = useSharingPaused(projectPath) && canEditStage(role);
  // A paused link is refused every read and edit of this page.
  const canDownload = canEditStage(role) && !paused;
  const wordDetail = useTranscriptDetail();
  const breakdown = useStaleRenderBreakdown(project);
  const files = useDeliverFiles(canDownload ? projectPath : null, {
    access: "download",
    refreshKey: project?.history.head_id,
    watchGuestPublication: state === "ready" && canDownload,
  });
  const guestExport = useGuestExport(canDownload ? projectPath : null, files);
  const feedData = useFeed(canDownload ? projectPath : null, {
    access: feedAccessOf(role),
    refreshKey: project?.history.head_id,
  });
  const { draft, unsaved, waiting, settling } = useDeliverSaving(
    canDownload ? projectPath : null,
  );
  const seedKey = pageKey(state === "ready", draft.epoch);
  const docChapters = project?.chapters;
  const seed = useMemo<DeliverPage>(
    () => ({
      key: seedKey,
      chapters: chaptersOf(docChapters ?? []),
      clips: [],
    }),
    [seedKey, docChapters],
  );
  const page = draft.page?.key === seedKey ? draft.page : seed;

  useEffect(() => {
    if (!projectPath || state !== "ready" || draft.page?.key === seedKey)
      return;
    patchDeliverDraft(projectPath, () => ({ page: seed }));
  }, [projectPath, state, draft.page, seedKey, seed]);
  const { typing, handlers: typingHandlers } = useTypingHold(page.key);
  useEffect(() => {
    if (!projectPath || settling || typing || state !== "ready") return;
    if (!sameChapters(page.chapters, chaptersOf(docChapters ?? []))) {
      patchDeliverDraft(projectPath, (d) => ({ epoch: d.epoch + 1 }));
    }
  }, [projectPath, page.chapters, docChapters, settling, typing, state]);

  const exportAllowed = files.guestRender === true;
  const exportOff = files.guestRender === false;
  const running = Boolean(files.exporting || guestExport.starting);
  const canStartExport = canDownload && exportAllowed && !running;
  useEffect(() => {
    if (!canDownload) {
      setGuestExportGate(null);
      return;
    }
    setGuestExportGate({
      canStart: canStartExport,
      reason: running
        ? RUNNING_REASON
        : exportOff
          ? EXPORT_OFF
          : "Wait for the export settings to load.",
    });
  }, [canDownload, canStartExport, exportOff, running, setGuestExportGate]);
  useEffect(() => () => setGuestExportGate(null), [setGuestExportGate]);

  const startGuest = guestExport.start;
  useEffect(() => {
    if (!exportRequested || !canDownload || state !== "ready") return;
    if (files.currentLoad === "loading" && files.guestRender === null) return;
    setExportRequested(false);
    if (canStartExport) {
      startGuest();
    } else {
      useDawStore
        .getState()
        .announceStatus(running ? RUNNING_REASON : EXPORT_OFF);
    }
  }, [
    exportRequested,
    canDownload,
    canStartExport,
    files.currentLoad,
    files.guestRender,
    running,
    state,
    setExportRequested,
    startGuest,
  ]);

  if (paused) {
    return (
      <HostBody
        stage="deliver"
        shell={shell}
        state={state}
        failure={loadFailure}
        scrollRef={scrollRef}
      >
        <Cover
          size="region"
          glyph="eye-off"
          title="The host has paused updates"
        >
          Deliver opens again when they resume. You can listen and comment in
          Review.
        </Cover>
      </HostBody>
    );
  }

  if (!canDownload) {
    return (
      <HostBody
        stage="deliver"
        shell={shell}
        state={state}
        failure={loadFailure}
        scrollRef={scrollRef}
      >
        {state === "ready" && projectPath ? (
          <DeliverStageBody
            guest
            facts={deliverFacts({
              pendingReviewCount: 0,
              appliedEditCount: 0,
              comments: [],
              unsureWordsLeft: 0,
              mixUpToDate: true,
              chapterCount: 0,
              removedSeconds: 0,
            })}
            total={project?.timeline_duration_sec ?? 0}
            initialSettings={EDITOR_SETTINGS}
            initialChapters={[]}
            initialClips={[]}
            exportState={{ phase: "never" }}
            layout={shell === "phone" ? "phone" : "wide"}
            getPlayheadSec={() => useDawStore.getState().playheadSec}
            showPlayer={false}
            onFix={(stage, target) => runFix(fixRoute(stage, target))}
            onExport={() => undefined}
            onPlayFrom={playFrom}
            onPlayClip={() => undefined}
            onFindClips={() => undefined}
            onOpenClipInEdit={() => undefined}
          />
        ) : null}
      </HostBody>
    );
  }

  const exportVerb = verbOf("export");
  const currentEditorRequest = exportRequest(
    EDITOR_SETTINGS,
    [],
    page.chapters,
  );
  const exportState: ExportState = running
    ? {
        phase: "running",
        detail: guestExport.starting ? EXPORT_STARTING : RUNNING_REASON,
        progress: null,
      }
    : files.files.length > 0
      ? { phase: "done", when: "ready", exported: currentEditorRequest }
      : { phase: "never" };
  const selectedChapterId =
    selection?.kind === "chapter"
      ? (page.chapters.find(
          (c) =>
            c.title === selection.id && Math.abs(c.at - selection.time) < 1e-6,
        )?.id ?? null)
      : null;

  const onChapters = (next: readonly Chapter[]) => {
    if (!projectPath) return;
    const ops = chapterOps(page.chapters, next);
    patchDeliverDraft(projectPath, () => ({
      page: { ...page, chapters: [...next] },
    }));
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

  const facts = deliverFacts({
    pendingReviewCount: project?.edit_impact.pending_review_count ?? 0,
    appliedEditCount: project?.applied_edits.count ?? 0,
    comments: project?.comments ?? [],
    unsureWordsLeft:
      wordDetail.kind === "ready" && !wordDetail.shown.refreshing
        ? lowConfidenceStops(project?.transcript?.utterances ?? []).length
        : wordDetail.kind === "failed"
          ? "failed"
          : "pending",
    mixUpToDate: !breakdown.stale && !breakdown.premixMissing,
    transcriptOutOfDate: breakdown.reconcileStale,
    chapterCount: page.chapters.length,
    removedSeconds: removedSeconds ?? 0,
  });

  const editorFoot = (
    <section className="dv-rail-foot" aria-label="Export">
      {running ? (
        <StatusRow
          state="running"
          title={guestExport.starting ? EXPORT_STARTING : "Exporting"}
          detail={guestExport.starting ? undefined : RUNNING_REASON}
        />
      ) : null}
      <div className="dv-primary">
        {files.archive ? (
          <ArchiveLink
            archive={files.archive}
            className="primary dv-export"
            iconSize={18}
            running={running}
            onStarted={files.onStarted}
          />
        ) : null}
        {exportAllowed && !running ? (
          <Button
            variant={files.archive ? "default" : "primary"}
            className="dv-export"
            onClick={guestExport.start}
          >
            <SystemIcon name={iconOf("export")} size={18} />
            {exportVerb.label}
          </Button>
        ) : null}
      </div>
      {running && files.currentLoad !== "loading" ? null : (
        <p className="dv-note">
          {files.currentLoad === "loading"
            ? "Loading exported files…"
            : exportOff
              ? files.files.length === 0
                ? NO_FILES_ASK
                : EXPORT_OFF
              : files.files.length === 0
                ? NO_FILES_EXPORT
                : EXPORT_REPLACES}
        </p>
      )}
      <InlineError origin="state" message={guestExport.error} />
      {files.currentLoad === "error" ? (
        <>
          <InlineError
            origin="state"
            message="Exported files could not be loaded."
          />
          <Button
            variant="link"
            aria-label="Retry loading exported files"
            onClick={files.reload}
          >
            Retry
          </Button>
        </>
      ) : null}
    </section>
  );

  return (
    <HostBody
      stage="deliver"
      shell={shell}
      state={state}
      failure={loadFailure}
      scrollRef={scrollRef}
    >
      {state === "ready" && projectPath ? (
        <div className="stage-host-deliver" {...typingHandlers}>
          <DeliverSavingStatus
            projectPath={projectPath}
            unsaved={unsaved}
            waiting={waiting}
          />
          <DeliverStageBody
            key={`${projectPath}|${page.key}`}
            projectPath={projectPath}
            editorReadiness
            episodeNeverNextWithoutExport={exportOff}
            showLink={false}
            showClips={false}
            showPlayer={false}
            facts={facts}
            total={project?.timeline_duration_sec ?? 0}
            initialSettings={EDITOR_SETTINGS}
            initialChapters={page.chapters}
            initialClips={[]}
            exportState={exportState}
            files={files}
            filesLoad={files.currentLoad}
            exportOptions={{
              hideSettings: true,
              loudness: false,
              range: false,
            }}
            feed={{
              data: feedData,
              access: feedAccessOf(role),
              onOpenSource: openFeedSource,
            }}
            customFoot={editorFoot}
            deliverSkip={project?.deliver_skip}
            deliverEmpty={project?.deliver_empty}
            skippableOutputs={
              canEditFeed(feedAccessOf(role))
                ? ([
                    "chapters",
                    "feed",
                  ] as const satisfies readonly OptionalOutputId[])
                : (["chapters"] as const satisfies readonly OptionalOutputId[])
            }
            afterExportLine={exportAllowed}
            onSkipOutput={makeSkipOutputHandler(projectPath)}
            layout={shell === "phone" ? "phone" : "wide"}
            getPlayheadSec={() => useDawStore.getState().playheadSec}
            onChapters={onChapters}
            selectedChapterId={selectedChapterId}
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
            onFix={(targetStage, target) =>
              runFix(fixRoute(targetStage, target))
            }
            onExport={guestExport.start}
            onPlayFrom={playFrom}
            onPlayClip={() => undefined}
            onFindClips={() => undefined}
            onOpenClipInEdit={() => undefined}
          />
        </div>
      ) : null}
    </HostBody>
  );
}
