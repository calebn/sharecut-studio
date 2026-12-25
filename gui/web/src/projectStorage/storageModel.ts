/** What the Storage sheet's sections say, from one read of the project. */
import type { StoragePanelResponse } from "../api";
import { plural } from "../utils/format";
import { formatStorageBytes } from "../video/videoStorageModel";
import { UNSUPPORTED_STORAGE } from "./storageCopy";

export type { BucketInput, StorageBucketResponse } from "../api";

type Files = StoragePanelResponse["status"]["files"];

export function usesBucket(panel: StoragePanelResponse): boolean {
  const { stored_mode, target } = panel.status;
  return stored_mode === "hybrid" && target === "byo";
}

/** New originals go to the bucket too: one is chosen and usable on this computer. */
export function copiesToBucket(panel: StoragePanelResponse): boolean {
  const { effective_mode, target } = panel.status;
  return effective_mode !== "local" && target === "byo";
}

/** Stored as something this version cannot do (Vault, hosted storage). */
export function unsupportedStorage(panel: StoragePanelResponse): string | null {
  const { stored_mode, target } = panel.status;
  return stored_mode === "vault" ||
    (stored_mode !== "local" && target === "hosted")
    ? UNSUPPORTED_STORAGE
    : null;
}

export function copyCounts(files: Files) {
  const done = files.copied.count + files.cloud_only.count;
  const waiting = [files.here, files.changed, files.failed];
  return {
    total: done + waiting.reduce((sum, t) => sum + t.count, 0),
    done,
    waitingBytes: waiting.reduce((sum, t) => sum + t.bytes, 0),
  };
}

/** "2:02 PM" today, "Dec 3, 2:02 PM" before today. */
export function checkedAt(iso: string | null, now = new Date()): string | null {
  const at = iso ? new Date(iso) : null;
  if (!at || Number.isNaN(at.getTime())) return null;
  const today = at.toDateString() === now.toDateString();
  return at.toLocaleString(
    undefined,
    today
      ? { hour: "numeric", minute: "2-digit" }
      : { month: "short", day: "numeric", hour: "numeric", minute: "2-digit" },
  );
}

export type CopiesView = {
  line: string;
  action: { label: string; verifyOnly: boolean } | null;
};

export function copiesView(files: Files): CopiesView {
  const { total, done, waitingBytes } = copyCounts(files);
  const originals = plural(total, "original");
  if (total === 0) {
    const none = [files.missing, files.outside].every((t) => t.count === 0);
    return {
      line: none ? "No recordings yet." : "Nothing to copy yet.",
      action: null,
    };
  }
  if (files.failed.count > 0) {
    return {
      line: `${files.failed.count} ${plural(files.failed.count, "original")} couldn't be copied.`,
      action: { label: "Try again", verifyOnly: false },
    };
  }
  const copy = { label: "Copy now", verifyOnly: false };
  if (files.changed.count > 0 && files.here.count === 0) {
    return {
      line: `${files.changed.count} ${plural(files.changed.count, "original")} changed since ${files.changed.count === 1 ? "it was" : "they were"} copied.`,
      action: copy,
    };
  }
  if (done < total) {
    return {
      line: `${done} of ${total} ${originals} copied · ${formatStorageBytes(waitingBytes)} to copy`,
      action: copy,
    };
  }
  const when = checkedAt(files.last_checked_at);
  const only =
    total === 1 ? "The original is copied" : `All ${total} originals copied`;
  return {
    line: when ? `${only} · last checked ${when}` : only,
    action: { label: "Check copies", verifyOnly: true },
  };
}

/** The help lines under Copies, only the true ones. */
export function copyNotes(files: Files, bucket: string): string[] {
  const notes: string[] = [];
  const { outside, missing } = files;
  if (outside.count > 0) {
    notes.push(
      `${outside.count} ${plural(outside.count, "file")} ${outside.count === 1 ? "is" : "are"} kept outside the episode folder and ${outside.count === 1 ? "isn't" : "aren't"} copied.`,
    );
  }
  if (missing.count > 0) {
    notes.push(
      `${missing.count} ${plural(missing.count, "original")} can't be found here or in ${bucket}.`,
    );
  }
  return notes;
}

const onDisk = (files: Files) =>
  [files.here, files.copied, files.changed, files.failed].reduce(
    (sum, t) => sum + t.bytes,
    0,
  );

export function freeView(panel: StoragePanelResponse) {
  const { effective_mode, byo_profile, files } = panel.status;
  const used = onDisk(files);
  if (effective_mode !== "hybrid" || used === 0) return null;
  const count = panel.freeable_count;
  const uses = `Originals use ${formatStorageBytes(used)} here.`;
  const { count: kept } = files.kept_for_picture;
  const stay =
    kept > 0
      ? ` ${kept} video or picture ${plural(kept, "file")} ${kept === 1 ? "stays" : "stay"}: overlays always do, cameras until their video is prepared.`
      : "";
  if (count === 0) {
    return {
      line: `${uses}${stay || " Only originals copied to your bucket can be freed."}`,
      confirm: null,
    };
  }
  const size = formatStorageBytes(files.freeable_bytes);
  const one = count === 1;
  return {
    line: `${uses} Up to ${size} can be freed.${stay}`,
    confirm: {
      prompt: `Delete ${count} ${plural(count, "original")} from this computer? ${one ? "Its copy" : "Each copy"} in ${byo_profile} is checked first. Playing, exporting and processing fetch ${one ? "it" : "them"} back, so you'll need a connection. Some edit checks wait until you get ${one ? "it" : "them"} back.`,
      action: `Free up ${size}`,
    },
  };
}

export function getBackView(panel: StoragePanelResponse) {
  const { count, bytes } = panel.status.files.cloud_only;
  if (count === 0) return null;
  const free = panel.free_bytes;
  return {
    line: `${count} ${plural(count, "original")} ${count === 1 ? "is" : "are"} only in ${panel.status.byo_profile} · ${formatStorageBytes(bytes)}.`,
    disabledReason:
      free !== null && free < bytes
        ? `Needs ${formatStorageBytes(bytes)}. ${formatStorageBytes(free)} free.`
        : undefined,
  };
}

export function endpointHost(url: string): string {
  try {
    return new URL(url).host || url;
  } catch {
    return url;
  }
}

/**
 * The region an endpoint names, as AWS S3 and Backblaze B2 do. Else "auto",
 * which Cloudflare R2 takes.
 */
export function regionFor(endpoint: string): string {
  const host = endpointHost(endpoint.trim()).toLowerCase();
  const named =
    /(?:^|\.)s3[.-](?:dualstack\.)?([a-z]{2}(?:-[a-z]+)+-\d+)\.(?:amazonaws|backblazeb2)\.com$/.exec(
      host,
    );
  if (named) return named[1]!;
  return /(?:^|\.)s3\.amazonaws\.com$/.test(host) ? "us-east-1" : "auto";
}

/** A job the person has to wait for or stop. Studio's own copy is not one. */
export function holdsBack(run: { automatic?: boolean } | null): boolean {
  return run !== null && !run.automatic;
}
