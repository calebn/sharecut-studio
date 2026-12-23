import { memo, useEffect } from "react";
import { useShallow } from "zustand/react/shallow";
import { runPointerCommand } from "../../commands/pointer";
import { useViewportClass } from "../../hooks/useViewportClass";
import { useDawStore } from "../../state/dawStore";
import { stageRoleOf, stagesForRole } from "../../state/stageRoutes";
import { Cover } from "../../system/Cover";
import { stageLabel } from "../../system/verbs";
import { isHostRole } from "../../utils/can";
import { entryOf } from "../../utils/studioPrefetch";
import { HostBody } from "./HostBody";
import { stageAvailable } from "./hostModels";
import { StageCodeCover } from "./StageCodeCover";
import {
  prefetchStage,
  prefetchStagesFor,
  type StageProps,
  stageViewOf,
  useStageCode,
} from "./stageCode";

/** How long the open stage has the connection to itself before the others follow. */
const OTHER_STAGES_AFTER_MS = 2000;

// The stage a page most likely opens on, asked for while the link or the episode is read.
const entry = entryOf(window.location);
if (entry === "review") prefetchStage("review");
if (entry === "project") prefetchStage("edit");

export type StageHostProps = StageProps & {
  /** The 4 s Retry of the loading skeleton: the same bootstrap retry as Try again. */
  onRetryLoad?: () => void;
};

function StageHostAdapter({
  viewAnchor,
  guestShare = false,
  loadFailure,
  onRetryLoad,
}: StageHostProps) {
  const { stage, guestMode, loaded, projectPath, projectEpoch } = useDawStore(
    useShallow((s) => ({
      stage: s.stage,
      guestMode: s.guestMode,
      projectPath: s.projectPath,
      projectEpoch: s.projectEpoch,
      loaded: s.project != null,
    })),
  );
  const shell = useViewportClass();
  const role = stageRoleOf(guestMode);
  // A link's role is known only with the project, so nothing is judged before then.
  const judged = loaded || (!guestShare && guestMode == null);
  const available = stageAvailable(stage, role);
  const first = stagesForRole(role)[0] ?? "review";
  const view =
    !judged && guestMode == null
      ? "review" // Every link opens it.
      : stageViewOf(available ? stage : first, role);
  const { Stage, failed } = useStageCode(view);
  const settled = judged && loaded && Stage !== undefined;
  useEffect(() => {
    if (!settled) return;
    const timer = window.setTimeout(
      () => prefetchStagesFor(role),
      OTHER_STAGES_AFTER_MS,
    );
    return () => window.clearTimeout(timer);
  }, [settled, role]);
  if (judged && !available) {
    // A deep link or a stale stage names something this link cannot open.
    return (
      <Cover
        size="region"
        glyph="triangle-alert"
        title="This link can't open that"
        primary={{
          label: `Go to ${stageLabel(first)}`,
          onClick: () => runPointerCommand(`stage.${first}`),
        }}
      >
        Your link doesn't include this part of the project.
      </Cover>
    );
  }
  if (judged && !Stage && !loadFailure && failed) {
    return <StageCodeCover stage={stage} guest={!isHostRole(role)} />;
  }
  if (!judged || !Stage) {
    return (
      <HostBody
        stage={stage}
        shell={shell}
        state={loadFailure ? "error" : "loading"}
        failure={loadFailure}
        // Retry reads the project again, which does nothing for a slow stage file.
        onRetry={loaded ? undefined : onRetryLoad}
      >
        {null}
      </HostBody>
    );
  }
  return (
    <Stage
      key={view === "review" ? `${projectPath}:${projectEpoch}` : view}
      viewAnchor={view === "edit" ? viewAnchor : undefined}
      guestShare={guestShare}
      loadFailure={loadFailure}
    />
  );
}

/**
 * Picks the host for the open stage. Role-gated: a link that cannot open the
 * stage gets a Cover with a way to its first allowed stage, never a control
 * it cannot use. Mounted by the frame as its children at the swap.
 */
export const StageHost = memo(StageHostAdapter);
