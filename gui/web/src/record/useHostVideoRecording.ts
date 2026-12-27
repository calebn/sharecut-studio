import { useEffect, useState } from "react";
import type { HostVideoStatusResponse } from "../types/api.generated";
import { useRecordHostStore } from "./hostStore";
import { hostDiskLow } from "./hostVideoCopy";
import { hostVideoHttp } from "./hostVideoHttp";
import {
  createHostVideoWriter,
  type HostVideoWriter,
  NO_HOST_VIDEO,
} from "./hostVideoWriter";
import { liveTakeOpen } from "./liveCommentQueue";
import type { RecordSnapshot } from "./types";
import {
  defaultBrowserVideoAdapter,
  type VideoPreflightBrowserAdapter,
} from "./videoPreflight";

const STATUS_MS = 5000;
/** Between takes nothing changes but the space on the disk. */
const DISK_MS = 30_000;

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
        // Nothing is stored in the browser, and the server alone says when the
        // project's disk is too full.
        probeOpfsWritable: async () => true,
        persistStorage: undefined,
        estimateStorage: undefined,
      },
    };
  });
  const [status, setStatus] = useState<HostVideoStatusResponse | null>(null);
  const { saving, held, stopped } = useRecordHostStore((s) => s.hostVideo);
  const takeOpen = liveTakeOpen(snapshot.state);

  useEffect(() => {
    const { setHostVideoUnsaved } = useRecordHostStore.getState();
    // This one stays: what is in memory when the room ends still goes to the project.
    writer.subscribe((state) => setHostVideoUnsaved(writer, state.saving));
    const leave = writer.subscribe((hostVideo) =>
      useRecordHostStore.setState({ hostVideo }),
    );
    return () => {
      leave();
      useRecordHostStore.setState({ hostVideo: NO_HOST_VIDEO });
    };
  }, [writer]);

  // Only the stretch that it stopped is held. A refusal may also come once that is over.
  const stretchOver =
    snapshot.state !== "recording" ||
    stopped?.takeIndex !== snapshot.take_index;
  useEffect(() => {
    if (held && stretchOver) writer.allow();
  }, [held, stretchOver, writer]);

  // In a take one read tells what it has from before a reload. After it, nothing is
  // on the timeline at once, and space may be freed.
  useEffect(() => {
    if (saving) return;
    let over = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const read = async () => {
      const next = await http.status().catch(() => null);
      if (over) return;
      if (next) setStatus(next);
      if (takeOpen && next) return;
      const settled = next?.waiting === 0 && !hostDiskLow(next);
      timer = setTimeout(() => void read(), settled ? DISK_MS : STATUS_MS);
    };
    void read();
    return () => {
      over = true;
      clearTimeout(timer);
    };
  }, [http, takeOpen, saving]);

  return { writer, adapter, status };
}
