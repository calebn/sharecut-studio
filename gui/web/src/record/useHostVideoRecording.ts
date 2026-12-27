import { useEffect, useState } from "react";
import type { HostVideoStatusResponse } from "../types/api.generated";
import { useRecordHostStore } from "./hostStore";
import { hostVideoHttp } from "./hostVideoHttp";
import { createHostVideoWriter, type HostVideoWriter } from "./hostVideoWriter";
import { liveTakeOpen } from "./liveCommentQueue";
import type { RecordSnapshot } from "./types";
import {
  defaultBrowserVideoAdapter,
  type VideoPreflightBrowserAdapter,
} from "./videoPreflight";

const STATUS_MS = 5000;

/**
 * Where the host's camera is recorded to: the project on this computer (#6042).
 * For one session of one project; the caller mounts it anew for another.
 */
export function useHostVideoRecording(
  projectPath: string,
  snapshot: RecordSnapshot,
): {
  readonly writer: HostVideoWriter;
  readonly adapter: VideoPreflightBrowserAdapter;
  readonly status: HostVideoStatusResponse | null;
} {
  const [{ http, writer, adapter }] = useState(() => {
    const http = hostVideoHttp(projectPath, snapshot.session_id);
    return {
      http,
      writer: createHostVideoWriter(http),
      adapter: {
        ...defaultBrowserVideoAdapter(),
        // The app's web view records like a browser: its own recorder isn't built.
        isNativeApp: () => false,
        // Nothing is stored in the browser, so only the project's disk counts.
        probeOpfsWritable: async () => true,
        persistStorage: undefined,
        estimateStorage: () =>
          http.status().then(
            ({ free_bytes }) => ({ quota: free_bytes, usage: 0 }),
            () => null,
          ),
      },
    };
  });
  const [status, setStatus] = useState<HostVideoStatusResponse | null>(null);
  const saving = useRecordHostStore((s) => s.hostVideo.saving);
  const takeOpen = liveTakeOpen(snapshot.state);

  useEffect(
    () =>
      writer.subscribe((hostVideo) =>
        useRecordHostStore.setState({ hostVideo }),
      ),
    [writer],
  );

  // A pause or the end of the take lets the next stretch ask for the disk again.
  const recording = snapshot.state === "recording";
  useEffect(() => {
    if (!recording) writer.allow();
  }, [recording, writer]);

  // Nothing goes on the timeline while a take runs.
  useEffect(() => {
    if (takeOpen || saving) return;
    let over = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const read = async () => {
      const next = await http.status().catch(() => null);
      if (over) return;
      if (next) setStatus(next);
      if (next?.waiting !== 0) timer = setTimeout(() => void read(), STATUS_MS);
    };
    void read();
    return () => {
      over = true;
      clearTimeout(timer);
    };
  }, [http, takeOpen, saving]);

  return { writer, adapter, status };
}
