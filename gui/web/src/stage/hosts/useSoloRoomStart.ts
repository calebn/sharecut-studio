import { useEffect, useState } from "react";
import { resolveParkedTarget } from "../../edit/pickupTarget";
import type { HostRoom } from "../../record";
import { useDawStore } from "../../state/dawStore";
import type { ProjectView } from "../../types/project";
import { isOff } from "../../ui/focusTarget";
import { useOutsidePointerDown } from "../../ui/useOutsidePointerDown";
import { STAGE_BODY_ID } from "../frame/StageFrameView";
import { startDisabledReason } from "./recordStageModel";

type SoloRoomStartInput = {
  readonly room: HostRoom;
  readonly project: ProjectView | null;
  readonly state: string | undefined;
  readonly hasSnapshot: boolean;
  readonly startPromptOpen?: boolean;
};

export function useSoloRoomStart({
  room,
  project,
  state,
  hasSnapshot,
  startPromptOpen = false,
}: SoloRoomStartInput) {
  const lobbyShown = hasSnapshot && state === "lobby";
  const settled = !room.transportBusy;
  const startReady =
    hasSnapshot &&
    room.control !== null &&
    !startDisabledReason(room.startBlocked, room.blockers);
  const pendingTarget = useDawStore((s) => s.pendingRecordTarget);
  const [focusStart, setFocusStart] = useState(false);
  const [ours, setOurs] = useState(false);
  const opened = () => {
    setFocusStart(true);
    setOurs(true);
  };
  useEffect(() => {
    if (pendingTarget) setOurs(true);
    else if (!hasSnapshot) setOurs(false);
  }, [pendingTarget, hasSnapshot]);
  useOutsidePointerDown({
    enabled: focusStart,
    capture: true,
    onOutside: () => setFocusStart(false),
  });
  useEffect(() => {
    if (!focusStart) return;
    const moved = (event: FocusEvent) => {
      const target = event.target;
      if (
        target instanceof HTMLElement &&
        !target.classList.contains("sys-record-btn") &&
        target.id !== STAGE_BODY_ID
      ) {
        setFocusStart(false);
      }
    };
    document.addEventListener("focusin", moved, true);
    return () => document.removeEventListener("focusin", moved, true);
  }, [focusStart]);
  useEffect(() => {
    if (
      focusStart &&
      (state === "recording" || state === "paused" || state === "stopped")
    ) {
      setFocusStart(false);
    }
  }, [focusStart, state]);
  useEffect(() => {
    if (!focusStart || !lobbyShown || !settled || startPromptOpen) return;
    const start = document.querySelector<HTMLButtonElement>(".sys-record-btn");
    if (start && document.activeElement === start) return;
    if (startReady && start && !isOff(start)) {
      start.focus({ preventScroll: true });
      return;
    }
    const active = document.activeElement;
    const stage = document.getElementById(STAGE_BODY_ID);
    if (!active || active === document.body) {
      stage?.focus({ preventScroll: true });
    }
  });
  const onCreateRoom = () => {
    if (
      pendingTarget &&
      resolveParkedTarget(pendingTarget, project).kind === "gone"
    ) {
      useDawStore.getState().setPendingRecordTarget(null);
    }
    void room.runCommandAsync("record.createRoom").then((outcome) => {
      if (outcome.status === "ok") opened();
    });
  };
  const onCreateSoloRoom =
    pendingTarget && resolveParkedTarget(pendingTarget, project).kind === "ok"
      ? () => {
          void room
            .runCommandAsync("record.createRoom", { copyLink: false })
            .then((outcome) => {
              if (outcome.status === "ok") opened();
            });
        }
      : undefined;
  return { onCreateRoom, onCreateSoloRoom, ourRoom: ours };
}
