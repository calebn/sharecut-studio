import { useDaw } from "../../state/useDaw";
import { InspectorRow } from "../../system/InspectorRow";
import { useSelectionSections } from "./selectionSections";

export function SectionsBody({ withRange }: { withRange: boolean }) {
  const sections = useSelectionSections(useDaw((s) => s.selection));
  return (
    <div className="sys-inspector-rows">
      {sections
        ?.filter((section) => withRange || section.id !== "range")
        .flatMap((section) =>
          section.rows.map((row) => (
            <InspectorRow
              key={`${section.id}:${row.id}`}
              row={row}
              rowMarker="omit"
            />
          )),
        )}
    </div>
  );
}
