import { captureNow, observeStatus } from "../record/keeper/receipt";
import {
  copyUploadBody,
  recordUploadSearchParams,
} from "../record/upload/params";
import type { RecordUploadTransport } from "../record/upload/transport";
import { apiFetch, HOST_KEY } from "./http";

export function hostRecordUploadTransport(
  projectPath: string,
): RecordUploadTransport {
  return {
    async status(signal) {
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
    async exclude(request, signal) {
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
    async put(args) {
      const q = recordUploadSearchParams({
        ...args,
        extra: { path: projectPath },
      });
      const res = await apiFetch(
        HOST_KEY,
        { host: `/api/record/upload?${q.toString()}` },
        {
          method: "POST",
          body: copyUploadBody(args.data),
          signal: args.signal,
        },
      );
      return res.json();
    },
    async revokeRoomTone(signal) {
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
