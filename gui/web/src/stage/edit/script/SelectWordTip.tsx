import { useEffect } from "react";
import { CoachTip } from "../../../system/CoachTip";
import { useCoachTip } from "../../../system/useCoachTip";

/** Touch and hold selects a word in one step, past the tap and Select, so the phone Script teaches it once. */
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
