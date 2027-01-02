import { captureNow, observeStatus } from "../utils/roomClock";
import { apiFetch, HOST_KEY } from "./http";

export function hostUploadControls(projectPath: string) {
  return {
    async status(signal?: AbortSignal) {
      const sent = captureNow();
      const res = await apiFetch(
        HOST_KEY,
        { host: `/api/record/upload?path=${encodeURIComponent(projectPath)}` },
        // Chromium's HTTP cache sends identical GETs one at a time, so this
        // page's other status reader would wait behind this one.
        { signal, cache: "no-store" },
      );
      const status = await res.json();
      observeStatus(status, sent);
      return status;
    },
    async exclude(request: object, signal?: AbortSignal) {
      const res = await apiFetch(
        HOST_KEY,
        {
          host: `/api/record/upload/exclude?path=${encodeURIComponent(projectPath)}`,
        },
        {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify(request),
          signal,
        },
      );
      return res.json();
    },
    async revokeRoomTone(signal?: AbortSignal) {
      const q = new URLSearchParams({
        path: projectPath,
        kind: "room_tone",
      });
      await apiFetch(
        HOST_KEY,
        { host: `/api/record/upload?${q.toString()}` },
        {
          method: "DELETE",
          signal,
        },
      );
    },
  };
}
