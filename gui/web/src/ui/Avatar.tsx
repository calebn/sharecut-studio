import type { CSSProperties } from "react";
import { initials, presenceColorVar } from "../presence/colors";
import { Icon } from "./Icon";
import { tip } from "./tip";

type Props = {
  name: string;
  colorIndex?: number;
  sessionRole?: string;
  size?: "sm" | "md";
  ring?: "none" | "dashed" | "solid";
  badge?: number;
  tip?: string;
};

export function Avatar({
  name,
  colorIndex,
  sessionRole,
  size = "md",
  ring = "none",
  badge,
  tip: tipProp,
}: Props) {
  const said = tipProp ?? name;
  const classes = [
    "ui-avatar",
    size === "sm" ? "ui-avatar--sm" : "",
    ring === "dashed" ? "ui-avatar--ring-dashed" : "",
    ring === "solid" ? "ui-avatar--ring-solid" : "",
  ]
    .filter(Boolean)
    .join(" ");
  return (
    <span
      className={classes}
      style={
        { "--avatar-color": presenceColorVar(colorIndex) } as CSSProperties
      }
      {...tip(said)}
    >
      {sessionRole === "agent" ? (
        <Icon name="agent" label={said} size={size === "sm" ? 12 : 14} />
      ) : (
        initials(name)
      )}
      {badge != null && badge > 0 ? (
        <span className="ui-avatar-badge" aria-hidden>
          {badge > 9 ? "9+" : badge}
        </span>
      ) : null}
    </span>
  );
}
