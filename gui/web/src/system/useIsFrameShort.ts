import { useSyncExternalStore } from "react";

const SHORT_FRAME_ATTR = "data-frame-short";

function readShortFrame(): boolean {
  if (typeof document === "undefined") return false;
  return document.documentElement.hasAttribute(SHORT_FRAME_ATTR);
}

function subscribeShortFrame(onChange: () => void): () => void {
  if (
    typeof document === "undefined" ||
    typeof MutationObserver === "undefined"
  ) {
    return () => {};
  }
  const observer = new MutationObserver(onChange);
  observer.observe(document.documentElement, {
    attributes: true,
    attributeFilter: [SHORT_FRAME_ATTR],
  });
  return () => observer.disconnect();
}

export function useIsFrameShort(): boolean {
  return useSyncExternalStore(subscribeShortFrame, readShortFrame, () => false);
}
