import {
  Children,
  cloneElement,
  isValidElement,
  type KeyboardEvent,
  type ReactElement,
  type ReactNode,
} from "react";
import { horizontalStop } from "./horizontalStop";
import type { ToggleButtonProps } from "./ToggleButton";

type Props = {
  /** Accessible group name (omit when the segments are menu radios). */
  label?: string;
  /**
   * `radiogroup` when the segments are `radio` buttons: the group then owns
   * their keys and their one tab stop. Use `none` when they render as
   * `menuitemradio` rows in a Menu.
   */
  role?: "group" | "radiogroup" | "none";
  /**
   * What an arrow key, Home or End does in a `radiogroup`. `select` picks the
   * choice it lands on. `focus` only moves, and Space or Enter picks: for a
   * choice that saves, closes, or starts or stops something on the way past.
   */
  arrows?: "select" | "focus";
  className?: string;
  /** Id of the help text that describes the group. */
  describedBy?: string;
  children: ReactNode;
};

// A choice that is off with a reason is a stop too: focus is how its reason is heard.
const RADIO = '[role="radio"]:not(:disabled)';
const VERTICAL: Record<string, string> = {
  ArrowDown: "ArrowRight",
  ArrowUp: "ArrowLeft",
};

function moveInGroup(
  event: KeyboardEvent<HTMLDivElement>,
  arrows: "select" | "focus",
) {
  if (event.altKey || event.ctrlKey || event.metaKey) return;
  const from = event.target as HTMLElement;
  const radios = [...event.currentTarget.querySelectorAll<HTMLElement>(RADIO)];
  const at = radios.indexOf(from);
  if (at < 0) return;
  const to = horizontalStop(
    VERTICAL[event.key] ?? event.key,
    at,
    radios.length,
  );
  if (to === null) return;
  event.preventDefault();
  event.stopPropagation();
  const target = radios[to]!;
  target.focus();
  if (arrows === "select" && target.getAttribute("aria-checked") !== "true") {
    target.click();
  }
}

/** Gives the picked radio the group's one tab stop, or the first that can be picked. */
function withOneTabStop(children: ReactNode): ReactNode {
  const segments = Children.toArray(children).filter(
    (child): child is ReactElement<ToggleButtonProps> => isValidElement(child),
  );
  const stop =
    segments.find((segment) => segment.props.pressed) ??
    segments.find((segment) => !segment.props.disabledReason) ??
    segments[0];
  return segments.map((segment) =>
    cloneElement(segment, { tabIndex: segment === stop ? 0 : -1 }),
  );
}

/**
 * Track of mutually exclusive quiet ToggleButtons; the pressed segment is the
 * shared selected chip. Themed on panes, dark inside the transport, stacked
 * rows inside a Menu.
 */
export function SegmentedControl({
  label,
  role = "group",
  arrows = "select",
  className,
  describedBy,
  children,
}: Props) {
  const shared = {
    className: className ? `ui-segmented ${className}` : "ui-segmented",
    "aria-label": role === "none" ? undefined : label,
    "aria-describedby": describedBy,
  };
  if (role === "radiogroup") {
    return (
      <div
        role="radiogroup"
        {...shared}
        onKeyDown={(event) => moveInGroup(event, arrows)}
      >
        {withOneTabStop(children)}
      </div>
    );
  }
  return (
    <div role={role} {...shared}>
      {children}
    </div>
  );
}
