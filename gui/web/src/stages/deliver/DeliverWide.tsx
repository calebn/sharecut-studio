import {
  type KeyboardEvent,
  type ReactNode,
  useId,
  useLayoutEffect,
  useMemo,
  useRef,
} from "react";
import { useStageScroll } from "../../stage/useStageScroll";
import { useDawStore } from "../../state/dawStore";
import { Skeleton } from "../../system/Skeleton";
import type { OutputId } from "../../types/stage";
import { type BenchHeading, DeliverBenchHeading } from "./deliverBenchHeading";

type Props = {
  open: OutputId | null;
  /** The Readiness header, above the outputs. */
  readiness: ReactNode;
  /** The outputs' nav. */
  rail: ReactNode;
  /** The Export foot, pinned under the rail. */
  foot: ReactNode;
  /** The open output's sections; its first section's heading is the bench title. */
  bench: ReactNode;
  benchTitle?: string;
  busy?: boolean;
};

const POPOVER = '[popover], [role="dialog"], [role="menu"], [role="listbox"]';
const FIELD =
  'textarea, select, [contenteditable="true"], [role="spinbutton"], input:not([type="button"], [type="checkbox"], [type="radio"])';

const rowOf = (el: Element | null | undefined, open: OutputId | null) =>
  el
    ?.closest(".dv-wide")
    ?.querySelector<HTMLElement>(
      `[data-output-row="${open}"] [data-row-control]`,
    );

const isRtl = (el: Element) =>
  el.closest("[dir]")?.getAttribute("dir") === "rtl";

/**
 * Deliver's wide layout: a rail (Readiness, the outputs, the Export foot) and
 * the bench of the one open output. A person's keyboard open moves focus to
 * the bench title; ← or Esc there goes back to the output's row, and Esc
 * elsewhere in the bench goes to the title.
 */
export function DeliverWide({
  open,
  readiness,
  rail,
  foot,
  bench,
  benchTitle,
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
  const benchScroll = useStageScroll("deliver", `bench:${open}`, ".dv-bench");
  const railScroll = useStageScroll("deliver", "rail", ".dv-rail-list");
  const headingValue = useMemo<BenchHeading>(
    () => ({ level: 2, ref: heading, title: benchTitle }),
    [benchTitle],
  );
  const keyDown = (event: KeyboardEvent<HTMLElement>) => {
    if (
      event.defaultPrevented ||
      event.altKey ||
      event.ctrlKey ||
      event.metaKey
    )
      return;
    const target = event.target as HTMLElement;
    const title = heading.current;
    if (!title) return;
    const back = isRtl(target) ? "ArrowRight" : "ArrowLeft";
    if (target === title) {
      if (event.key !== "Escape" && event.key !== back) return;
      const row = rowOf(target, open);
      if (!row) return;
      event.preventDefault();
      row.focus();
      return;
    }
    if (
      event.key !== "Escape" ||
      target.closest(POPOVER) ||
      target.matches(FIELD)
    )
      return;
    event.preventDefault();
    title.focus();
  };
  return (
    <section
      ref={benchScroll}
      className="dv-wide"
      aria-labelledby={titleId}
      aria-busy={busy || undefined}
    >
      <h1 id={titleId} className="sr-only">
        Deliver
      </h1>
      <div ref={railScroll} className="dv-rail">
        <div className="dv-rail-list">
          {readiness}
          {rail}
        </div>
        {foot}
      </div>
      <section aria-label="Output" className="dv-bench">
        <div role="presentation" className="dv-bench-body" onKeyDown={keyDown}>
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
