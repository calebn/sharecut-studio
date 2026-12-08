import { type ReactNode, useEffect, useMemo, useRef, useState } from "react";
import { mountDeliverChapterAdd } from "../../commands/deliverChapterAdd";
import { useNowSec } from "../../hooks/useNowSec";
import { useDawStore } from "../../state/dawStore";
import { Cover } from "../../system/Cover";
import { Player } from "../../system/Player";
import { Skeleton } from "../../system/Skeleton";
import { StageHandoff } from "../../system/StageHandoff";
import type { OutputId, StageId } from "../../types/stage";
import { Toast } from "../../ui";
import { useKeepFocusInView } from "../../ui/useKeepFocusInView";
import { ChaptersList } from "./ChaptersList";
import { ClipsRow } from "./ClipsRow";
import type { ClipWord } from "./clipTrim";
import { DeliverRail } from "./DeliverRail";
import { DeliverSection } from "./DeliverSection";
import { DeliverWide } from "./DeliverWide";
import {
  afterExportOf,
  type DeliverFiles,
  type NamedExportFiles,
} from "./deliverFiles";
import {
  type Chapter,
  type Clip,
  currentExportState,
  type EpisodeSettings,
  type ExportOptions,
  type ExportRequest,
  type ExportState,
  exportBlocker,
  exportRequest,
  type ReadinessFacts,
  readinessRows,
  reviewHandoff,
  sentenceStarts,
} from "./deliverLogic";
import { EpisodeBench } from "./EpisodeBench";
import { EpisodeFile } from "./EpisodeFile";
import { ExportButton } from "./ExportButton";
import { ExportFoot } from "./ExportFoot";
import { FeedBench, type FeedBenchProps } from "./FeedBench";
import { feedSummary } from "./feedLogic";
import { LastExportRow } from "./LastExportRow";
import type { ExportScope } from "./outputFacts";
import {
  type ListenFacts,
  OUTPUT_TITLE,
  type OutputVerbId,
} from "./outputLogic";
import { Readiness } from "./Readiness";
import { TranscriptSection } from "./TranscriptSection";
import type { TranscriptOptions } from "./transcriptLogic";
import { useChapterEdits } from "./useChapterEdits";
import { useClipEdits } from "./useClipEdits";
import { useDeliverNotices } from "./useDeliverNotices";
import { copyShowNotes, useDeliverOutputs } from "./useDeliverOutputs";
import { useFocusRecovery } from "./useFocusRecovery";

