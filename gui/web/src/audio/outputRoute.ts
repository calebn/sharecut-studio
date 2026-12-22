import { useSyncExternalStore } from "react";

/**
 * The name of the speakers or headphones this browser plays through, or "" where
 * it does not say: Safari lists no outputs, and names wait for microphone access.
 */
let routeName = "";
const listeners = new Set<() => void>();

const DEFAULT_PREFIX = /^default\s*[-–:]\s*/i;

let asked = 0;

async function readRoute(): Promise<void> {
  asked += 1;
  const turn = asked;
  let name = "";
  try {
    const devices = await navigator.mediaDevices.enumerateDevices();
    const output = devices.find(
      ({ kind, deviceId }) => kind === "audiooutput" && deviceId === "default",
    );
    name = output?.label.replace(DEFAULT_PREFIX, "").trim() ?? "";
  } catch {
    // Without a list the output stays unnamed.
  }
  // A slow answer to an older question must not win.
  if (turn !== asked || name === routeName) return;
  routeName = name;
  for (const listener of [...listeners]) listener();
}

const onDeviceChange = () => void readRoute();

export function outputRouteName(): string {
  return routeName;
}

export function subscribeOutputRoute(listener: () => void): () => void {
  const devices =
    typeof navigator === "undefined" ? undefined : navigator.mediaDevices;
  if (listeners.size === 0 && devices) {
    devices.addEventListener?.("devicechange", onDeviceChange);
    void readRoute();
  }
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
    if (listeners.size === 0) {
      devices?.removeEventListener?.("devicechange", onDeviceChange);
    }
  };
}

export function useOutputRouteName(): string {
  return useSyncExternalStore(
    subscribeOutputRoute,
    outputRouteName,
    outputRouteName,
  );
}
