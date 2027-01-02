import {
  KEEPER_JOURNAL_SUFFIX,
  opfsFileHandle,
  splitOpfsPath,
} from "./opfsPath";

// Previous relay pages export *every* numbered WAV, ignoring its sidecar.
// Keep new unconfirmed streams outside that namespace. The logical segment
// and its allocation/eligibility journal keep their original identities.
function alternative(path: string) {
  return path.replace(/(^|\/)\d+\.wav$/, (name) =>
    name.replace(".wav", ".pending"),
  );
}
export function logicalName(name: string) {
  return name.replace(/^(\d+)\.pending$/, "$1.wav");
}
export function provisionalFiles(root: FileSystemDirectoryHandle) {
  const find = async (path: string) => {
    try {
      return await opfsFileHandle(root, path, false);
    } catch (error) {
      if (error instanceof DOMException && error.name === "NotFoundError")
        return null;
      throw error;
    }
  };
  const pathFor = async (path: string, opening = false) => {
    const other = alternative(path);
    if (other === path) return path;
    const held = await find(other);
    if (!held && !opening) return path;
    if ((opening && held) || (await find(path)))
      throw new Error("Two recordings would share a file name.");
    return other;
  };
  // Rename only after the safe bytes and their fingerprint are committed.
  // Move is optional on older browsers. Never copy a whole take or unlink
  // the source as a fallback. Both readers understand the retained name.
  const publish = async (path: string) => {
    const other = alternative(path);
    if (other === path) return;
    const file = (await find(other)) as
      | (FileSystemFileHandle & { move?: (name: string) => Promise<void> })
      | null;
    if (
      !file?.move ||
      (await find(other + KEEPER_JOURNAL_SUFFIX)) ||
      (await find(path))
    )
      return;
    await file.move(splitOpfsPath(path).fileName);
  };
  const hasKeeperJournal = async (path: string) => {
    for (const name of [
      path,
      alternative(path),
      path.replace(/\.wav$/, ".json"),
    ]) {
      if (await find(name + KEEPER_JOURNAL_SUFFIX)) return true;
    }
    return false;
  };
  return { pathFor, publish, hasKeeperJournal };
}
