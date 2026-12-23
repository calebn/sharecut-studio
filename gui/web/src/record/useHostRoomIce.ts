import { useCallback, useEffect, useState } from "react";
import { loadHostIceServers } from "../api";
import type { IceServerRefreshResult } from "./monitor/mesh";

/** How long the host waits before asking again when its room's ICE request failed. */
export const HOST_ICE_RETRY_MS = 5_000;
/** Failed requests the host retries before it keeps the fallback. */
export const HOST_ICE_RETRIES = 12;

type HostIce = {
  key: string;
  iceServers: RTCIceServer[];
  expiresAtMs: number | null;
  liveMedia: "mesh" | "sfu" | null;
};

export type HostRoomIce = {
  iceServers: RTCIceServer[] | undefined;
  expiresAtMs: number | null;
  /** How the room's live media travels; `"mesh"` until the host says otherwise. */
  liveMedia: "mesh" | "sfu";
  /** False while the first answer for this room is outstanding: the monitor waits. */
  ready: boolean;
  refreshIceServers: (() => Promise<IceServerRefreshResult | null>) | undefined;
};

/**
 * The host's ICE servers for its open record room, and how the room's live
 * media travels (#6557). The monitor waits for the first answer so it opens
 * the right transport once; a failed request is retried, and a later answer
 * that names the media server reopens the monitor through it.
 */
export function useHostRoomIce(
  projectPath: string,
  sessionId: string | null,
): HostRoomIce {
  const key = sessionId && projectPath ? `${projectPath}\0${sessionId}` : null;
  const [ice, setIce] = useState<HostIce | null>(null);
  const [failures, setFailures] = useState<{ key: string; n: number } | null>(
    null,
  );
  const failed = failures?.key === key ? failures.n : 0;
  useEffect(() => {
    if (!key || !projectPath) {
      return;
    }
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    void loadHostIceServers(projectPath, controller.signal)
      .then((bundle) => {
        if (controller.signal.aborted) {
          return;
        }
        setIce({
          key,
          iceServers: bundle.iceServers,
          expiresAtMs: bundle.expiresAtMs,
          liveMedia: bundle.liveMedia,
        });
        if (!bundle.ok && failed < HOST_ICE_RETRIES) {
          timer = setTimeout(
            () => setFailures({ key, n: failed + 1 }),
            HOST_ICE_RETRY_MS,
          );
        }
      })
      .catch(() => undefined);
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [key, projectPath, failed]);
  const active = ice?.key === key ? ice : null;
  const refresh = useCallback(async () => {
    const bundle = await loadHostIceServers(projectPath);
    return bundle.ok ? bundle : null;
  }, [projectPath]);
  return {
    iceServers: active?.iceServers,
    expiresAtMs: active?.expiresAtMs ?? null,
    liveMedia: active?.liveMedia ?? "mesh",
    ready: key === null || active !== null,
    refreshIceServers: key ? refresh : undefined,
  };
}
