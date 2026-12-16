import { useId } from "react";
import { StatusList } from "../../system/StatusList";
import { type OpenedBy, StatusRow } from "../../system/StatusRow";
import type { OutputId } from "../../types/stage";
import type { OutputRow, OutputVerbId } from "./outputLogic";

type Props = {
  rows: readonly OutputRow[];
  next: OutputId | null;
  open: OutputId | null;
  /** Which row holds `tabIndex={0}` when no row carries `aria-current="true"` (list-to-page landing). */
  rovingOpen?: OutputId | null;
  onOpen: (id: OutputId, by: OpenedBy) => void;
  onVerb: (id: OutputVerbId) => void;
};

export function DeliverRail({
  rows,
  next,
  open,
  rovingOpen,
  onOpen,
  onVerb,
}: Props) {
  const nextNote = useId();
  const focusKey = rovingOpen ?? open;
  return (
    <>
      <StatusList
        label="Deliver outputs"
        as="nav"
        roving={{ openKey: focusKey }}
      >
        {rows.map((row) => {
          const current = row.id === open;
          const roving = row.id === focusKey;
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
                rovingCurrent={roving}
                pill={row.id === next ? "Next" : undefined}
                describedBy={row.id === next ? nextNote : undefined}
                action={
                  verb
                    ? {
                        label: verb.label,
                        name: verb.name,
                        disabledReason: verb.disabledReason,
                        tabIndex: roving ? 0 : -1,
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
