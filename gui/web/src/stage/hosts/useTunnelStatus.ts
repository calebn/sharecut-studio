import { useEffect, useState } from "react";
import { loadTunnelStatus } from "../../api/tunnelStatus";
import type { TunnelStatus } from "../../types/tunnel";

export const TUNNEL_STATUS_POLL_MS = 5000;

const FAILED_POLLS_BEFORE_UNREADABLE = 2;

export type TunnelStatusRead = {
  status: TunnelStatus | null;
  unreadable: boolean;
};

type StatusRead = {
  owner: { enabled: boolean };
  status: TunnelStatus | null;
  failures: number;
  answered: boolean;
};

const IDLE: TunnelStatusRead = { status: null, unreadable: false };

/** Poll the tunnel status while `enabled`; status is null until the first answer, and unreadable says a read failed (at once before any answer, after two failed polls in a row once one came). */
export function useTunnelStatus(enabled: boolean): TunnelStatusRead {
  const [read, setRead] = useState<StatusRead>(() => ({
    owner: { enabled },
    status: null,
    failures: 0,
    answered: false,
  }));
  const { owner } = read;
  if (owner.enabled !== enabled) {
    setRead({ owner: { enabled }, status: null, failures: 0, answered: false });
  }

  useEffect(() => {
    if (!owner.enabled) return;
    let cancelled = false;
    const refresh = () => {
      loadTunnelStatus().then(
        (next) => {
          if (!cancelled) {
            setRead((current) =>
              current.owner === owner
                ? { owner, status: next, failures: 0, answered: true }
                : current,
            );
          }
        },
        () => {
          if (!cancelled) {
            setRead((current) =>
              current.owner === owner
                ? { ...current, failures: current.failures + 1 }
                : current,
            );
          }
        },
      );
    };
    refresh();
    const timer = setInterval(refresh, TUNNEL_STATUS_POLL_MS);
    return () => {
      cancelled = true;
      clearInterval(timer);
    };
  }, [owner]);

  if (!enabled) return IDLE;
  const unreadable = read.answered
    ? read.failures >= FAILED_POLLS_BEFORE_UNREADABLE
    : read.failures >= 1;
  return { status: unreadable ? null : read.status, unreadable };
}
