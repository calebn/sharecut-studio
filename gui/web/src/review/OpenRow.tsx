import { memo } from "react";
import type { DecisionKind } from "../system/decisionKinds";
import { QueueRow, type QueueRowProps } from "../system/QueueRow";

type OpenRowProps = Omit<
  QueueRowProps,
  "onSelect" | "onVerb" | "onKeep" | "decided"
> & {
  id: string;
  canVerb: boolean;
  canKeep: boolean;
  /** These take the item, so one stable function serves every row. */
  onPick: (id: string, kind: DecisionKind) => void;
  onVerb: (id: string) => void;
  onKeep: (id: string) => void;
};

/**
 * One undecided row. Memoized, so a step through a long queue draws the two
 * rows that change, not all of them. A row's data is compared prop by prop.
 */
export const OpenRow = memo(function OpenRow({
  id,
  canVerb,
  canKeep,
  onPick,
  onVerb,
  onKeep,
  ...row
}: OpenRowProps) {
  return (
    <QueueRow
      {...row}
      onSelect={() => onPick(id, row.kind)}
      onVerb={canVerb ? () => onVerb(id) : undefined}
      onKeep={canKeep ? () => onKeep(id) : undefined}
    />
  );
});
