export type EventListenerTarget = {
  addEventListener?: (type: string, listener: EventListener) => void;
  removeEventListener?: (type: string, listener: EventListener) => void;
};

export function watchNetworkChange(onChange: () => void): () => void {
  if (typeof window === "undefined") return () => undefined;
  window.addEventListener("online", onChange);
  const conn =
    typeof navigator !== "undefined"
      ? (navigator as { connection?: EventListenerTarget }).connection
      : undefined;
  if (conn?.addEventListener) conn.addEventListener("change", onChange);
  return () => {
    window.removeEventListener("online", onChange);
    if (conn?.addEventListener) {
      conn.removeEventListener?.("change", onChange);
    }
  };
}
