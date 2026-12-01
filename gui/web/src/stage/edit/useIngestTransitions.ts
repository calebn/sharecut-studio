import { useEffect, useRef } from "react";
import { useDawStore } from "../../state/dawStore";
import { STAGE_BODY_ID } from "../frame/StageFrameView";
import type { EditWorkspaceState } from "./EditWorkspaceView";

export function useIngestTransitions(
  state: EditWorkspaceState,
  root: HTMLElement | null,
) {
  const previous = useRef(state);
  useEffect(() => {
    const was = previous.current;
    previous.current = state;
    if (state === "ingest") useDawStore.getState().setEditSurface("lanes");
    if (!["ingest>arrange", "arrange>ingest"].includes(`${was}>${state}`))
      return;
    const active = document.activeElement;
    if (active && active !== document.body && !root?.contains(active)) return;
    const next =
      state === "ingest"
        ? root?.querySelector<HTMLElement>(".sys-start--import")
        : document.getElementById(STAGE_BODY_ID);
    next?.focus();
  }, [state, root]);
}
