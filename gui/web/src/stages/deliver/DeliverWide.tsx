import {
  type KeyboardEvent,
  type ReactNode,
  useCallback,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
} from "react";
import { useStageScroll } from "../../stage/useStageScroll";
import { useDawStore } from "../../state/dawStore";
import { Skeleton } from "../../system/Skeleton";
import { stageLabel } from "../../system/verbs";
import type { OutputId, StageId } from "../../types/stage";
import { useKeepFocusInView } from "../../ui/useKeepFocusInView";
import { useResizeObserver } from "../../ui/useResizeObserver";
import {
  type BenchHeading,
  DeliverBenchHeading,
  handleBenchKeyDown,
} from "./deliverBenchHeading";

type Props = {
  open: OutputId | null;
  readiness: ReactNode;
  rail: ReactNode;
  foot: ReactNode;
  bench: ReactNode;
  benchTitle?: string;
  origin?: StageId | null;
  onBackToOrigin?: () => void;
  busy?: boolean;
};

const rowOf = (el: Element | null | undefined, open: OutputId | null) =>
  el
    ?.closest(".dv-wide")
    ?.querySelector<HTMLElement>(
      `[data-output-row="${open}"] [data-row-control]`,
    );

export function DeliverWide({
  open,
  readiness,
  rail,
  foot,
  bench,
  benchTitle,
  origin = null,
  onBackToOrigin,
  busy,
}: Props) {
  const titleId = useId();
  const heading = useRef<HTMLHeadingElement>(null);
  const benchFocus = useDawStore((s) => s.deliverView.benchFocus);
  const rowFocus = useDawStore((s) => s.deliverView.rowFocus);
  const seen = useRef(benchFocus);
  const seenRow = useRef(rowFocus);
  useLayoutEffect(() => {
    if (seenRow.current !== rowFocus) {
      const row = rowOf(heading.current, open);
      if (row) {
        seenRow.current = rowFocus;
        row.focus();
      }
    }
    if (seen.current === benchFocus || !heading.current) return;
    seen.current = benchFocus;
    heading.current.focus();
  });
  const keepBenchFocusInView = useKeepFocusInView(true);
  const benchScroll = useStageScroll(
    "deliver",
    `bench:${open}`,
    ".dv-bench",
    true,
  );
  const stackedScroll = useStageScroll("deliver", "stacked", undefined, true);
  const wide = useRef<HTMLElement | null>(null);
  const wideRef = useCallback(
    (node: HTMLElement | null) => {
      wide.current = node;
      benchScroll(node);
      stackedScroll(node);
    },
    [benchScroll, stackedScroll],
  );
  useResizeObserver(
    () => wide.current?.querySelector(".dv-rail-foot"),
    ([entry]) => {
      if (!entry) return;
      wide.current?.style.setProperty(
        "--dv-foot-block-size",
        `${entry.target.getBoundingClientRect().height}px`,
      );
    },
  );
  const railScroll = useStageScroll("deliver", "rail", ".dv-rail-list", true);
  const headingValue = useMemo<BenchHeading>(
    () => ({ level: 2, ref: heading, title: benchTitle }),
    [benchTitle],
  );
  const keyDown = (event: KeyboardEvent<HTMLElement>) =>
    handleBenchKeyDown(event, {
      heading: heading.current,
      onBack: () => {
        const row = rowOf(event.target as Element, open);
        if (!row) return false;
        row.focus();
        return true;
      },
    });
  return (
    <section
      ref={wideRef}
      className="dv-wide"
      aria-labelledby={titleId}
      aria-busy={busy || undefined}
    >
      <h2 id={titleId} className="sr-only">
        Deliver
      </h2>
      <div ref={railScroll} className="dv-rail">
        <div className="dv-rail-list">
          {readiness}
          {rail}
        </div>
        {foot}
      </div>
      <section
        ref={keepBenchFocusInView}
        aria-label="Output"
        className="dv-bench"
      >
        <div role="presentation" className="dv-bench-body" onKeyDown={keyDown}>
          {origin && onBackToOrigin ? (
            <button
              type="button"
              className="dv-back-chip"
              aria-label={`Back to ${stageLabel(origin)}`}
              onClick={onBackToOrigin}
            >
              ‹ Back to {stageLabel(origin)}
            </button>
          ) : null}
          {open === null ? (
            <Skeleton layout="list" rows={4} />
          ) : (
            <DeliverBenchHeading.Provider value={headingValue}>
              {bench}
            </DeliverBenchHeading.Provider>
          )}
        </div>
      </section>
    </section>
  );
}
