import { useEffect } from "react";
import { CoachTip } from "../../../system/CoachTip";
import { useCoachTip } from "../../../system/useCoachTip";

/**
 * Teaches the phone's first selection gesture once: a tap only seeks, and
 * touch and hold is what selects a word and brings Hear, Cut and Fix text.
 * Raised when the Script has words, hung above the foot of the Script so the
 * dock stays clear, and gone on the next press.
 */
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
        onDismiss={tip.dismiss}
      >
        <span />
      </CoachTip>
    </div>
  );
}
