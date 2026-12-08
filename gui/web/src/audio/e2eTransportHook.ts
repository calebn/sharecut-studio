export const TRANSPORT_E2E_BUILD =
  import.meta.env.MODE === "test" || import.meta.env.VITE_SHARECUT_E2E === "1";

export interface TransportE2eHook {
  setPlaybackRate(rate: number): void;
}

interface RateTarget {
  setPlaybackRate(rate: number): void;
}

export function installTransportE2eHook(
  engine: RateTarget,
  target: Record<string, unknown> = window as unknown as Record<
    string,
    unknown
  >,
): () => void {
  if (!TRANSPORT_E2E_BUILD) return () => undefined;
  const hook: TransportE2eHook = {
    setPlaybackRate: (rate) => engine.setPlaybackRate(rate),
  };
  target.__SHARECUT_E2E_TRANSPORT = hook;
  return () => {
    if (target.__SHARECUT_E2E_TRANSPORT === hook)
      delete target.__SHARECUT_E2E_TRANSPORT;
  };
}
