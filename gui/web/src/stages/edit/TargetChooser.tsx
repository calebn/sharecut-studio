import {
  type CSSProperties,
  type FocusEvent,
  memo,
  useRef,
  useState,
} from "react";
import { presenceColorVar } from "../../presence/colors";
import { SystemIcon } from "../../system/SystemIcon";
import { rootFontPx, touchMinPx } from "../../ui/rootFont";
import { useMenuKeyboard } from "../../ui/useMenuKeyboard";
import { useStableCallback } from "../../utils/useStableCallback";
import {
  type ChooserKind,
  KIND_ICONS,
  KIND_NAMES,
  TARGET_ID_ATTR,
} from "./chooserKinds";
import {
  CHOOSER_EDGE_PX,
  CHOOSER_MAX_CHIPS,
  chooserChipPx,
  layoutChips,
} from "./chooserMath";
import type { Bounds, Point } from "./createMenuLayout";

export type ChooserTarget = {
  /** `over` and `onPick` speak in ids, never indices. */
  id: string;
  kind: ChooserKind;
  /** Picks the ring's colour from the eight presence colours. */
  trackColorIndex: number;
  /** The caption while the finger is over this chip. */
  label: string;
  /**
   * A few characters drawn on the chip's outer edge to tell it from a chip of
   * the same kind. The host sets it only when the kind repeats in the fan. Not
   * spoken: the label already carries it.
   */
  tag?: string;
};

export type TargetChooserProps = {
  /** At most five are drawn, in this order (left to right); fewer than two draw nothing. */
  targets: readonly ChooserTarget[];
  /** The press point, in the positioned box the leaf is mounted in. */
  anchor: Point;
  /** The box the fan stays inside, in the same coordinates. */
  bounds: Bounds;
  /** The id of the chip a sliding finger is over, or null. */
  over?: string | null;
  /** The finger lifted with no pick and no chip is active: the caption reads CHOOSER_LIFTED_HINT. */
  lifted?: boolean;
  onPick: (id: string) => void;
  onCancel: () => void;
};

/** The caption after a lift that picks nothing (#4947 F10); the host also speaks it once. */
export const CHOOSER_LIFTED_HINT = "Tap an item, or tap away";

type FanProps = Omit<TargetChooserProps, "over" | "lifted"> & {
  over: string | null;
  lifted: boolean;
};

