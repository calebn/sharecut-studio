import { useNowSec } from "../hooks/useNowSec";
import { type DecisionKind, KIND_META } from "../system/decisionKinds";
import { StatusRow } from "../system/StatusRow";
import { SystemIcon } from "../system/SystemIcon";
import { hasCutsSaved } from "../system/seconds";
import { hintOf, verbOf } from "../system/verbDisplay";
import type { VerbId } from "../system/verbs";
import { Button } from "../ui";
import { formatSpan } from "../utils/formatSpan";
import { formatTimeShort } from "../utils/time";
import type { ReviewGroup } from "./reviewQueueModel";

export type BulkProgress = {
  kind: DecisionKind;
  total: number;
  done?: number;
  startedAtSec?: number;
};

const GERUND: Partial<Record<VerbId, string>> = {
  cut: "Cutting",
  shorten: "Shortening",
  lower: "Lowering",
};

const ELAPSED_AFTER_SEC = 2;

export function BulkRow({ running }: { running: BulkProgress }) {
  const { done, startedAtSec, total } = running;
  const { verb: id } = KIND_META[running.kind];
  const nowSec = useNowSec(startedAtSec !== undefined);
  const elapsed = Math.max(0, nowSec - (startedAtSec ?? nowSec));
  return (
    <StatusRow
      state="running"
      density="inline"
      title={`${GERUND[id] ?? verbOf(id).label} ${total}${done === undefined ? "…" : ""}`}
      detail={
        done !== undefined
          ? `${done} done`
          : elapsed >= ELAPSED_AFTER_SEC
            ? `${formatTimeShort(elapsed)} so far`
            : undefined
      }
      progress={done === undefined ? undefined : done / total}
    />
  );
}

export function GroupHeader({
  group,
  running,
  canDecide,
  onBulk,
  onBulkIds,
  count,
}: {
  group: ReviewGroup;
  running?: BulkProgress;
  canDecide: boolean;
  onBulk?: (group: ReviewGroup) => void;
  onBulkIds?: (ids: readonly string[]) => void;
  count: number | null;
}) {
  const meta = KIND_META[group.kind];
  if (running) return <BulkRow running={running} />;
  const bulk = canDecide ? group.bulk : null;
  const verb = bulk ? verbOf(bulk.verb) : null;
  const heldId = `rv-held-${group.kind}`;
  const bulkLabel =
    bulk && verb
      ? bulk.ids.length === 1
        ? verb.label
        : `${verb.label} all ${bulk.ids.length}`
      : "";
  return (
    <div className="rv-group-head">
      <SystemIcon name={meta.icon} size={16} />
      <span className="rv-group-name">{group.label}</span>
      <span className="sys-mono rv-group-count">
        {count ?? "Count unavailable"}
      </span>
      {bulk && verb?.icon ? (
        <>
          {hasCutsSaved(bulk.savedSeconds) ? (
            <span className="sys-mono">{formatSpan(bulk.savedSeconds)}</span>
          ) : null}
          <Button
            className="rv-bulk"
            aria-label={
              bulk.ids.length === 1 ? `${bulkLabel} this one` : bulkLabel
            }
            aria-describedby={group.held > 0 ? heldId : undefined}
            onClick={() => onBulk?.(group)}
            tip={`${bulkLabel}${hintOf(verbOf("applyAll"))}`}
          >
            <SystemIcon name={verb.icon} size={14} />
            {bulkLabel}
          </Button>
        </>
      ) : null}
      {canDecide
        ? group.byAgent?.map(({ slug, name, ids }) => (
            <Button
              key={slug}
              className="rv-bulk"
              onClick={() => onBulkIds?.(ids)}
            >
              {ids.length === 1
                ? `Approve from ${name}`
                : `Approve all ${ids.length} from ${name}`}
            </Button>
          ))
        : null}
      {group.held > 0 && canDecide ? (
        <span id={heldId} className="sys-mono">
          {group.held} to decide one by one
        </span>
      ) : null}
    </div>
  );
}
