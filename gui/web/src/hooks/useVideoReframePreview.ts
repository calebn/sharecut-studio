import { useEffect, useRef, useState } from "react";
import { fetchVideoManifest, type VideoManifestResponse } from "../api";

export type UseVideoReframePreviewOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly quickFp: string | null;
};

type ManifestPreviewSnapshot = {
  readonly scopeKey: string;
  readonly manifest: VideoManifestResponse | null;
};

/**
 * Loads the host-only frame-source manifest for `VideoReframePanel` preview.
 * Fires zero requests when disabled, guest/record-scoped, or missing `quickFp`,
 * aborts in-flight calls on camera/project switch, and fails closed silently.
 */
export function useVideoReframePreview({
  enabled,
  projectPath,
  quickFp,
}: UseVideoReframePreviewOptions): VideoManifestResponse | null {
  const cleanPath = projectPath.trim();
  const cleanFp = typeof quickFp === "string" ? quickFp.trim() : "";
  const active =
    enabled &&
    cleanPath !== "" &&
    !cleanPath.startsWith("share:") &&
    !cleanPath.startsWith("record:") &&
    cleanFp !== "";
  const scopeKey = active ? `${cleanPath}::${cleanFp}` : null;

  const [snapshot, setSnapshot] = useState<ManifestPreviewSnapshot | null>(
    null,
  );
  const mountedRef = useRef(true);
  const requestIdRef = useRef(0);
  const controllerRef = useRef<AbortController | null>(null);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      requestIdRef.current += 1;
      controllerRef.current?.abort();
      controllerRef.current = null;
    };
  }, []);

  useEffect(() => {
    if (scopeKey === null) {
      requestIdRef.current += 1;
      controllerRef.current?.abort();
      controllerRef.current = null;
      return;
    }

    controllerRef.current?.abort();
    const controller = new AbortController();
    controllerRef.current = controller;
    requestIdRef.current += 1;
    const requestId = requestIdRef.current;

    const isCurrent = () =>
      mountedRef.current &&
      requestIdRef.current === requestId &&
      !controller.signal.aborted;

    Promise.resolve(fetchVideoManifest(cleanPath, cleanFp, controller.signal))
      .then(
        (manifest) => {
          if (!isCurrent()) return;
          setSnapshot({ scopeKey, manifest: manifest ?? null });
        },
        () => {
          if (!isCurrent()) return;
          setSnapshot({ scopeKey, manifest: null });
        },
      )
      .finally(() => {
        if (controllerRef.current === controller) {
          controllerRef.current = null;
        }
      });

    return () => {
      requestIdRef.current += 1;
      controller.abort();
      if (controllerRef.current === controller) {
        controllerRef.current = null;
      }
    };
  }, [cleanFp, cleanPath, scopeKey]);

  return scopeKey !== null && snapshot?.scopeKey === scopeKey
    ? snapshot.manifest
    : null;
}
