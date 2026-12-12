import type { ReactNode } from "react";

export type InspectorRowData = {
  id: string;
  /** A row without a label gives the control the whole width. */
  label?: string;
  control: ReactNode;
};

type InspectorRowProps = {
  row: InspectorRowData;
  rowMarker: "id" | "omit";
};

export function InspectorRow({ row, rowMarker }: InspectorRowProps) {
  return (
    <div
      className="sys-inspector-row"
      data-row={rowMarker === "id" ? row.id : undefined}
      data-unlabelled={row.label ? undefined : ""}
    >
      {row.label ? (
        <span className="sys-inspector-label">{row.label}</span>
      ) : null}
      <div className="sys-inspector-slot">{row.control}</div>
    </div>
  );
}
