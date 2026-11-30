import { type Ref, useState } from "react";
import {
  AdvancedSteps,
  type AdvancedStepsProps,
} from "../../stages/prepare/AdvancedSteps";
import {
  PrepareView,
  type PrepareViewProps,
} from "../../stages/prepare/PrepareView";
import type { ShellBreakpoint } from "../../state/types";
import { Sheet } from "../../system/Sheet";
import type { DrawerDetent } from "../../ui/BottomSheet";
import { HostBody } from "./HostBody";
import type { HostState, LoadFailure } from "./hostModels";

export type PrepareStageViewProps = {
  shell: ShellBreakpoint;
  state: HostState;
  failure?: LoadFailure | null;
  scrollRef?: Ref<HTMLDivElement>;
  view: PrepareViewProps;
  advanced: {
    open: boolean;
    onClose: () => void;
    props: AdvancedStepsProps;
  };
};

/** Prepare: the stage view inside the host's scroller, with the Advanced steps sheet. */
export function PrepareStageView({
  shell,
  state,
  failure,
  scrollRef,
  view,
  advanced,
}: PrepareStageViewProps) {
  const [chosen, setChosen] = useState<DrawerDetent | null>(null);
  const [wasOpen, setWasOpen] = useState(advanced.open);
  if (advanced.open !== wasOpen) {
    setWasOpen(advanced.open);
    setChosen(null);
  }
  const { groups, selectedId } = advanced.props;
  const inStep = groups.some((group) =>
    group.steps.some((step) => step.id === selectedId),
  );
  const [wasInStep, setWasInStep] = useState(inStep);
  if (inStep !== wasInStep) {
    setWasInStep(inStep);
    if (chosen === "peek") setChosen(null);
  }
  const detent = chosen ?? (inStep ? "half" : "full");
  return (
    <HostBody
      stage="prepare"
      shell={shell}
      state={state}
      failure={failure}
      scrollRef={scrollRef}
    >
      <PrepareView {...view} />
      <Sheet
        form={shell === "phone" ? "bottom" : "centered"}
        title="Advanced steps"
        open={advanced.open}
        onClose={advanced.onClose}
        detent={detent}
        onDetentChange={setChosen}
        animateDetent
      >
        <AdvancedSteps {...advanced.props} />
      </Sheet>
    </HostBody>
  );
}
