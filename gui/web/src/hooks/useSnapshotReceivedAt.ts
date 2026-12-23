import { useEffect, useState } from "react";

export function useSnapshotReceivedAt<T extends object>(snapshot: T | null) {
  const [received, setReceived] = useState<{
    snapshot: T;
    atMs: number;
  } | null>(null);
  useEffect(() => {
    if (snapshot) {
      setReceived({ snapshot, atMs: performance.now() });
    }
  }, [snapshot]);
  return {
    latestAtMs: received?.atMs ?? null,
    ownAtMs: received && received.snapshot === snapshot ? received.atMs : null,
  };
}
