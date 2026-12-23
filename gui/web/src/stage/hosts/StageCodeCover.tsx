import { Cover } from "../../system/Cover";
import { stageLabel } from "../../system/verbs";
import type { StageId } from "../../types/stage";

/**
 * The stage's code did not arrive. The rest of the studio stays up, so a recording or
 * a playing mix goes on. Only a reload is offered, as `ReloadCover` does, because some
 * browsers remember a file that failed until then.
 */
export function StageCodeCover({
  stage,
  guest,
}: {
  stage: StageId;
  guest: boolean;
}) {
  return (
    <div role="alert">
      <Cover
        size="region"
        glyph="cloud-off"
        title={`${stageLabel(stage)} didn't load`}
        primary={{ label: "Reload", onClick: () => window.location.reload() }}
      >
        {guest
          ? "Check your internet connection, then reload the page."
          : "Check that ShareCut is still running on this computer, then reload the page."}
      </Cover>
    </div>
  );
}
