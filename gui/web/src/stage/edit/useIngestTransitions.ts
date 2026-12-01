import { useEffect, useRef } from "react";
import { useDawStore } from "../../state/dawStore";
import { STAGE_BODY_ID } from "../frame/StageFrameView";
import type { EditWorkspaceState } from "./EditWorkspaceView";

export function useIngestTransitions(
  state: EditWorkspaceState,
  root: HTMLElement | null,
) {
  const previous = useRef(state);
  const pending = useRef<EditWorkspaceState | null>(null);
  useEffect(() => {
    const was = previous.current;
    previous.current = state;
    if (state === "ingest") useDawStore.getState().setEditSurface("lanes");
    if (was !== state) {
      const crossed =
        (was === "ingest" && state === "arrange") ||
        (was === "arrange" && state === "ingest");
      pending.current = crossed ? state : null;
    }
    const target = pending.current;
    if (!target) return;
    if (target === "ingest" && !root?.isConnected) return;
    pending.current = null;
    const active = document.activeElement;
    if (active && active !== document.body && !root?.contains(active)) return;
    const next =
      target === "ingest"
        ? root?.querySelector<HTMLElement>(".sys-start--import")
        : document.getElementById(STAGE_BODY_ID);
    next?.focus();
  }, [state, root]);
}
