export type ExportOutcome =
  | { kind: "shared" }
  | { kind: "downloaded"; filename: string; afterShare: boolean }
  | { kind: "cancelled" };

const DEFAULT_FILE_TYPE = "application/zip";
const REVOKE_AFTER_MS = 60_000;

function touchDevice(): boolean {
  return window.matchMedia?.("(pointer: coarse)").matches === true;
}

function save(blob: Blob, filename: string): void {
  const url = URL.createObjectURL(blob);
  const anchor = document.createElement("a");
  anchor.href = url;
  anchor.download = filename;
  anchor.hidden = true;
  document.body.append(anchor);
  anchor.click();
  anchor.remove();
  window.setTimeout(() => URL.revokeObjectURL(url), REVOKE_AFTER_MS);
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
  },
  signal?: AbortSignal,
): Promise<ExportOutcome> {
  if (signal?.aborted) return { kind: "cancelled" };
  const { blob, filename, type = DEFAULT_FILE_TYPE } = file;
  const shareable = new File([blob], filename, { type });
  let afterShare = false;
  if (touchDevice() && navigator.canShare?.({ files: [shareable] })) {
    try {
      await navigator.share({ files: [shareable] });
      return signal?.aborted ? { kind: "cancelled" } : { kind: "shared" };
    } catch (failure) {
      if (signal?.aborted) return { kind: "cancelled" };
      if (failure instanceof DOMException && failure.name === "AbortError")
        return { kind: "cancelled" };
      afterShare = true;
    }
  }
  if (signal?.aborted) return { kind: "cancelled" };
  save(blob, filename);
  return { kind: "downloaded", filename, afterShare };
}
