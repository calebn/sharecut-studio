import type { ButtonHTMLAttributes, ReactNode, Ref } from "react";
import { type DisabledReasonProps, gateProps } from "./disabledReason";
import type { TipSpec } from "./tip";

export type ToggleButtonProps = Omit<
  ButtonHTMLAttributes<HTMLButtonElement>,
  "aria-pressed" | "disabled" | "title"
> &
  DisabledReasonProps & {
    pressed: boolean;
    ref?: Ref<HTMLButtonElement>;
    /** Quieter chrome (tabs, segmented tools). */
    quiet?: boolean;
    tip?: TipSpec;
    children: ReactNode;
  };

/** Tab / filter / mode toggle that mirrors pressed state via `active` class. */
export function ToggleButton({
  pressed,
  quiet = false,
  className,
  type = "button",
  disabledReason,
  tip: tipProp,
  children,
  ...rest
}: ToggleButtonProps) {
  const checkable = rest.role === "menuitemradio" || rest.role === "radio";
  const stateProps = checkable
    ? { "aria-checked": pressed }
    : { "aria-pressed": pressed };
  const classes = [
    "ui-control",
    quiet ? "ui-control--quiet" : "",
    pressed ? "active" : "",
    className,
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <button
      type={type}
      className={classes}
      {...gateProps(disabledReason, rest, { tip: tipProp })}
      {...stateProps}
    >
      {children}
    </button>
  );
}
