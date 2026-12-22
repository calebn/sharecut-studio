import { useEffect } from "react";
import { CoachTip } from "../../../system/CoachTip";
import { useCoachTip } from "../../../system/useCoachTip";

/** A phone tap only seeks; touch and hold is what selects a word, so the Script teaches that once. */
export function SelectWordTip({ ready }: { ready: boolean }) {
  const tip = useCoachTip("selectWord");
  const { show } = tip;
  useEffect(() => {
    if (ready) show();
  }, [ready, show]);
  return (
    <div className="sys-script-select-tip">
      <CoachTip
        text={tip.text}
        shown={tip.shown}
        placement="above"
        edge
        onDismiss={tip.dismiss}
      >
        <span />
      </CoachTip>
    </div>
  );
}
