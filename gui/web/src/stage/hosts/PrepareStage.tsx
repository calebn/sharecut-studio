import { memo, useCallback } from "react";
import { useProfilePreparation } from "../../hooks/useLevelProfileWarm";
import { useViewportClass } from "../../hooks/useViewportClass";
import { LearnedWordsHost } from "../../stages/prepare/LearnedWordsHost";
import { SplitSpeakersPanel } from "../../stages/prepare/SplitSpeakersPanel";
import { TopologyCards } from "../../stages/prepare/TopologyCard";
import { usePrepareModel } from "../../stages/prepare/usePrepareModel";
import { useProjectTopology } from "../../stages/prepare/useProjectTopology";
import { useDawStore } from "../../state/dawStore";
import { useKeepFocusInView } from "../../ui/useKeepFocusInView";
import { useStageScroll } from "../useStageScroll";
import { hostStateOf, type LoadFailure } from "./hostModels";
import { PrepareStageView } from "./PrepareStageView";

export type PrepareStageProps = {
  loadFailure?: LoadFailure | null;
};

const LEARNED = <LearnedWordsHost />;

function PrepareStageAdapter({ loadFailure }: PrepareStageProps) {
  const loaded = useDawStore((s) => s.project != null);
  const shell = useViewportClass();
  const saveScroll = useStageScroll("prepare", "body");
  const keepFocusInView = useKeepFocusInView();
  const scrollRef = useCallback(
    (node: HTMLElement | null) => {
      saveScroll(node);
      const stopKeeping = keepFocusInView(node);
      return () => {
        saveScroll(null);
        stopKeeping?.();
      };
    },
    [saveScroll, keepFocusInView],
  );
  const model = usePrepareModel();
  const profilePreparation = useProfilePreparation();
  const topologyCards = useProjectTopology();
  const topology =
    topologyCards.length > 0 ? (
      <TopologyCards cards={topologyCards} />
    ) : undefined;
  const splitSpeakers =
    model.splitSpeakers.tracks.length > 0 ? (
      <SplitSpeakersPanel {...model.splitSpeakers} />
    ) : undefined;
  return (
    <PrepareStageView
      shell={shell}
      state={hostStateOf(loaded ? true : null, loadFailure)}
      failure={loadFailure}
      scrollRef={scrollRef}
      view={{
        ...model.view,
        profilePreparation,
        topology,
        splitSpeakers,
        learned: LEARNED,
      }}
      advanced={model.advanced}
    />
  );
}

/**
 * The Prepare stage host: the stage view, bound to the project and the
 * pipeline job. Host only; the frame never offers it to a guest.
 */
export const PrepareStage = memo(PrepareStageAdapter);
