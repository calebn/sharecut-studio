import { hostRecordsMic } from "./hostRecording";
import { useRecordHostStore } from "./hostStore";
import { hostVideoAlert } from "./hostVideoCopy";
import type { HostVideoState, HostVideoStop } from "./hostVideoWriter";
import { liveTakeOpen } from "./liveCommentQueue";

/** Why the video of this take stopped; a stop in an earlier take says nothing of it. */
export function stoppedInTake(
  { stopped }: HostVideoState,
  takeIndex: number,
): HostVideoStop | null {
  return stopped?.takeIndex === takeIndex ? stopped.why : null;
}

/** What the Alert slot says of the host's video in the open take; null when it is recorded as it should be. */
export function useHostVideoAlert(): string | null {
  return useRecordHostStore(({ snapshot, hostVideo, hostCamera }) =>
    snapshot
      ? hostVideoAlert({
          declined: !hostRecordsMic(snapshot),
          takeOpen: liveTakeOpen(snapshot.state),
          stopped:
            stoppedInTake(hostVideo, snapshot.take_index) ??
            hostCamera.overloaded,
          faulty: hostCamera.faulty,
        })
      : null,
  );
}

/** Whether the open take has lost the host's video, their camera included. */
export function useHostVideoTrouble(): boolean {
  const alert = useHostVideoAlert();
  const cameraLost = useRecordHostStore(
    ({ snapshot, hostCamera }) =>
      hostCamera.lost &&
      liveTakeOpen(snapshot?.state) &&
      hostRecordsMic(snapshot),
  );
  return alert !== null || cameraLost;
}
