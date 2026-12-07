import type { ReactNode } from "react";

import { type PillTone, pillClassName } from "./pillClassName";

export type { PillTone };

type Props = {
  tone?: PillTone;
  title?: string;
  className?: string;
  /** Id of text that describes the chip; the chip then takes keyboard focus so it can be read. */
  describedBy?: string;
  children: ReactNode;
};

/** Read-only status chip (render health, errors, session region). */
export function Pill({
  tone = "neutral",
  title,
  className,
  describedBy,
  children,
}: Props) {
  const classes = pillClassName(tone, className);
  return (
    <span
      className={classes}
      title={title}
      aria-describedby={describedBy}
      tabIndex={describedBy ? 0 : undefined}
    >
      {children}
    </span>
  );
}
