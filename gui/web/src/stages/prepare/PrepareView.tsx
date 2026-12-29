import {
  type ReactNode,
  type RefObject,
  useCallback,
  useId,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import type { ProfilePreparation } from "../../hooks/useLevelProfileWarm";
import { DropOverlay } from "../../system/DropOverlay";
import { LoudnessControl } from "../../system/LoudnessControl";
import { StageHandoff } from "../../system/StageHandoff";
import { StartTile } from "../../system/StartTile";
import { StatusGlyph } from "../../system/StatusGlyph";
import { StatusRow, type StatusRowState } from "../../system/StatusRow";
import { SystemIcon } from "../../system/SystemIcon";
import { STATUS_ROW_GLYPH } from "../../system/statusText";
import { useFocusRescue } from "../../system/useFocusRescue";
import type { StageId } from "../../types/stage";
import { Button, SegmentedControl, ToggleButton } from "../../ui";
import { useResizeObserver } from "../../ui/useResizeObserver";
import { type LoudnessId, loudnessOf } from "../../utils/loudness";
import { isStartRow } from "./isStartRow";
import { type PreparePhase, useAnnouncement } from "./prepareAnnouncement";
import type { PrepareSession, SourceActions } from "./prepareTypes";
import {
  type ReadyActionArgs,
  ReadyList,
  type ReadyRowData,
} from "./ReadyList";
import { SessionSources } from "./SessionSources";
import { Vocabulary } from "./Vocabulary";

export type CleanupSettings = {
  tight: "light" | "medium" | "tight";
  loudness: LoudnessId;
};

const TIGHT: readonly { id: CleanupSettings["tight"]; label: string }[] = [
  { id: "light", label: "Light" },
  { id: "medium", label: "Medium" },
  { id: "tight", label: "Tight" },
];

export type PrepareViewProps = {
  phase: PreparePhase;
  sessions: readonly PrepareSession[];
  rows: readonly ReadyRowData[];
  /** The one line the phone shows first: "Getting ready: 2 of 3 done". */
  readySummary: string;
  profilePreparation?: ProfilePreparation | null;
  /** Plain-language mixed-track / bleed findings for Getting ready (#5839). */
  topology?: ReactNode;
  /** Analyze entry and inline preview workflow for Split speakers (#5840). */
  splitSpeakers?: ReactNode;
  /** Names and terms. The speakers come from the named Source cards. */
  terms?: readonly string[];
  onTermsChange?: (terms: string[]) => void;
  /** Characters of the transcriber's hint that names and terms can't have. */
  reservedChars?: number;
  /** Transcription has run, so a new term needs another pass. */
  needsRetranscribe?: boolean;
  onRetranscribe?: () => void;
  /** Replaces the vocabulary field; a plain line stands in when nothing is given. */
  vocabulary?: ReactNode;
  learned?: ReactNode;
  /** `null` until the project's saved settings load. */
  cleanup: CleanupSettings | null;
  /** Why the Cleanup choices can't be picked yet; set while `cleanup` is null. */
  cleanupDisabledReason?: string;
  onCleanup: (change: Partial<CleanupSettings>) => void;
  /** One line under the title: what the plan keeps, or what the last run reused. */
  readyNote?: string;
  /** The one hand-off. `disabledReason` while the work is not done. */
  handoff: { label: string; stage: StageId; disabledReason?: string };
  /** Files being added, for the live region. */
  addCount?: number;
  dropActive?: boolean;
  /** Files dragged over the window; left out when the browser will not say. */
  dropCount?: number;
  failure?: { step: string; cause: string; retry?: false };
  sourceActions: SourceActions;
  onTarget?: (sessionId: string, target: PrepareSession["target"]) => void;
  onImport: () => void;
  onRecord: () => void;
  onAdvanced: () => void;
  onRowAction: (...args: ReadyActionArgs) => void;
  onHandoff: () => void;
};

/** The Getting ready card sits in the middle column from this container width. */
const WIDE_FROM_REM = 60;

/**
 * True while the stage is narrower than the three-column layout. The summary
 * line and the card's place in the DOM follow it, so reading order, Tab order
 * and what is drawn are one order at every width. Where no width can be read
 * (a hidden or unmeasured container) the wide layout stands.
 */
function useCompact(root: RefObject<HTMLElement | null>): boolean {
  const [compact, setCompact] = useState(false);
  const measure = useCallback(() => {
    const width = root.current?.getBoundingClientRect().width ?? 0;
    if (width <= 0) return;
    const rem =
      Number.parseFloat(getComputedStyle(document.documentElement).fontSize) ||
      16;
    setCompact(width < WIDE_FROM_REM * rem);
  }, [root]);
  useLayoutEffect(measure, [measure]);
  useResizeObserver(root, measure);
  return compact;
}

/** The worst state among the rows, for the phone's one-line summary. */
function summaryState(
  rows: readonly ReadyRowData[],
  phase: PreparePhase,
): StatusRowState {
  if (phase === "failed") return "failed";
  for (const state of ["failed", "needs-you", "running"] as const) {
    if (rows.some((row) => row.state === state)) return state;
  }
  return rows.every(
    (row) =>
      row.state === "done" ||
      (phase === "done" &&
        row.state === "queued" &&
        row.runDisposition === "omitted"),
  )
    ? "done"
    : "queued";
}

function dropLabel(
  count: number | undefined,
  replacing: string | null,
): string {
  if (replacing) return `Replace ${replacing}'s audio`;
  return count === undefined
    ? "Drop to add audio"
    : `Drop to add ${count} ${count === 1 ? "file" : "files"}`;
}

/**
 * The Prepare stage: Sources, Getting ready, Help the transcriber and
 * Cleanup, then the one hand-off. A stage inside the shell, so a plain div
 * with h2 sections: the shell owns main and the page heading. The order is the
 * same at every width, in the DOM and on screen, with no CSS reordering, so Tab
 * follows what is drawn. One polite status line speaks the phase when it
 * changes, never a progress tick.
 */
export function PrepareView({
  phase,
  sessions,
  rows,
  readySummary,
  profilePreparation,
  readyNote,
  terms,
  onTermsChange,
  reservedChars,
  needsRetranscribe,
  onRetranscribe,
  vocabulary,
  learned,
  cleanup,
  cleanupDisabledReason,
  onCleanup,
  handoff,
  addCount,
  dropActive = false,
  dropCount,
  failure,
  sourceActions,
  onTarget,
  onImport,
  onRecord,
  onAdvanced,
  onRowAction,
  onHandoff,
  topology,
  splitSpeakers,
}: PrepareViewProps) {
  // On a phone the rows fold behind the summary, but a row that needs you or
  // failed has a button the person must reach, so the summary opens when one
  // is there at the start or turns up later. A run that has not started opens
  // it too, at mount only, so Prepare audio is in reach. Closing it by hand sticks
  // for the visit, until another row needs attention.
  const attention = rows
    .filter((row) => row.state === "failed" || row.state === "needs-you")
    .map((row) => row.id);
  const [rowNote, setRowNote] = useState("");
  const [replacingId, setReplacingId] = useState<string | null>(null);
  const onRow = (...args: ReadyActionArgs) => {
    const [row, action] = args;
    const title = rows.find((one) => one.id === row)?.title;
    if (title && action === "skip") setRowNote(`${title} skipped for this run`);
    if (title && action === "include") {
      setRowNote(`${title} included in this run`);
    }
    onRowAction(...args);
  };
  const notStarted = phase === "not-started" && rows.some(isStartRow);
  const [readyOpen, setReadyOpen] = useState(
    attention.length > 0 || notStarted,
  );
  const [seen, setSeen] = useState(attention);
  if (attention.join() !== seen.join()) {
    setSeen(attention);
    if (attention.some((id) => !seen.includes(id))) setReadyOpen(true);
  }
  const root = useRef<HTMLDivElement>(null);
  const compact = useCompact(root);
  useFocusRescue(root, (target) => {
    if (
      target.closest("[data-profile-preparation]") ||
      target.closest("[data-topology-cards]") ||
      target.closest("[data-split-panel]") ||
      target.closest("[data-split-entry]")
    ) {
      return () =>
        root.current?.querySelector<HTMLElement>(
          "[data-split-panel] input, [data-split-entry] button, [data-topology-cards] button, .sys-prepare-summary, .sys-prepare-tools button",
        );
    }
    if (target.closest("[data-word-list]")) {
      const inList = (selector: string) =>
        root.current?.querySelector<HTMLElement>(
          `[data-word-list] ${selector}`,
        );
      return () =>
        inList(".sys-wordlist-remove") ??
        inList(".sys-wordlist-more") ??
        inList("h3");
    }
    const near = (items: HTMLElement[], at: number) =>
      items.slice(at + 1).find((item) => item.isConnected) ??
      items
        .slice(0, at)
        .reverse()
        .find((item) => item.isConnected);
    const all = (selector: string) => [
      ...(root.current?.querySelectorAll<HTMLElement>(selector) ?? []),
    ];
    const cards = all(".sys-source");
    const groups = all(".sys-group");
    const card = cards.findIndex((one) => one.contains(target));
    const group = groups.findIndex((one) => one.contains(target));
    const items = card >= 0 ? cards : groups;
    const at = card >= 0 ? card : group;
    if (at < 0) return () => null;
    return () =>
      near(items, at) ??
      root.current?.querySelector<HTMLElement>(".sys-start--import");
  });
  const ids = {
    sources: useId(),
    ready: useId(),
    readyBody: useId(),
    help: useId(),
    cleanup: useId(),
  };
  const announcement = useAnnouncement({
    phase,
    addCount,
    dropCount,
    dropActive,
    handoffLabel: handoff.label,
    failure,
  });
  const cardActions: SourceActions = {
    ...sourceActions,
    onDropHover: (id, over) =>
      setReplacingId((current) =>
        over ? id : current === id ? null : current,
      ),
  };
  const tileState = dropActive ? "drag-hover" : "rest";
  const status = (
    <>
      <p
        className="sr-only"
        role="status"
        aria-live="polite"
        aria-atomic="true"
      >
        {announcement}
      </p>
      <p
        className="sr-only"
        role="status"
        aria-live="polite"
        aria-atomic="true"
        data-row-note
      >
        {rowNote}
      </p>
    </>
  );
  const allSources = sessions.flatMap((one) => one.sources);
  const replacingAt = allSources.findIndex((one) => one.id === replacingId);
  const replacingName =
    replacingAt < 0
      ? null
      : allSources[replacingAt]!.name.trim() || `voice ${replacingAt + 1}`;
  const overlay = dropActive ? (
    <DropOverlay label={dropLabel(dropCount, replacingName)} />
  ) : null;

  if (phase === "empty") {
    return (
      <div ref={root} className="sys-prepare" data-phase="empty">
        <div className="sys-prepare-layout">
          <section className="sys-prepare-empty" aria-labelledby={ids.sources}>
            <h2 id={ids.sources} className="sr-only">
              Sources
            </h2>
            <StartTile
              kind="import"
              size={240}
              state={tileState}
              dragCount={dropCount}
              onActivate={onImport}
            />
            <StartTile kind="record" size={240} onActivate={onRecord} />
          </section>
        </div>
        {overlay}
        {status}
      </div>
    );
  }

  const firstIndexes = sessions.map(
    (_, at) =>
      1 +
      sessions
        .slice(0, at)
        .reduce((sum, earlier) => sum + earlier.sources.length, 0),
  );
  const state = summaryState(rows, phase);
  const speakers = [
    ...new Map(
      sessions
        .flatMap((one) => one.sources.map((source) => source.name.trim()))
        .filter(Boolean)
        .map((name) => [name.toLowerCase(), name] as const),
    ).values(),
  ];
  const counts = new Map<string, number>();
  for (const one of sessions) {
    for (const source of one.sources) {
      const key = source.name.trim().toLowerCase();
      if (key) counts.set(key, (counts.get(key) ?? 0) + 1);
    }
  }
  const repeated = new Set(
    [...counts].filter(([, count]) => count > 1).map(([key]) => key),
  );
  const advanced = (
    <div className="sys-prepare-tools">
      <Button onClick={onAdvanced}>
        <SystemIcon name="settings" size={14} />
        Advanced
      </Button>
    </div>
  );
  const note = readyNote ? (
    <p className="sys-prepare-note">{readyNote}</p>
  ) : null;
  const profile = profilePreparation ? (
    <div data-profile-preparation>
      <ProfilePreparationRow preparation={profilePreparation} />
    </div>
  ) : null;
  const ready = compact ? (
    <section className="sys-prepare-ready" aria-labelledby={ids.ready}>
      <h2 id={ids.ready} className="sys-prepare-title">
        <button
          type="button"
          className="sys-prepare-summary"
          aria-expanded={readyOpen}
          aria-controls={ids.readyBody}
          onClick={() => setReadyOpen((open) => !open)}
        >
          <StatusGlyph state={STATUS_ROW_GLYPH[state]} />
          <span className="sys-prepare-summary-text">{readySummary}</span>
          <span className="sys-prepare-chevron">
            <SystemIcon name="chevron-down" size={16} />
          </span>
        </button>
      </h2>
      {profile}
      {topology}
      <div
        id={ids.readyBody}
        className="sys-prepare-ready-body"
        data-open={readyOpen}
      >
        <div className="sys-prepare-head">{advanced}</div>
        {note}
        <ReadyList rows={rows} onAction={onRow} />
      </div>
    </section>
  ) : (
    <section className="sys-prepare-ready" aria-labelledby={ids.ready}>
      <div className="sys-prepare-head">
        <h2 id={ids.ready} className="sys-prepare-title">
          Getting ready
        </h2>
        {advanced}
      </div>
      {profile}
      {topology}
      {splitSpeakers}
      {note}
      <ReadyList rows={rows} onAction={onRow} />
    </section>
  );
  return (
    <div ref={root} className="sys-prepare" data-phase={phase}>
      <div className="sys-prepare-layout">
        {compact ? ready : null}
        <section className="sys-prepare-sources" aria-labelledby={ids.sources}>
          <h2 id={ids.sources} className="sys-prepare-title">
            Sources
          </h2>
          <div className="sys-start-pair">
            <StartTile
              kind="import"
              size={80}
              state={tileState}
              dragCount={dropCount}
              onActivate={onImport}
            />
            <StartTile kind="record" size={80} onActivate={onRecord} />
          </div>
          {sessions.map((session, at) => {
            return (
              <SessionSources
                key={session.id}
                session={session}
                firstIndex={firstIndexes[at] ?? 1}
                repeated={repeated}
                actions={cardActions}
                onTarget={
                  onTarget ? (to) => onTarget(session.id, to) : undefined
                }
              />
            );
          })}
        </section>
        {compact ? splitSpeakers : ready}
        <section className="sys-prepare-aside" aria-labelledby={ids.help}>
          <h2 id={ids.help} className="sys-prepare-title">
            Help the transcriber
          </h2>
          {vocabulary ??
            (terms && onTermsChange ? (
              <Vocabulary
                heading={false}
                speakers={speakers}
                terms={terms}
                onTermsChange={onTermsChange}
                reservedChars={reservedChars}
                needsRetranscribe={needsRetranscribe}
                onRetranscribe={onRetranscribe}
              />
            ) : (
              <p className="sys-prepare-note">
                Speaker names from Sources are shared with the transcriber.
              </p>
            ))}
          {learned}
          <h3 id={ids.cleanup} className="sys-prepare-subtitle">
            Cleanup
          </h3>
          <div
            className="sys-prepare-field"
            role="group"
            aria-labelledby={ids.cleanup}
          >
            <p className="sys-prepare-label" aria-hidden="true">
              How tight
            </p>
            <SegmentedControl label="How tight">
              {TIGHT.map((option) => (
                <ToggleButton
                  key={option.id}
                  quiet
                  pressed={cleanup?.tight === option.id}
                  disabledReason={cleanupDisabledReason}
                  onClick={() => onCleanup({ tight: option.id })}
                >
                  {option.label}
                </ToggleButton>
              ))}
            </SegmentedControl>
            <p className="sys-prepare-label" aria-hidden="true">
              Loudness
            </p>
            <LoudnessControl
              value={cleanup?.loudness ?? null}
              disabledReason={cleanupDisabledReason}
              onChange={(loudness) => loudness && onCleanup({ loudness })}
            />
            <p className="sys-prepare-note">
              {cleanup
                ? loudnessOf(cleanup.loudness).hint
                : cleanupDisabledReason}
            </p>
          </div>
        </section>
        <div className="sys-prepare-handoff">
          <StageHandoff
            stage={handoff.stage}
            label={handoff.label}
            variant={
              phase === "done" || phase === "new-audio"
                ? "primary"
                : "secondary"
            }
            size={40}
            disabledReason={handoff.disabledReason}
            onActivate={onHandoff}
          />
        </div>
      </div>
      {overlay}
      {status}
    </div>
  );
}

function ProfilePreparationRow({
  preparation,
}: {
  preparation: ProfilePreparation;
}) {
  const { phase, checked, total, unavailable, onPause, onResume, onRetry } =
    preparation;
  const title = "Checking recordings for edits";
  const count = `${checked} of ${total} checks complete`;
  const unsuccessful = unavailable ? ` · ${unavailable} could not finish` : "";
  const notes = {
    waiting: "Starts in a moment",
    running: "",
    activity: "Waits while audio plays or other work runs",
    retrying: "Trying again in a moment",
    pausing: "Pausing after this check",
    paused: "Paused",
    retry: "Some checks could not finish",
  } satisfies Record<ProfilePreparation["phase"], string>;
  const detail = [count + unsuccessful, notes[phase]]
    .filter(Boolean)
    .join(" · ");
  const action =
    phase === "retry"
      ? { label: "Retry", onAction: onRetry }
      : phase === "paused" || phase === "pausing"
        ? { label: "Resume", onAction: onResume }
        : { label: "Pause", onAction: onPause };
  return (
    <StatusRow
      density="inline"
      title={title}
      detail={detail}
      state={phase === "running" || phase === "pausing" ? "running" : "queued"}
      progress={checked / total}
      action={{ ...action, name: `${action.label} recording checks` }}
    />
  );
}