export type DeliverStageProps = {
  facts: ReadinessFacts;
  /** Episode length in seconds. */
  total: number;
  initialSettings: EpisodeSettings;
  initialChapters: readonly Chapter[];
  initialClips: readonly Clip[];
  saveTo?: string;
  exportState: ExportState;
  exportScope?: ExportScope;
  /** The files the export folder holds, shown as rows in the section that owns each. */
  files?: DeliverFiles;
  namedFiles?: NamedExportFiles;
  /** Fixed reference timestamp in ms for deterministic Last export age formatting in tests/stories. */
  lastExportNowMs?: number;
  clock?: { time: string; total: string };
  /** Playhead in seconds, where Add at playhead puts a chapter. */
  getPlayheadSec: () => number;
  /** Episode words in seconds, sorted by start; clip trim handles snap to them. Without them the handles move freely. */
  words?: readonly ClipWord[];
  /** Peaks spread evenly over the episode, 0 to 1, for the clip trim strip. */
  peaks?: readonly number[];
  /** "wide" is the rail and one open output; "desktop" the two columns. */
  layout?: "wide" | "desktop" | "phone";
  /** Where the open output is remembered on this device. */
  projectPath?: string | null;
  /** The Listen link row's facts for the rail; null or absent hides the row there. */
  listenFacts?: ListenFacts | null;
  /** Rail verbs the host owns: the Listen link's copy, retry and Refresh mix. */
  onOutputVerb?: (id: OutputVerbId) => void;
  state?: "ready" | "loading" | "error";
  /** Guests get Review only; Deliver shows a Cover instead of controls. */
  guest?: boolean;
  toastMs?: number;
  /** Each change to the chapters or clips, after the first values. */
  onChapters?: (chapters: readonly Chapter[]) => void;
  onClips?: (clips: readonly Clip[]) => void;
  /** False hides the Listen link section even when the host offers one. */
  showLink?: boolean;
  /** False when the app frame already carries the Player bar. */
  showPlayer?: boolean;
  exportOptions?: ExportOptions;
  /** Without it the Transcript section is not shown. */
  transcript?: TranscriptOptions;
  /**
   * The host's Listen link row, in the Listen link section. It gets
   * `highlight` once an export is done, and `phone`. Without it the section is not shown.
   */
  listen?: (state: {
    highlight: boolean;
    phone: boolean;
    returnFocus: () => HTMLHeadingElement | null;
  }) => ReactNode;
  /** The Podcast listing, loaded above this body, shown after the Listen link. Without it the section is not shown. */
  feed?: FeedBenchProps;
  dawSession?: ReactNode;
  /** Called when Undo brings a removed clip back, so a host can take the removal back too. */
  onClipRestore?: (clip: Clip) => void;
  /** True when each clip title is saved as it is finished (Enter or leaving the field), not on every keystroke. */
  clipTitleCommit?: boolean;
  onFix: (stage: StageId, target?: string) => void;
  onExport: (request: ExportRequest, ownsDraft?: () => boolean) => void;
  onCancel?: () => void;
  /** Without it the Saves to line is not shown. */
  onChangeFolder?: () => void;
  onPlayFrom: (seconds: number) => void;
  onPlayClip: (id: string) => void;
  onFindClips: () => void;
  /** True while Find clips runs; the button reads unavailable with the reason. */
  findingClips?: boolean;
  onOpenClipInEdit: (id: string) => void;
  onRetry?: () => void;
};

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
  namedFiles: wholeNamedFiles,
  lastExportNowMs,
  clock = NO_CLOCK,
  getPlayheadSec,
  words,
  peaks,
  layout = "desktop",
  state = "ready",
  guest = false,
  toastMs,
  showLink = true,
  showPlayer = true,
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
  onRetry,
  projectPath,
  listenFacts,
  onOutputVerb,
}: DeliverStageProps) {
  const [settings, setSettings] = useState(initialSettings);
  const partRevision = useRef(0);
  useEffect(
    () => () => {
      partRevision.current += 1;
    },
    [],
  );
  const hostFormats = exportOptions?.selected;
  const hostKey = hostFormats?.join("\n");
  const [seenHostKey, setSeenHostKey] = useState(hostKey);
  if (hostKey !== seenHostKey) {
    setSeenHostKey(hostKey);
    if (hostFormats && hostKey !== settings.formats.join("\n")) {
      setSettings({ ...settings, formats: [...hostFormats] });
    }
  }
  const onFormats = exportOptions?.onFormats;
  const changeSettings = (next: EpisodeSettings) => {
    if (next.part !== settings.part) partRevision.current += 1;
    setSettings(next);
    if (next.formats.join("\n") !== settings.formats.join("\n"))
      onFormats?.(next.formats);
  };
  const notices = useDeliverNotices();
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
  const phone = layout === "phone";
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
  const wide = layout === "wide";
  const nowSec = useNowSec(wide && lastExportNowMs === undefined);
  const readinessOpen = useDawStore((s) => s.deliverView.readinessOpen);
  const setDeliverView = useDawStore((s) => s.setDeliverView);
  const feedData = feed?.data;
  const outputs = useDeliverOutputs({
    enabled: wide && !guest && state !== "error",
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
      exportBlocker: blocker,
      files,
      filesLoading: false,
      nowMs: lastExportNowMs ?? nowSec * 1000,
      chapters: chapters.length,
      clips,
      findingClips,
      listen: showLink && listen ? (listenFacts ?? null) : null,
      feed: feedData
        ? feedSummary({
            load: feedData.load,
            view: feedData.served?.view ?? null,
            request: feedData.request,
          })
        : null,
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

  const rows = readinessRows(facts);
  const handoff = reviewHandoff(facts);
  addRef.current = wide
    ? () => {
        outputs.openOutput("chapters");
        chapterEdits.add();
      }
    : chapterEdits.add;
  const sharedState = loading ? "loading" : "ready";
  const transcriptPart = transcript ? (
    <TranscriptSection
      options={transcript}
      files={files}
      filesRunning={exporting}
      state={sharedState}
      compact={phone}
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
    />
  );
  const clipsPart = (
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
    />
  );
  const listenPart =
    !showLink || !listen ? null : state === "loading" ? (
      <Skeleton layout="list" rows={2} />
    ) : (
      <DeliverSection title="Listen link" headingRef={listenHeading}>
        {listen({
          highlight: !isPart && shownState.phase === "done" && !namedFiles,
          phone,
          returnFocus: () => listenHeading.current,
        })}
      </DeliverSection>
    );
  const lastExport = loading
    ? null
    : { files, running: exporting, nowMs: lastExportNowMs };
  const feedPart = feed ? <FeedBench {...feed} /> : null;
  const episode = {
    settings,
    total,
    saveTo,
    exportState: shownState,
    files,
    namedFiles,
    pendingCuts: facts.suggestions.total - facts.suggestions.decided,
    state: sharedState,
    runningPart: exportScope?.current === "part",
    hasTranscriptSection: Boolean(transcript),
    options: exportOptions && {
      ...exportOptions,
      onExportAgain: exportAgainAndStart,
    },
    onSettings: changeSettings,
    onChangeFolder,
    onExport: () => startExport(),
    onCancel,
  } as const;
  const after = afterExportOf(
    isPart || namedFiles ? undefined : files,
    shownState.phase === "done" ||
      (shownState.phase === "running" && exportScope?.current !== "part"),
  );
  const toastPart = (
    <Toast
      className="sys-toast-dock"
      toast={notices.toast}
      timeoutMs={toastMs}
      onUndo={notices.undo ?? undefined}
      onDismiss={notices.dismiss}
    />
  );
  const playerPart = showPlayer ? (
    <Player
      form="bar"
      playing={playing}
      time={clock.time}
      total={clock.total}
      onPlayPause={() => setPlaying(!playing)}
    />
  ) : null;
  const stageProps = {
    ref: setRootEl,
    className: "dv-stage",
    "data-layout": layout,
    tabIndex: -1,
    onPointerDownCapture: notices.dropCarried,
    onKeyDownCapture: notices.dropCarried,
  };

  if (wide) {
    const benches: Record<OutputId, ReactNode> = {
      episode: (
        <EpisodeBench
          episode={episode}
          lastExport={lastExport}
          transcript={transcriptPart}
          dawSession={dawSession}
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
    return (
      <div {...stageProps}>
        <DeliverWide
          open={outputs.open}
          busy={loading}
          benchTitle={outputs.open === "feed" ? OUTPUT_TITLE.feed : undefined}
          readiness={
            <Readiness
              variant="rail"
              rows={rows}
              state={sharedState}
              onFix={onFix}
              open={readinessOpen}
              onToggle={(open) => setDeliverView({ readinessOpen: open })}
            />
          }
          rail={
            <DeliverRail
              rows={outputs.rows}
              next={outputs.next}
              open={outputs.open}
              onOpen={(id, by) => outputs.openOutput(id, by === "keyboard")}
              onVerb={onVerb}
            />
          }
          foot={
            <ExportFoot
              exportState={shownState}
              blocker={blocker}
              after={after}
              showShortcut={!isPart}
              onExport={() => startExport()}
              onCancel={onCancel}
            />
          }
          bench={outputs.open ? benches[outputs.open] : null}
        />
        <div className="dv-foot">
          {toastPart}
          {playerPart}
        </div>
      </div>
    );
  }

  return (
    <div {...stageProps}>
      <section
        ref={keepFocusInView}
        className="dv-page"
        aria-label="Deliver"
        aria-busy={loading || undefined}
      >
        <Readiness rows={rows} state={sharedState} onFix={onFix} />
        <div className="dv-columns">
          <div className="dv-col">
            <EpisodeFile {...episode} dock={phone} />
            {dawSession}
            {phone ? null : (
              <>
                {chaptersPart}
                {clipsPart}
                {transcriptPart}
              </>
            )}
          </div>
          <div className="dv-col">
            {listenPart}
            {lastExport ? <LastExportRow {...lastExport} /> : null}
            {feedPart}
          </div>
        </div>
        {phone ? (
          <>
            {chaptersPart}
            {clipsPart}
            {transcriptPart}
          </>
        ) : null}
      </section>
      <div className="dv-foot">
        {phone ? (
          <ExportButton
            exporting={exporting}
            showShortcut={!isPart}
            blocker={blocker}
            after={after}
            onExport={() => startExport()}
          />
        ) : null}
        {handoff && !loading ? (
          <div className="dv-handoff">
            <StageHandoff
              stage="review"
              label={handoff.label}
              size={phone ? 48 : 40}
              keyHint={false}
              onActivate={() => onFix("review", handoff.target)}
            />
          </div>
        ) : null}
        {toastPart}
        {playerPart}
      </div>
    </div>
  );
}
