import {
  cloneElement,
  isValidElement,
  type ReactNode,
  useCallback,
  useEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { mountDeliverChapterAdd } from "../../commands/deliverChapterAdd";
import { runPointerCommand } from "../../commands/pointer";
import { useNowSec } from "../../hooks/useNowSec";
import { useSystemShareUrl } from "../../hooks/useSystemShareUrl";
import {
  type ShellHistoryPageTarget,
  useShellHistory,
} from "../../stage/frame/useShellHistory";
import { useDawStore } from "../../state/dawStore";
import { Cover } from "../../system/Cover";
import { Player } from "../../system/Player";
import { Skeleton } from "../../system/Skeleton";
import type { FieldKey } from "../../types/feedView";
import type { OutputId, StageId } from "../../types/stage";
import { Toast } from "../../ui";
import { useKeepFocusInView } from "../../ui/useKeepFocusInView";
import { ChaptersList } from "./ChaptersList";
import { ClipsRow } from "./ClipsRow";
import { StageDeliverBenchFoot } from "./DeliverBenchFoot";
import { DeliverListToPage } from "./DeliverListToPage";
import { DeliverRail } from "./DeliverRail";
import { DeliverSection } from "./DeliverSection";
import { DeliverWide } from "./DeliverWide";
import {
  DeliverBenchFooter,
  dismissOpenOverlay,
  hasOpenOverlay,
} from "./deliverBenchHeading";
import { DeliverBenchStatus } from "./deliverBenchStatus";
import { afterExportOf } from "./deliverFiles";
import {
  currentExportState,
  exportBlocker,
  exportRequest,
  readinessRows,
  sentenceStarts,
} from "./deliverLogic";
import type { DeliverStageProps } from "./deliverStageProps";
import { EpisodeBench } from "./EpisodeBench";
import { ExportFoot } from "./ExportFoot";
import { FeedBench } from "./FeedBench";
import { feedSummary } from "./feedLogic";
import { episodeManifestOf, wholeExportBlocker } from "./outputFacts";
import { OUTPUT_TITLE, type OutputVerbId } from "./outputLogic";
import { Readiness } from "./Readiness";
import { TranscriptSection } from "./TranscriptSection";
import { useChapterEdits } from "./useChapterEdits";
import { useClipEdits } from "./useClipEdits";
import { useDeliverItemTarget } from "./useDeliverItemTarget";
import { useDeliverNotices } from "./useDeliverNotices";
import { copyShowNotes, useDeliverOutputs } from "./useDeliverOutputs";
import { useDeliverPageMode } from "./useDeliverPageMode";
import { useEpisodeSettings } from "./useEpisodeSettings";
import { useFocusRecovery } from "./useFocusRecovery";
import { useSkipOutput } from "./useSkipOutput";

export type { DeliverStageProps };

const NO_CLOCK = { time: "", total: "" };

const IN_FLIGHT_MS = 2000;

export function DeliverStage({
  facts,
  total,
  initialSettings,
  initialChapters,
  initialClips,
  saveTo,
  exportState,
  exportScope,
  files,
  filesLoad = "ready",
  namedFiles: wholeNamedFiles,
  lastExportNowMs,
  clock = NO_CLOCK,
  getPlayheadSec,
  words,
  peaks,
  layout = "wide",
  state = "ready",
  guest = false,
  toastMs,
  showLink = true,
  showClips = true,
  showPlayer = true,
  editorReadiness = false,
  episodeNeverNextWithoutExport = false,
  customFoot,
  exportOptions,
  transcript,
  listen,
  feed,
  dawSession,
  onClipRestore,
  clipTitleCommit = false,
  onChapters,
  onClips,
  onFix,
  onExport,
  onCancel,
  onChangeFolder,
  onPlayFrom,
  onPlayClip,
  onFindClips,
  findingClips = false,
  onOpenClipInEdit,
  onSelectChapter,
  onSelectClip,
  selectedChapterId = null,
  selectedClipId = null,
  onBackToOrigin,
  onRetry,
  projectPath,
  listenFacts,
  deliverSkip,
  deliverEmpty,
  skippableOutputs,
  afterExportLine = true,
  onSkipOutput,
  onOutputVerb,
}: DeliverStageProps) {
  const { settings, changeSettings, partRevision } = useEpisodeSettings(
    initialSettings,
    exportOptions,
  );
  const notices = useDeliverNotices();
  const { announce } = notices;
  const { effectiveSkip, toggleSkip } = useSkipOutput({
    deliverSkip,
    onSkipOutput,
    notices,
  });
  const chapterEdits = useChapterEdits({
    initialChapters,
    onChapters,
    total,
    getPlayheadSec,
    notices,
  });
  const { chapters } = chapterEdits;
  const clipEdits = useClipEdits({
    initialClips,
    onClips,
    onClipRestore,
    total,
    notices,
  });
  const { clips } = clipEdits;
  const [playing, setPlaying] = useState(false);
  const [rootEl, setRootEl] = useState<HTMLDivElement | null>(null);
  const inFlight = useRef(false);
  const listenHeading = useRef<HTMLHeadingElement>(null);
  const keepFocusInView = useKeepFocusInView();
  const { pageMode } = useDeliverPageMode(rootEl, layout);
  const canShareLink = useSystemShareUrl();
  const loading = state === "loading";
  const starts = useMemo(() => sentenceStarts(words), [words]);

  const isPart = settings.part.mode === "part";
  const namedFiles = isPart ? undefined : wholeNamedFiles;
  const active =
    exportState.phase === "running" ||
    exportState.phase === "confirming" ||
    exportState.phase === "needs-model";
  const scopedExport =
    !active && exportScope?.current === "part" && !isPart
      ? exportScope.previousWhole
      : !active && exportScope?.current === "whole" && isPart
        ? { phase: "never" as const }
        : exportState;
  const blocker = loading
    ? "Still loading."
    : exportBlocker(settings, scopedExport, exportOptions, total);
  const edits = exportOptions?.edits;
  const hostedLoudness = exportOptions?.loudness;
  const request = exportRequest(
    settings,
    clips,
    chapters,
    undefined,
    edits,
    hostedLoudness ? hostedLoudness.choice : undefined,
  );
  const shownState = currentExportState(scopedExport, request);
  const exporting = shownState.phase === "running";
  const nowSec = useNowSec(!guest && lastExportNowMs === undefined);
  const deliverView = useDawStore((s) => s.deliverView);
  const pendingDeliverItem = useDawStore((s) => s.pendingDeliverItem);
  const setPendingDeliverItem = useDawStore((s) => s.setPendingDeliverItem);
  const readinessOpen = deliverView.readinessOpen;
  const setDeliverView = useDawStore((s) => s.setDeliverView);
  const [benchStatus, setBenchStatus] = useState<string | null>(null);
  const [focusClip, setFocusClip] = useState<{
    id: string;
    seq: number;
  } | null>(null);
  const [focusFeedField, setFocusFeedField] = useState<{
    key: FieldKey;
    seq: number;
  } | null>(null);
  const [focusPartInSeq, setFocusPartInSeq] = useState(0);
  const [dawFormatFocusSeq, setDawFormatFocusSeq] = useState(0);
  const [localTranscriptFocus, setLocalTranscriptFocus] = useState(false);
  const focusSeqRef = useRef(1);
  const wholeBlocker = wholeExportBlocker({
    loading,
    settings,
    exportState,
    exportScope,
    exportOptions,
    total,
  });
  const feedData = feed?.data;
  const outputs = useDeliverOutputs({
    enabled: !guest && state !== "error",
    projectPath,
    whole: {
      exportState,
      exportScope,
      settings,
      clips,
      chapters,
      edits,
      loudnessChoice: hostedLoudness ? hostedLoudness.choice : undefined,
      wholeNamedFiles,
    },
    facts: {
      loading,
      exportBlocker: wholeBlocker,
      files,
      filesLoad,
      nowMs: lastExportNowMs ?? nowSec * 1000,
      chapters: chapters.length,
      clips: showClips ? clips : null,
      findingClips,
      listen: showLink && listen ? (listenFacts ?? null) : null,
      shareLink: canShareLink,
      feed: feedData
        ? feedSummary({
            load: feedData.load,
            view: feedData.served?.view ?? null,
            request: feedData.request,
          })
        : null,
      episodeNeverNextWithoutExport,
      deliverSkip: effectiveSkip,
      deliverEmpty,
    },
  });

  const release = useRef<number | null>(null);
  const clearInFlight = () => {
    inFlight.current = false;
    if (release.current !== null) window.clearTimeout(release.current);
    release.current = null;
  };
  useEffect(() => {
    clearInFlight();
  }, [exportState]);
  useEffect(() => clearInFlight, []);
  const startExport = () => {
    if (guest || blocker || exporting || inFlight.current) return;
    inFlight.current = true;
    release.current = window.setTimeout(clearInFlight, IN_FLIGHT_MS);
    if (isPart && exportScope) {
      const revision = partRevision.current;
      onExport(request, () => partRevision.current === revision);
    } else onExport(request);
  };
  const exportAgain = exportOptions?.onExportAgain;
  const exportAgainAndStart = exportAgain
    ? () => {
        if (blocker || exporting || inFlight.current) return;
        exportAgain();
        startExport();
      }
    : undefined;
  useFocusRecovery(rootEl);
  const addRef = useRef<(() => void) | null>(null);
  addRef.current = null;
  const canAdd = !guest && state !== "error";
  useEffect(() => {
    if (!canAdd) return;
    return mountDeliverChapterAdd(() => addRef.current?.());
  }, [canAdd]);

  const activePageOutput =
    deliverView.pageOpen && deliverView.personOpened && outputs.open
      ? outputs.open
      : null;
  const pageTarget = useMemo<ShellHistoryPageTarget | null>(
    () =>
      activePageOutput
        ? {
            output: activePageOutput,
            from: deliverView.origin,
            depth: deliverView.fromFeed ? 2 : 1,
          }
        : null,
    [activePageOutput, deliverView.origin, deliverView.fromFeed],
  );
  const syncNavigation = useCallback(
    (target: ShellHistoryPageTarget | null) => {
      const current = useDawStore.getState().deliverView;
      if (target === null) {
        if (current.origin === "edit" && !current.fromFeed) {
          setDeliverView({
            pageOpen: false,
            personOpened: false,
            fromFeed: false,
            origin: null,
          });
          runPointerCommand("stage.edit");
          return;
        }
        setDeliverView({
          pageOpen: false,
          personOpened: false,
          fromFeed: false,
          origin: null,
          rowFocus: current.rowFocus + 1,
        });
        return;
      }
      setDeliverView({
        open: target.output,
        pageOpen: true,
        personOpened: true,
        fromFeed: target.depth > 1,
        origin: target.from,
        benchFocus: current.benchFocus + 1,
      });
    },
    [setDeliverView],
  );
  const returnToList = useCallback(
    ({ fromFeed, origin }: { fromFeed: boolean; origin: StageId | null }) => {
      const current = useDawStore.getState().deliverView;
      if (origin === "edit" && !fromFeed) {
        setDeliverView({
          pageOpen: false,
          personOpened: false,
          fromFeed: false,
          origin: null,
        });
        return;
      }
      if (fromFeed) {
        setDeliverView({
          open: "feed",
          pageOpen: true,
          personOpened: true,
          fromFeed: false,
          origin: current.origin,
          benchFocus: current.benchFocus + 1,
        });
        return;
      }
      setDeliverView({
        pageOpen: false,
        personOpened: false,
        fromFeed: false,
        origin: null,
        rowFocus: current.rowFocus + 1,
      });
    },
    [setDeliverView],
  );
  const history = useShellHistory({
    active: canAdd && pageMode,
    page: pageTarget,
    hasOpenOverlay,
    onDismissOverlay: dismissOpenOverlay,
    onNavigate: syncNavigation,
  });
  useEffect(() => {
    let prevStage = useDawStore.getState().stage;
    let prevPath = useDawStore.getState().projectPath;
    return useDawStore.subscribe((next) => {
      const stageLeft = prevStage === "deliver" && next.stage !== "deliver";
      const projectChanged = next.projectPath !== prevPath;
      prevStage = next.stage;
      prevPath = next.projectPath;
      if ((stageLeft || projectChanged) && history.pushedDepth() > 0) {
        history.consumeAll();
      }
    });
  }, [history]);

  useDeliverItemTarget({
    guest,
    loading,
    openOutput: outputs.open,
    pendingDeliverItem,
    setPendingDeliverItem,
    chapters,
    clips,
    expanded: deliverView.expanded,
    setDeliverView,
    focusChapter: chapterEdits.focusChapter,
    onSelectChapter,
    onSelectClip,
    setFocusClip,
    setFocusFeedField,
    setFocusPartInSeq,
    setLocalTranscriptFocus,
    setDawFormatFocusSeq,
    setBenchStatus,
    focusSeqRef,
    announce,
  });

  const transcriptOnFocused = transcript?.onFocused;
  const handleTranscriptFocused = useCallback(() => {
    setLocalTranscriptFocus(false);
    transcriptOnFocused?.();
  }, [transcriptOnFocused]);

  if (guest) {
    return (
      <div className="dv-stage" data-layout={layout}>
        <Cover size="region" glyph="eye-off" title="Only the host can deliver">
          You can listen and comment in Review.
        </Cover>
      </div>
    );
  }
  if (state === "error") {
    return (
      <div className="dv-stage" data-layout={layout}>
        <Cover
          size="region"
          glyph="octagon-alert"
          title="Could not load Deliver"
          primary={
            onRetry ? { label: "Try again", onClick: onRetry } : undefined
          }
        >
          Your edits are saved.
        </Cover>
      </div>
    );
  }

  const rows = readinessRows(facts, { editorOnly: editorReadiness });
  addRef.current = () => {
    outputs.openOutput("chapters", pageMode);
    chapterEdits.add();
  };
  const sharedState = loading ? "loading" : "ready";
  const transcriptFocusActive = Boolean(
    transcript?.focusRequested || localTranscriptFocus,
  );
  const transcriptPart = transcript ? (
    <TranscriptSection
      options={{
        ...transcript,
        focusRequested: transcriptFocusActive,
        onFocused: handleTranscriptFocused,
      }}
      files={files}
      filesRunning={exporting}
      state={sharedState}
      compact={pageMode}
    />
  ) : null;
  const chaptersPart = (
    <ChaptersList
      chapters={chapters}
      total={total}
      sentenceStarts={starts}
      state={sharedState}
      onRetitle={chapterEdits.retitle}
      onRetime={chapterEdits.retime}
      onPlayFrom={onPlayFrom}
      onRemove={chapterEdits.remove}
      onAdd={chapterEdits.add}
      focus={chapterEdits.chapterFocus}
      onFocused={chapterEdits.chapterFocused}
      selectedId={selectedChapterId}
      onSelect={(id) => {
        const chapter = chapters.find((c) => c.id === id);
        if (chapter) onSelectChapter?.(chapter);
      }}
    />
  );
  const clipsPart = showClips ? (
    <ClipsRow
      clips={clips}
      total={total}
      state={sharedState}
      words={words}
      peaks={peaks}
      onRetitle={clipEdits.retitle}
      onTrim={clipEdits.trim}
      onPlay={onPlayClip}
      onApprove={clipEdits.approve}
      onUnapprove={clipEdits.unapprove}
      onRemove={clipEdits.remove}
      onOpenInEdit={onOpenClipInEdit}
      onFind={onFindClips}
      finding={findingClips}
      onTrimGesture={clipEdits.setTrimming}
      commitTitles={clipTitleCommit}
      selectedId={selectedClipId}
      onSelect={(id) => onSelectClip?.(id)}
      focusClip={focusClip}
      onFocusClipHandled={() => setFocusClip(null)}
    />
  ) : null;
  const listenPart =
    !showLink || !listen ? null : (
      <DeliverSection title="Listen link" headingRef={listenHeading}>
        {state === "loading" ? (
          <Skeleton layout="list" rows={2} />
        ) : (
          listen({
            highlight: !isPart && shownState.phase === "done" && !namedFiles,
            phone: pageMode,
            share: pageMode && canShareLink,
            returnFocus: () => listenHeading.current,
          })
        )}
      </DeliverSection>
    );
  const lastExport = loading
    ? null
    : { files, running: exporting, nowMs: lastExportNowMs };
  const isFeedPage =
    pageMode && deliverView.pageOpen && outputs.open === "feed";
  const feedPart = feed ? (
    <FeedBench
      {...feed}
      focusField={focusFeedField}
      onFocusFieldHandled={() => setFocusFeedField(null)}
      onOpenSource={(owner, chapterAt) => {
        if (
          !guest &&
          !loading &&
          owner === "chapters" &&
          chapterAt !== undefined &&
          chapterEdits.focusUntitledTitleAt(chapterAt)
        ) {
          outputs.openOutput("chapters", false, {
            fromFeed: isFeedPage,
            origin: deliverView.origin,
          });
          return;
        }
        if (!guest && owner === "chapters")
          outputs.openOutput("chapters", true, {
            fromFeed: isFeedPage,
            origin: deliverView.origin,
          });
        else feed.onOpenSource(owner);
      }}
    />
  ) : null;
  const pendingCuts = facts.suggestions.total - facts.suggestions.decided;
  const episode = {
    settings,
    total,
    saveTo,
    exportState: shownState,
    files,
    namedFiles,
    pendingCuts,
    state: sharedState,
    runningPart: exportScope?.current === "part",
    hasTranscriptSection: Boolean(transcript),
    manifest: episodeManifestOf({
      part: settings.part,
      named:
        !isPart && Boolean(hostedLoudness && hostedLoudness.choice !== null),
      hasTranscriptSection: Boolean(transcript),
      chaptersCount: chapters.length,
      clips,
      showClips,
      pendingCuts,
      rows: outputs.rows,
      onOpenChapters: () => outputs.openOutput("chapters", true),
    }),
    options: exportOptions && {
      ...exportOptions,
      onExportAgain: exportAgainAndStart,
    },
    onSettings: changeSettings,
    onChangeFolder,
    onExport: () => startExport(),
    onCancel,
    focusPartInSeq,
    onFocusPartInHandled: () => setFocusPartInSeq(0),
  } as const;
  const dawSessionEl =
    dawFormatFocusSeq > 0 &&
    isValidElement<{
      focusFormatSeq?: number;
      onFocusFormatHandled?: () => void;
    }>(dawSession)
      ? cloneElement(dawSession, {
          focusFormatSeq: dawFormatFocusSeq,
          onFocusFormatHandled: () => setDawFormatFocusSeq(0),
        })
      : dawSession;
  const after = afterExportOf(
    isPart || namedFiles ? undefined : files,
    shownState.phase === "done" ||
      (shownState.phase === "running" && exportScope?.current !== "part"),
  );
  const clearTransient = () => {
    notices.dropCarried();
    if (benchStatus !== null) setBenchStatus(null);
  };
  const stageProps = {
    ref: setRootEl,
    className: "dv-stage",
    "data-layout": layout,
    tabIndex: -1,
    onPointerDownCapture: clearTransient,
    onKeyDownCapture: clearTransient,
  };

  const benches: Record<OutputId, ReactNode> = {
    episode: (
      <EpisodeBench
        episode={episode}
        lastExport={lastExport}
        transcript={transcriptPart}
        dawSession={dawSessionEl}
      />
    ),
    chapters: chaptersPart,
    listen: listenPart,
    feed: feedPart,
    clips: clipsPart,
  };
  const onVerb = (id: OutputVerbId) => {
    if (id === "add-chapter") addRef.current?.();
    else if (id === "find-clips") {
      onFindClips();
      outputs.openOutput("clips", true);
    } else if (id === "copy-notes")
      void copyShowNotes(feed?.data.served?.view.notesHtml ?? "");
    else if (id === "retry-feed") feed?.data.refresh();
    else onOutputVerb?.(id);
  };
  const readinessEl = (
    <Readiness
      variant="rail"
      rows={rows}
      state={sharedState}
      onFix={onFix}
      open={readinessOpen}
      onToggle={(open) => setDeliverView({ readinessOpen: open })}
    />
  );
  const footEl = (
    <ExportFoot
      exportState={shownState}
      blocker={blocker}
      after={after}
      showShortcut={!isPart}
      onExport={() => {
        setDeliverView({
          open: "episode",
          pageOpen: true,
          personOpened: true,
          fromFeed: false,
          origin: null,
        });
        if (blocker || exporting || inFlight.current) return;
        if (shownState.phase === "failed" || shownState.phase === "cancelled") {
          exportAgain?.();
        }
        startExport();
      }}
      onCancel={onCancel}
    />
  );

  const benchFooter = (
    <StageDeliverBenchFoot
      shownOutput={pageMode ? activePageOutput : outputs.open}
      loading={loading}
      rows={outputs.rows}
      chaptersCount={chapters.length}
      skippableOutputs={skippableOutputs}
      afterExportLine={afterExportLine}
      toggleSkip={toggleSkip}
      openOutput={(id) => outputs.openOutput(id, true)}
    />
  );
  const stageFoot = (
    <div className="dv-foot">
      <Toast
        className="sys-toast-dock"
        toast={notices.toast}
        timeoutMs={toastMs}
        onUndo={notices.undo ?? undefined}
        undoLabel={notices.undoLabel}
        onDismiss={notices.dismiss}
      />
      {showPlayer ? (
        <Player
          form="bar"
          playing={playing}
          time={clock.time}
          total={clock.total}
          onPlayPause={() => setPlaying(!playing)}
        />
      ) : null}
    </div>
  );

  if (pageMode) {
    return (
      <div {...stageProps}>
        <DeliverBenchStatus.Provider value={benchStatus}>
          <DeliverBenchFooter.Provider value={benchFooter}>
            <DeliverListToPage
              open={deliverView.pageOpen ? outputs.open : null}
              personOpened={deliverView.pageOpen && deliverView.personOpened}
              fromFeed={deliverView.fromFeed}
              origin={deliverView.origin}
              busy={loading}
              benchTitle={
                activePageOutput === "feed" ? OUTPUT_TITLE.feed : undefined
              }
              pageRef={keepFocusInView}
              history={history}
              readiness={readinessEl}
              rail={
                <DeliverRail
                  rows={outputs.rows}
                  next={outputs.next}
                  open={null}
                  rovingOpen={outputs.open ?? outputs.next ?? "episode"}
                  onOpen={(id) => outputs.openOutput(id, true)}
                  onVerb={onVerb}
                />
              }
              handoff={null}
              dock={customFoot ?? footEl}
              bench={activePageOutput ? benches[activePageOutput] : null}
              onReturnToList={returnToList}
            />
          </DeliverBenchFooter.Provider>
        </DeliverBenchStatus.Provider>
        {stageFoot}
      </div>
    );
  }

  return (
    <div {...stageProps}>
      <DeliverBenchStatus.Provider value={benchStatus}>
        <DeliverBenchFooter.Provider value={benchFooter}>
          <DeliverWide
            open={outputs.open}
            busy={loading}
            benchTitle={outputs.open === "feed" ? OUTPUT_TITLE.feed : undefined}
            origin={deliverView.origin}
            onBackToOrigin={
              onBackToOrigin ??
              (() => {
                if (deliverView.origin)
                  runPointerCommand(`stage.${deliverView.origin}`);
              })
            }
            readiness={readinessEl}
            rail={
              <DeliverRail
                rows={outputs.rows}
                next={outputs.next}
                open={outputs.open}
                onOpen={(id, by) => outputs.openOutput(id, by === "keyboard")}
                onVerb={onVerb}
              />
            }
            foot={customFoot ?? footEl}
            bench={outputs.open ? benches[outputs.open] : null}
          />
        </DeliverBenchFooter.Provider>
      </DeliverBenchStatus.Provider>
      {stageFoot}
    </div>
  );
}
