import { useDaw } from "../../state/useDaw";
import { InspectorRow } from "../../system/InspectorRow";
import { useEnvelopePointSections } from "./envelopePointSections";

/** The point's rows as the touch sheet carries them. */
export function EnvelopePointBody() {
  const sections = useEnvelopePointSections(useDaw((s) => s.selection));
  return (
    <div className="sys-inspector-rows">
      {sections?.flatMap((section) =>
        section.rows.map((row) => (
          <InspectorRow key={row.id} row={row} rowMarker="id" />
        )),
      )}
    </div>
  );
}
