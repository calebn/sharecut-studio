// OPFS path helpers shared by the keeper store and the sync-access writer worker.

/** OPFS directory that holds every keeper, room-tone bed and storage probe. */
export const KEEPER_OPFS_ROOT = "Sharecut Recordings";

export const KEEPER_JOURNAL_SUFFIX = ".sharecut-next";

export function isKeeperJournalName(name: string): boolean {
  return name.endsWith(KEEPER_JOURNAL_SUFFIX);
}

export function assertSafePart(part: string): string {
  if (
    !part ||
    part.includes("/") ||
    part.includes("\\") ||
    part === ".." ||
    part === "."
  ) {
    throw new Error("invalid keeper path part");
  }
  return part;
}

/** Walk (optionally creating) validated directory parts under `root`. */
export async function opfsDirHandle(
  root: FileSystemDirectoryHandle,
  parts: readonly string[],
  create: boolean,
): Promise<FileSystemDirectoryHandle> {
  let dir = root;
  for (const part of parts) {
    dir = await dir.getDirectoryHandle(assertSafePart(part), { create });
  }
  return dir;
}

/** Split a keeper path into validated directory parts and a validated file name. */
export function splitOpfsPath(path: string): {
  dirParts: string[];
  fileName: string;
} {
  const dirParts = path.split("/").filter(Boolean);
  const fileName = dirParts.pop();
  if (!fileName) {
    throw new Error("invalid keeper path");
  }
  return { dirParts, fileName: assertSafePart(fileName) };
}

export async function opfsFileHandle(
  root: FileSystemDirectoryHandle,
  path: string,
  create: boolean,
): Promise<FileSystemFileHandle> {
  const { dirParts, fileName } = splitOpfsPath(path);
  const dir = await opfsDirHandle(root, dirParts, create);
  return dir.getFileHandle(fileName, { create });
}

/**
 * Whether something else has the file open: Safari says InvalidStateError. Goes
 * by name, since a worker's answer is not a DOMException on the page.
 */
export function isFileLocked(error: unknown): boolean {
  const name = (error as { name?: unknown } | null | undefined)?.name;
  return name === "NoModificationAllowedError" || name === "InvalidStateError";
}

/**
 * Segment index a keeper directory entry names (`<n>.wav` or its `<n>.json`
 * metadata, case-insensitive); null for any other name.
 */
export function keeperSegmentIndex(name: string): number | null {
  const match = /^(\d+)\.(?:wav|json)$/i.exec(name);
  return match ? Number(match[1]) : null;
}