/** The fan in its box; it owns the keyboard hook, so it mounts only for two targets or more. */
function Fan({
  targets,
  anchor,
  bounds,
  over,
  lifted,
  onPick,
  onCancel,
}: FanProps) {
  const [panel, setPanel] = useState<HTMLDivElement | null>(null);
  const close = useStableCallback(() => onCancel());
  // One pick per open: a lift that also yields a click, or a double
  // activation, must not commit twice. The fan is per mount, so no reset.
  const picked = useRef(false);
  const pick = (id: string) => {
    if (picked.current) return;
    picked.current = true;
    onPick(id);
  };
  useMenuKeyboard({
    open: true,
    panel,
    close,
    orientation: "horizontal",
  });

  const leave = (event: FocusEvent<HTMLDivElement>) => {
    const next = event.relatedTarget;
    if (next instanceof Node && event.currentTarget.contains(next)) return;
    close();
  };
  const shown = targets.slice(0, CHOOSER_MAX_CHIPS);
  // Read once per mount: the fan is transient, so a text-size change while it
  // is open waits for the next open.
  const [{ touchMin, rem }] = useState(() => ({
    touchMin: touchMinPx(),
    rem: rootFontPx(),
  }));
  const chip = chooserChipPx(
    shown.length,
    bounds.right - bounds.left,
    touchMin,
    {
      room: Math.max(
        anchor.y - bounds.top - CHOOSER_EDGE_PX,
        bounds.bottom - CHOOSER_EDGE_PX - anchor.y,
      ),
      rem,
    },
  );
  const layout = layoutChips(shown.length, anchor, bounds, { chip, rem });
  const label =
    targets.length > CHOOSER_MAX_CHIPS
      ? `Targets here, showing ${CHOOSER_MAX_CHIPS} of ${targets.length}`
      : `Targets here, ${shown.length}`;
  // A blank label draws no caption pill and names its chip by its kind alone.
  const overTarget = shown.find((target) => target.id === over);
  const overLabel = overTarget?.label.trim();
  // A chip that is over wins, even a blank one (no pill then), so the hint never sits beside an active chip.
  const caption = overTarget
    ? overLabel || null
    : lifted
      ? CHOOSER_LIFTED_HINT
      : null;
  const hinting = !overTarget && lifted;
  const panelStyle: CSSProperties &
    Record<"--edit-chooser-chip" | "--edit-chooser-caption-max", string> = {
    "--edit-chooser-chip": `${chip}px`,
    "--edit-chooser-caption-max": `${layout.captionMax}px`,
  };
  return (
    <div
      ref={setPanel}
      role="menu"
      aria-label={label}
      tabIndex={-1}
      className="edit-target-chooser"
      data-placement={layout.placement}
      data-tagged={shown.some((target) => target.tag) ? "" : undefined}
      style={panelStyle}
      onBlur={leave}
    >
      {shown.map((target, index) => {
        const center = layout.centers[index];
        const kindName = KIND_NAMES[target.kind];
        const text = target.label.trim();
        const name = !text
          ? kindName
          : text.startsWith(`${kindName} at `)
            ? text
            : `${kindName}, ${text}`;
        const style: CSSProperties & Record<"--edit-chooser-ring", string> = {
          left: center.x,
          top: center.y,
          "--edit-chooser-ring": presenceColorVar(target.trackColorIndex),
        };
        return (
          <button
            key={target.id}
            type="button"
            role="menuitem"
            tabIndex={-1}
            aria-label={name}
            className={
              target.id === over
                ? "edit-target-chooser-chip is-over"
                : "edit-target-chooser-chip"
            }
            data-over={target.id === over ? "" : undefined}
            data-kind={target.kind}
            {...{ [TARGET_ID_ATTR]: target.id }}
            style={style}
            onClick={() => pick(target.id)}
          >
            <SystemIcon name={KIND_ICONS[target.kind]} size={20} />
            {target.tag ? (
              <span className="edit-target-chooser-tag" aria-hidden="true">
                {target.tag}
              </span>
            ) : null}
          </button>
        );
      })}
      {caption === null ? null : (
        <p
          className="edit-target-chooser-caption"
          aria-hidden="true"
          data-hint={hinting ? "" : undefined}
          style={{ left: layout.caption.x, top: layout.caption.y }}
        >
          {caption}
        </p>
      )}
    </div>
  );
}

/**
 * The touch target chooser (spec-edit POP-CHOOSER): a fan of round chips,
 * 44 px at the 16 px root, up to `--touch-min` at larger text and less in a
 * narrow or short box, one per object
 * under a long-press, each with its kind's icon (a clip's edge handles draw
 * the edge itself: trim start and end, fade in and out) in a ring of its
 * track's colour. When the host marks chips with a short `tag` (envelope points
 * of one fan), it is drawn on the chip's outer edge. A leaf view on plain data:
 * it reads no store and runs no command, and it owns no gesture. The host holds
 * the press, reports the chip under the finger as `over` (by `data-target-id`)
 * and calls `onPick(id)` on a lift or tap over a chip. It passes `lifted` once
 * the finger is up with no pick, and the caption then reads "Tap an item, or
 * tap away". `onCancel()` comes from Escape, Tab out or focus leaving; a tap
 * away is the host's.
 *
 * It is positioned inside the box it is mounted in (`position: absolute`, no
 * portal, no top layer). The keyboard belongs to `useMenuKeyboard`, which also
 * holds the keymap while the fan is open; a Tab out of the fan cancels it, so
 * the keymap is never held shut behind a fan that has lost its focus. The leaf
 * owns no live region: the host announces "3 targets here".
 */
function TargetChooserView({
  over = null,
  lifted = false,
  ...props
}: TargetChooserProps) {
  if (props.targets.length < 2) return null;
  return <Fan {...props} over={over} lifted={lifted} />;
}

export const TargetChooser = memo(TargetChooserView);
