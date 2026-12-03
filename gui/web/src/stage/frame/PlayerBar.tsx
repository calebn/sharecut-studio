import { useState } from "react";
import type { HistoryButtonsProps } from "../../system/HistoryButtons";
import { Player } from "../../system/Player";
import { usePlayerProps } from "./usePlayerProps";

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
  const props = usePlayerProps(
    form,
    (next) => setExpanded(next === "expanded"),
    { frameReconnect: true },
  );
  return <Player {...props} history={history} />;
}
