import { useEffect, useRef } from "react";
import {
  VIDEO_BUDGET_NOTICE,
  videoBudgetOf,
} from "../../stages/deliver/tunnelStatusCopy";
import { useDawStore } from "../../state/dawStore";
import type { TunnelStatus, VideoBudget } from "../../types/tunnel";
import { inviteSheetShown } from "./shareVisit";

/** Tell the host once when the month's video runs low, and once when it runs out. The open Invite sheet already says it. */
export function useVideoBudgetNotice(tunnel: TunnelStatus | null): void {
  const announceStatus = useDawStore((s) => s.announceStatus);
  const told = useRef<VideoBudget | null>(null);
  const connected = tunnel?.state === "online" || tunnel?.state === "limited";
  const budget = videoBudgetOf(tunnel);
  useEffect(() => {
    if (!connected || told.current === budget) return;
    told.current = budget;
    if (!budget || inviteSheetShown(useDawStore.getState())) return;
    announceStatus(VIDEO_BUDGET_NOTICE[budget]);
  }, [announceStatus, budget, connected]);
}
