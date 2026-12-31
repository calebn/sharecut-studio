import { type KeyboardEvent, useCallback, useState } from "react";
import { reviewHear } from "../../review/reviewHear";
import { stageActionFor } from "../../review/reviewKeys";
import type { HistoryButtonsProps } from "../../system/HistoryButtons";
import { Player, type PlayerProps } from "../../system/Player";
import { usePlayerProps } from "./usePlayerProps";

function hearFromPlayer(event: KeyboardEvent<HTMLElement>) {
  const { canHear, hear } = reviewHear.get();
  if (!canHear) return;
  const action = stageActionFor(event.nativeEvent);
  if (action !== "hearBefore" && action !== "hearAfter") return;
  event.preventDefault();
  hear(action === "hearBefore" ? "A" : "B");
}

/**
 * The Player on every stage but Record. The bar form expands into a
 * Sheet-height card with the chapters: on a phone a tap of the time, elsewhere
 * a chevron the bar shows only once it has dropped a control; the `dock`
 * placement (phone guest Review) never expands.
 */
export function PlayerBar({
  placement = "bar",
  history,
}: {
  placement?: "bar" | "dock";
  history?: HistoryButtonsProps;
}) {
  const [expanded, setExpanded] = useState(false);
  const form = placement === "dock" ? "dock" : expanded ? "expanded" : "bar";
  const onFormChange = useCallback(
    (next: PlayerProps["form"]) => setExpanded(next === "expanded"),
    [],
  );
  const props = usePlayerProps(form, onFormChange, { frameReconnect: true });
  return <Player {...props} history={history} onKeyDown={hearFromPlayer} />;
}
