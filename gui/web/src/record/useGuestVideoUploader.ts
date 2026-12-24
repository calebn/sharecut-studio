import {
  useCallback,
  useInsertionEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { guestVideoTransport, type VideoAuth } from "./upload/videoHttp";
import {
  createGuestVideoUploader,
  type GuestVideoUploader,
} from "./upload/videoSegmentUpload";

export function useGuestVideoUploader({
  token,
  enabled,
  participantId,
  lease,
  connected,
  accessEnded,
}: {
  token: string;
  enabled: boolean;
  participantId: string | null;
  lease: string | null;
  connected: boolean;
  accessEnded: boolean;
}): { videoUploader: GuestVideoUploader; resumeVideo: () => void } {
  const auth: VideoAuth | null =
    participantId && lease && !accessEnded ? { participantId, lease } : null;
  const authRef = useRef(auth);
  useInsertionEffect(() => {
    authRef.current = auth;
  });
  const base = useMemo(() => {
    const transport = guestVideoTransport(token, () => authRef.current);
    return {
      ...createGuestVideoUploader(transport),
      status: transport.status,
    };
  }, [token]);
  const [nonce, setNonce] = useState(0);
  const resumeVideo = useCallback(() => setNonce((value) => value + 1), []);
  const wakeKey =
    connected && auth
      ? `${auth.participantId}:${auth.lease}:${String(nonce)}`
      : null;
  return {
    videoUploader: enabled ? { ...base, wakeKey } : null,
    resumeVideo,
  };
}
