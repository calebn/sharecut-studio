import {
  type KeyboardEvent,
  type ReactNode,
  type Ref,
  useCallback,
  useLayoutEffect,
  useMemo,
  useRef,
} from "react";
import { runPointerCommand } from "../../commands/pointer";
import type { ShellHistoryActions } from "../../stage/frame/useShellHistory";
import { useStageScroll } from "../../stage/useStageScroll";
import { useDawStore } from "../../state/dawStore";
import { SystemIcon } from "../../system/SystemIcon";
import type { OutputId, StageId } from "../../types/stage";
import {
  type BenchHeading,
  DeliverBenchHeading,
  handleBenchKeyDown,
  hasOpenOverlay,
} from "./deliverBenchHeading";
import { OUTPUT_TITLE } from "./outputLogic";

type Props = {
  /** Active open output when a sub-page is open, or null on the landing list. */
  open: OutputId | null;
  /** Whether the person explicitly opened a sub-page on this visit. */
  personOpened: boolean;
  /** True when the current sub-page was pushed from Show notes and feed. */
  fromFeed: boolean;
  /** Cross-stage origin (e.g. "edit") when deep-linked. */
  origin: StageId | null;
  busy: boolean;
  benchTitle?: string;
  pageRef?: Ref<HTMLElement>;
  history: ShellHistoryActions;
  readiness: ReactNode;
  rail: ReactNode;
  handoff?: ReactNode;
  dock: ReactNode;
  bench: ReactNode;
  onReturnToList: (options: {
    fromFeed: boolean;
    origin: StageId | null;
  }) => void;
};

/**
 * List-to-page Deliver layout for phones, `@container dv-stage < 50rem`, and
 * `data-frame-short` viewports (`spec-review-deliver.md` § Page layout).
 */
