import { useId } from "react";
import { StatusList } from "../../system/StatusList";
import { type OpenedBy, StatusRow } from "../../system/StatusRow";
import type { OutputId } from "../../types/stage";
import type { OutputRow, OutputVerbId } from "./outputLogic";

type Props = {
  rows: readonly OutputRow[];
  next: OutputId | null;
  open: OutputId | null;
  onOpen: (id: OutputId, by: OpenedBy) => void;
  onVerb: (id: OutputVerbId) => void;
};

/**
 * The five outputs as a roving list in a `nav`. Each row is a row control that
 * opens its output and at most one verb beside it; only the open row's two
 * controls are tab stops. Next is a pill the name leaves out and the
 * description adds.
 */
export function DeliverRail({ rows, next, open, onOpen, onVerb }: Props) {
  const nextNote = useId();
  return (
    <>
      <StatusList label="Deliver outputs" as="nav" roving={{ openKey: open }}>
        {rows.map((row) => {
          const current = row.id === open;
          const verb = row.verb;
          return (
            <div key={row.id} className="dv-rail-row" data-output-row={row.id}>
              <StatusRow
                state={row.state}
                title={row.title}
                detail={row.status}
                progress={row.progress}
                onOpen={(by) => onOpen(row.id, by)}
                current={current}
                pill={row.id === next ? "Next" : undefined}
                describedBy={row.id === next ? nextNote : undefined}
                action={
                  verb
                    ? {
                        label: verb.label,
                        name: verb.name,
                        disabledReason: verb.disabledReason,
                        tabIndex: current ? 0 : -1,
                        onAction: () => onVerb(verb.id),
                      }
                    : undefined
                }
              />
            </div>
          );
        })}
      </StatusList>
      <span id={nextNote} hidden>
        , suggested next
      </span>
    </>
  );
}
