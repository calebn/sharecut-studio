export type ExportOutcome =
  | { kind: "shared" }
  | { kind: "downloaded"; filename: string; afterShare: boolean }
  | { kind: "cancelled" };

export const PRIMARY_COARSE_QUERY = "(pointer: coarse)";

const DEFAULT_FILE_TYPE = "application/zip";
const REVOKE_AFTER_MS = 60_000;

export function hasCoarsePrimaryPointer(): boolean {
  return (
    typeof window !== "undefined" &&
    window.matchMedia?.(PRIMARY_COARSE_QUERY).matches === true
  );
}

export function isAbortError(error: unknown): boolean {
  return (
    (error instanceof DOMException || error instanceof Error) &&
    error.name === "AbortError"
  );
}

function save(blob: Blob, filename: string, revokeAfterMs: number): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.hidden = true;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), revokeAfterMs);
}

/**
 * Hands a fetched file to the person: the share sheet where the browser can share a
 * file (a phone or tablet), else a normal download. The caller fetches the file first,
 * because a share needs a recent tap. A share the browser refuses or cannot take falls
 * back to the download, and says so; closing the share sheet is a cancel.
 */
export async function shareOrSave(
  file: {
    blob: Blob;
    filename: string;
    type?: string;
    revokeAfterMs?: number;
  },
  signal?: AbortSignal,
): Promise<ExportOutcome> {
  if (signal?.aborted) return { kind: "cancelled" };
  const { blob, filename } = file;
  // The server's Content-Type names the file's kind (a segment or kit type), which the
  // share sheet uses to offer the right app.
  const type = file.type ?? (blob.type || DEFAULT_FILE_TYPE);
  const shareable = new File([blob], filename, { type });
  let afterShare = false;
  if (
    hasCoarsePrimaryPointer() &&
    navigator.canShare?.({ files: [shareable] })
  ) {
    try {
      await navigator.share({ files: [shareable] });
      return signal?.aborted ? { kind: "cancelled" } : { kind: "shared" };
    } catch (failure) {
      if (signal?.aborted) return { kind: "cancelled" };
      if (isAbortError(failure)) return { kind: "cancelled" };
      afterShare = true;
    }
  }
  if (signal?.aborted) return { kind: "cancelled" };
  save(blob, filename, file.revokeAfterMs ?? REVOKE_AFTER_MS);
  return { kind: "downloaded", filename, afterShare };
}