export function DeliverListToPage({
  open,
  personOpened,
  fromFeed,
  origin,
  busy,
  benchTitle,
  pageRef,
  history,
  readiness,
  rail,
  handoff,
  dock,
  bench,
  onReturnToList,
}: Props) {
  const landingRef = useRef<HTMLElement | null>(null);
  const attachRef = useCallback(
    (
      setLocal?: (node: HTMLElement | null) => void,
      scrollRef?: (node: HTMLElement | null) => void,
    ) =>
      (node: HTMLElement | null) => {
        setLocal?.(node);
        scrollRef?.(node);
        if (typeof pageRef === "function") pageRef(node);
        else if (pageRef && "current" in pageRef) {
          (pageRef as { current: HTMLElement | null }).current = node;
        }
      },
    [pageRef],
  );
  const landingScroll = useStageScroll("deliver", "landing", undefined, true);
  const activeOutput = open && personOpened ? open : null;
  const subPageScroll = useStageScroll(
    "deliver",
    activeOutput ? `page:${activeOutput}` : "page",
    undefined,
    true,
  );
  const setLandingRef = useMemo(
    () =>
      attachRef((node) => {
        landingRef.current = node;
      }, landingScroll),
    [attachRef, landingScroll],
  );
  const setSubPageRef = useMemo(
    () => attachRef(undefined, subPageScroll),
    [attachRef, subPageScroll],
  );
  const headingRef = useRef<HTMLHeadingElement>(null);
  const backRef = useRef<HTMLButtonElement>(null);
  const lastOpenedOutput = useRef<OutputId | null>(null);
  const prevPageRef = useRef<{ output: OutputId; fromFeed: boolean } | null>(
    null,
  );

  // Synchronize browser history push/consume and heading/row focus on transitions.
  if (activeOutput) lastOpenedOutput.current = activeOutput;

  const benchFocus = useDawStore((s) => s.deliverView.benchFocus);
  const rowFocus = useDawStore((s) => s.deliverView.rowFocus);
  const seenBenchFocus = useRef(benchFocus);
  const seenRowFocus = useRef(rowFocus);

  useLayoutEffect(() => {
    const prev = prevPageRef.current;
    prevPageRef.current = activeOutput
      ? { output: activeOutput, fromFeed }
      : null;
    const targetDepth = fromFeed ? 2 : 1;

    if (activeOutput !== null && prev === null) {
      if (
        !history.matchesEntry(activeOutput, origin, targetDepth) &&
        history.pushedDepth() === 0
      ) {
        if (fromFeed && activeOutput !== "feed") {
          history.pushStack([
            { output: "feed", from: origin },
            { output: activeOutput, from: origin },
          ]);
        } else {
          history.pushPage(activeOutput, origin);
        }
      }
    } else if (
      activeOutput !== null &&
      prev !== null &&
      (activeOutput !== prev.output || fromFeed !== prev.fromFeed)
    ) {
      if (!history.matchesEntry(activeOutput, origin, targetDepth)) {
        if (!prev.fromFeed && fromFeed && history.pushedDepth() < 2) {
          history.pushSecondLevel(activeOutput, origin);
        } else if (prev.fromFeed && !fromFeed) {
          if (history.pushedDepth() >= 2) {
            history.backAndReplace(activeOutput, origin);
          }
        } else {
          history.replacePage(activeOutput, origin, targetDepth);
        }
      }
    } else if (activeOutput === null && prev !== null) {
      if (history.pushedDepth() > 0) {
        history.consumeAll();
      }
      const targetId = lastOpenedOutput.current;
      const root = landingRef.current;
      if (root) {
        const selector = targetId
          ? `[data-output-row="${targetId}"] [data-row-control]`
          : '[data-row-control][tabindex="0"], [data-row-control]';
        root.querySelector<HTMLElement>(selector)?.focus();
      }
    }
  }, [activeOutput, fromFeed, origin, history]);

  useLayoutEffect(() => {
    if (seenRowFocus.current !== rowFocus) {
      seenRowFocus.current = rowFocus;
      if (activeOutput === null) {
        const root = landingRef.current;
        const targetId = lastOpenedOutput.current;
        if (root) {
          const selector = targetId
            ? `[data-output-row="${targetId}"] [data-row-control]`
            : '[data-row-control][tabindex="0"], [data-row-control]';
          root.querySelector<HTMLElement>(selector)?.focus();
        }
      }
    }
    if (seenBenchFocus.current === benchFocus) return;
    seenBenchFocus.current = benchFocus;
    if (activeOutput !== null) {
      (headingRef.current ?? backRef.current)?.focus();
    }
  }, [benchFocus, rowFocus, activeOutput]);

  const handleBack = useCallback(() => {
    if (origin === "edit" && !fromFeed) {
      if (history.pushedDepth() > 0) history.consumeAll();
      onReturnToList({ fromFeed: false, origin });
      runPointerCommand("stage.edit");
      return;
    }
    history.backOne();
    onReturnToList({ fromFeed, origin: null });
  }, [origin, fromFeed, history, onReturnToList]);

  const headingValue = useMemo<BenchHeading>(
    () => ({ level: 2, ref: headingRef, title: benchTitle }),
    [benchTitle],
  );

  const backLabel =
    origin === "edit" && !fromFeed
      ? "Edit"
      : fromFeed
        ? OUTPUT_TITLE.feed
        : "Deliver";

  const onSubPageKeyDown = useCallback(
    (event: KeyboardEvent<HTMLElement>) =>
      handleBenchKeyDown(event, {
        heading: headingRef.current,
        onBack: () => {
          handleBack();
          return true;
        },
        blocked: hasOpenOverlay(),
      }),
    [handleBack],
  );

  return (
    <section className="dv-shell" aria-label="Deliver">
      {activeOutput !== null ? (
        <div className="dv-page-shell" aria-busy={busy || undefined}>
          <nav className="dv-page-bar" aria-label="Output navigation">
            <button
              ref={backRef}
              type="button"
              className="dv-back-btn"
              aria-label={`Back to ${backLabel}`}
              onClick={handleBack}
            >
              <SystemIcon name="chevron-left" size={16} />
              <span aria-hidden="true">{backLabel}</span>
            </button>
          </nav>
          <section
            ref={setSubPageRef}
            className="dv-page dv-page--sub"
            aria-label="Output"
            aria-busy={busy || undefined}
          >
            <div
              role="presentation"
              className="dv-bench-body"
              onKeyDown={onSubPageKeyDown}
            >
              <DeliverBenchHeading.Provider value={headingValue}>
                {bench}
              </DeliverBenchHeading.Provider>
            </div>
          </section>
        </div>
      ) : (
        <div
          ref={setLandingRef}
          className="dv-page dv-page--landing"
          aria-busy={busy || undefined}
        >
          <h2 className="sr-only">Deliver</h2>
          {readiness}
          {rail}
          {handoff}
        </div>
      )}
      <div className="dv-dock">{dock}</div>
    </section>
  );
}
