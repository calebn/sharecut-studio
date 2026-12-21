import { InspectorRow } from "../../system/InspectorRow";
import { type ShotHandlers, useShotSectionsFor } from "./shotSections";

export function ShotSections({
  shotId,
  handlers,
}: {
  readonly shotId: string | null;
  readonly handlers?: ShotHandlers;
}) {
  const sections = useShotSectionsFor(shotId, handlers);
  if (!sections) return null;
  return (
    <div className="sys-inspector-rows">
      {sections.map((section) => (
        <section
          key={section.id}
          className="shot-section"
          aria-label={section.title}
        >
          {section.title ? (
            <h5 className="shot-section-title">{section.title}</h5>
          ) : null}
          {section.rows.map((row) => (
            <InspectorRow key={row.id} row={row} rowMarker="omit" />
          ))}
        </section>
      ))}
    </div>
  );
}
