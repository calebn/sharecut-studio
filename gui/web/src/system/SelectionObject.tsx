import { useContext } from "react";
import { tip } from "../ui/tip";
import { DockNameContext } from "./dockNameContext";
import type { SystemIconName } from "./icons";
import { SystemIcon } from "./SystemIcon";

export function SelectionObject({
  icon,
  name,
  tip: tipProp,
  onInspect,
  dot,
}: {
  icon: SystemIconName;
  name: string;
  tip?: string;
  onInspect?: () => void;
  dot?: "sure" | "unsure";
}) {
  const mode = useContext(DockNameContext);
  const inspect = mode === "bare" ? undefined : onInspect;
  const classes = ["sys-actions-object"];
  if (mode === "hidden") classes.push("sys-actions-object--hidden");
  if (inspect) classes.push("sys-actions-object--inspect");
  return (
    <span
      className={classes.join(" ")}
      {...tip(tipProp ?? { text: name, drawnOnly: true })}
      data-inspectable={onInspect ? "" : undefined}
    >
      {dot ? (
        <span
          className="sys-actions-object-dot"
          data-confidence={dot}
          aria-hidden="true"
        />
      ) : null}
      {inspect ? null : <SystemIcon name={icon} size={16} />}
      <span className="sys-actions-object-name">{name}</span>
      {inspect ? (
        <>
          <SystemIcon name="chevron-up" size={12} />
          <button
            type="button"
            className="sys-actions-object-cue"
            aria-hidden="true"
            tabIndex={-1}
            onClick={(event) => {
              event.currentTarget
                .closest(".sys-actions--dock")
                ?.querySelector<HTMLElement>(".sys-actions-grip")
                ?.focus();
              inspect();
            }}
          />
        </>
      ) : null}
    </span>
  );
}
