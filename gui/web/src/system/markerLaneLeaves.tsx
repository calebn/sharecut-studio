import {
  type CSSProperties,
  memo,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { Menu, MenuItem } from "../ui";
import { useResizeObserver } from "../ui/useResizeObserver";
import { formatRulerTime } from "../utils/time";
import { useStableCallback } from "../utils/useStableCallback";
import {
  isRange,
  type LaneMarker,
  markerEnd,
  type PlacedStack,
  type StackButtonMetrics,
} from "./markerLayout";

function timeText(marker: LaneMarker): string {
  const from = formatRulerTime(marker.start, 0.1);
  return isRange(marker)
    ? `${from} to ${formatRulerTime(markerEnd(marker), 0.1)}`
    : from;
}

function listName(marker: LaneMarker): string {
  switch (marker.kind) {
    case "chapter":
      return `Chapter ${marker.title}, ${timeText(marker)}`;
    case "comment":
      return `Comment by ${marker.author}, ${timeText(marker)}`;
    case "clip":
      return `Clip idea ${marker.title}, ${timeText(marker)}`;
  }
}

export const StackChip = memo(function StackChip({
  placed,
  leftFraction,
  reachInline,
  selected,
  select,
  measureButton,
}: {
  placed: PlacedStack;
  leftFraction: number;
  reachInline: string;
  selected: boolean;
  select: (id: string) => void;
  measureButton: (
    id: string,
    count: number,
    size: Omit<StackButtonMetrics, "count"> | null,
  ) => void;
}) {
  const [open, setOpen] = useState(false);
  const button = useRef<HTMLButtonElement>(null);
  const count = placed.hidden.length;
  const id = placed.hidden[0]!.id;
  const measure = useStableCallback(() => {
    const element = button.current;
    if (!element) return;
    const width = element.getBoundingClientRect().width;
    const style = getComputedStyle(element);
    const borderStart = Number.parseFloat(style.borderLeftWidth);
    const borderEnd = Number.parseFloat(style.borderRightWidth);
    if (
      width <= 0 ||
      ![width, borderStart, borderEnd].every(Number.isFinite) ||
      borderStart < 0 ||
      borderEnd < 0
    ) {
      return;
    }
    measureButton(id, count, { width, borderStart, borderEnd });
  });
  useLayoutEffect(measure);
  useLayoutEffect(
    () => () => measureButton(id, count, null),
    [id, count, measureButton],
  );
  useResizeObserver(button, measure);
  return (
    <span
      className="sys-marker"
      data-kind="stack"
      data-selected={selected || undefined}
      style={
        {
          "--sys-marker-at": leftFraction,
          "--sys-marker-reach-inline": reachInline,
        } as CSSProperties
      }
    >
      {/* Intentionally omits hit target attrs and Space-plays marks so taps open its menu natively (#2960). */}
      <Menu
        open={open}
        onOpenChange={setOpen}
        label="Markers here"
        className="sys-marker-menu"
        trigger={({ onClick, ref, ...aria }) => (
          <button
            ref={(element) => {
              ref(element);
              button.current = element;
            }}
            type="button"
            className="sys-marker-hit"
            aria-label={`${count} more ${count === 1 ? "marker" : "markers"}`}
            {...aria}
            aria-pressed={selected || undefined}
            onClick={onClick}
          >
            <span aria-hidden="true">+{count}</span>
          </button>
        )}
      >
        {placed.hidden.map((marker) => (
          <MenuItem
            key={marker.id}
            onSelect={() => {
              setOpen(false);
              select(marker.id);
            }}
          >
            {listName(marker)}
          </MenuItem>
        ))}
      </Menu>
    </span>
  );
});
