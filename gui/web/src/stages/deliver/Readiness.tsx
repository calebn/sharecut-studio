import { useId } from "react";
import { Skeleton } from "../../system/Skeleton";
import { StatusRow } from "../../system/StatusRow";
import type { StageId } from "../../types/stage";
import { type ReadinessRow, readinessSummary } from "./deliverLogic";

type Props = {
  rows: readonly ReadinessRow[];
  state?: "ready" | "loading";
  /** Opens the stage with the item selected. */
  onFix: (stage: StageId, target?: string) => void;
} & (
  | { variant?: "section"; open?: never; onToggle?: never }
  | {
      /** The Deliver rail header: the heading is a toggle and the rows show only while open. */
      variant: "rail";
      /** The person's toggle for this session; null opens it while a row needs you. */
      open: boolean | null;
      onToggle: (open: boolean) => void;
    }
);

/** Nothing here blocks Export. */
export function Readiness({
  rows,
  state = "ready",
  onFix,
  variant = "section",
  open = null,
  onToggle,
}: Props) {
  const id = useId();
  const listId = useId();
  if (state === "loading") {
    return (
      <section className="dv-readiness" aria-label="Readiness">
        <Skeleton layout="list" rows={4} />
      </section>
    );
  }
  const rail = variant === "rail";
  const shown = rail
    ? (open ?? rows.some((row) => row.state === "needs-you"))
    : true;
  const summary = readinessSummary(rows);
  return (
    <section
      className="dv-readiness"
      data-variant={rail ? "rail" : undefined}
      aria-labelledby={id}
    >
      {rail ? (
        <h2 id={id} className="dv-section-title">
          <button
            type="button"
            className="sys-status-toggle dv-readiness-toggle"
            aria-expanded={shown}
            aria-controls={shown ? listId : undefined}
            onClick={() => onToggle?.(!shown)}
          >
            {summary}
          </button>
        </h2>
      ) : (
        <h2 id={id} className="dv-section-title" aria-live="polite">
          {summary}
        </h2>
      )}
      {shown ? (
        <ul id={rail ? listId : undefined} className="dv-readiness-list">
          {rows.map((row) => {
            const fix = row.fix;
            return (
              <li key={row.id}>
                <StatusRow
                  state={row.state}
                  title={row.title}
                  detail={row.detail}
                  action={
                    fix
                      ? {
                          label: fix.label,
                          ...(fix.name ? { name: fix.name } : {}),
                          onAction: () => onFix(fix.stage, fix.target),
                        }
                      : undefined
                  }
                />
              </li>
            );
          })}
        </ul>
      ) : null}
    </section>
  );
}
