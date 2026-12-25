import { useState } from "react";
import { fetchOverlayCopy } from "../api";
import { usePollWhileVisible } from "../hooks/usePollWhileVisible";
import { formatBytes } from "../models";
import { StatusRow } from "../system/StatusRow";
import type { OverlayCopyResponse } from "../types/api.generated";

const LOOK_MS = 1000;

/** How far the file of an overlay is on its way into the project, with Cancel copy. */
export function OverlayFileCopyRow({
  copyId,
  onCancel,
}: {
  readonly copyId: string;
  readonly onCancel: () => void;
}) {
  const [copy, setCopy] = useState<OverlayCopyResponse | null>(null);
  usePollWhileVisible({
    enabled: true,
    intervalMs: LOOK_MS,
    fetcher: (signal) => fetchOverlayCopy(copyId, signal),
    onResult: (answer) => {
      setCopy(answer);
      return "continue";
    },
    // The host names the copy only once it has the file, and forgets it at the end.
    onError: () => "continue",
  });
  const known = copy !== null && copy.total_bytes > 0;
  return (
    <StatusRow
      state="running"
      title="Copying the file"
      detail={
        known
          ? `${formatBytes(copy.read_bytes)} of ${formatBytes(copy.total_bytes)}`
          : undefined
      }
      progress={known ? copy.read_bytes / copy.total_bytes : undefined}
      action={{ label: "Cancel copy", onAction: onCancel }}
      density="inline"
    />
  );
}
