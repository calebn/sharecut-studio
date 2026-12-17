import { useAfter } from "../hooks/useAfter";
import { useDocumentTitle } from "../hooks/useDocumentTitle";
import { useLandscape } from "../hooks/useLandscape";
import { useViewportClass } from "../hooks/useViewportClass";
import { RoomView } from "../system/RoomView";
import { roomViewerWidth } from "../system/roomViewModel";
import { SKELETON_RETRY_MS } from "../system/Skeleton";

export function GuestLoadingView({
  retried,
  onRetry,
}: {
  retried: boolean;
  onRetry: () => void;
}) {
  const shell = useViewportClass();
  const viewerWidth = roomViewerWidth(shell, useLandscape());
  const slow = useAfter(SKELETON_RETRY_MS);
  useDocumentTitle("Joining the room | ShareCut Studio");
  return (
    <RoomView
      lookingIn={0}
      loading
      focusTitle={retried}
      page
      seat="guest"
      title="Recording"
      people={[]}
      phase={{ kind: "waiting" }}
      viewerWidth={viewerWidth}
      alerts={slow ? [{ kind: "connecting", onAction: onRetry }] : []}
      notes={[]}
      selfName=""
      onSendNote={() => false}
    />
  );
}
