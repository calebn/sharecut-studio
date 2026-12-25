import type { ReactNode } from "react";

import { type PillTone, pillClassName } from "./pillClassName";
import { type TipSpec, tip } from "./tip";

export type { PillTone };

type Props = {
  tone?: PillTone;
  tip?: TipSpec;
  className?: string;
  describedBy?: string;
  children: ReactNode;
};

/** Read-only status chip (render health, errors, session region). */
export function Pill({
  tone = "neutral",
  tip: tipProp,
  className,
  describedBy,
  children,
}: Props) {
  const classes = pillClassName(tone, className);
  return (
    <span
      className={classes}
      {...tip(tipProp, { "aria-describedby": describedBy })}
      tabIndex={describedBy ? 0 : undefined}
    >
      {children}
    </span>
  );
}
