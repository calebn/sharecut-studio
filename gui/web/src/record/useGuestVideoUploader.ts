import {
  useCallback,
  useEffect,
  useInsertionEffect,
  useMemo,
  useRef,
  useState,
} from "react";
import { DirectVideoSender } from "./directVideo/guestSender";
import { directVideoKeys } from "./e2ee/directVideoKeys";
import { watchNetworkChange } from "./monitor/networkChange";
import type { SignalPayload } from "./monitor/signalBus";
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
  hostSince,
  iceServers,
  sendSignal,
  reportLeft,
}: {
  token: string;
  enabled: boolean;
  participantId: string | null;
  lease: string | null;
  connected: boolean;
  accessEnded: boolean;
  /** When the host's page last came into the room: video held while it was away is tried again. */
  hostSince: number | null;
  iceServers: readonly RTCIceServer[] | undefined;
  /** Sends a `Signal` to the room; false when its socket is down. */
  sendSignal: (payload: SignalPayload) => boolean | undefined;
  /** Sends a `VideoReport` to the room. */
  reportLeft: (take: number, leftBytes: number | null) => void;
}): { videoUploader: GuestVideoUploader; resumeVideo: () => void } {
  const auth: VideoAuth | null =
    participantId && lease && !accessEnded ? { participantId, lease } : null;
  const latest = useRef({ auth, iceServers, sendSignal, reportLeft });
  useInsertionEffect(() => {
    latest.current = { auth, iceServers, sendSignal, reportLeft };
  });
  const [direct] = useState(
    () =>
      new DirectVideoSender({
        keys: directVideoKeys,
        localId: () => latest.current.auth?.participantId ?? null,
        iceServers: () => latest.current.iceServers,
        send: (payload) => latest.current.sendSignal(payload),
      }),
  );
  const base = useMemo(() => {
    const transport = guestVideoTransport(
      token,
      () => latest.current.auth,
      direct.sendPart,
    );
    return {
      ...createGuestVideoUploader(transport),
      status: transport.status,
      report: (take: number, leftBytes: number | null) =>
        latest.current.reportLeft(take, leftBytes),
    };
  }, [token, direct]);
  const [nonce, setNonce] = useState(0);
  const resumeVideo = useCallback(() => setNonce((value) => value + 1), []);
  const inRoom = connected && auth !== null;
  useEffect(() => {
    if (!inRoom) return;
    const unwatch = watchNetworkChange(() => {
      if (direct.waitsFor() === "no_direct") resumeVideo();
    });
    // The host's page may take video only from now on, too.
    const stopKeys = directVideoKeys.subscribe(resumeVideo);
    return () => {
      unwatch();
      stopKeys();
      direct.close();
    };
  }, [inRoom, direct, resumeVideo]);
  useEffect(() => {
    if (hostSince !== null) direct.hostIsBack();
  }, [hostSince, direct]);
  const wakeKey =
    connected && auth
      ? [auth.participantId, auth.lease, nonce, hostSince].join(":")
      : null;
  return {
    videoUploader: enabled ? { ...base, wakeKey } : null,
    resumeVideo,
  };
}
