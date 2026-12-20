import { useModels } from "../models";
import { useDaw } from "../state/useDaw";

/**
 * Returns the trimmed host episode path when `PODCAST_VIDEO` is enabled,
 * no guest share or recording link is active, and a host project is open;
 * returns `null` otherwise so gated video hosts render nothing with zero I/O.
 */
export function useHostVideoProjectPath(): string | null {
  const video = useModels().video;
  const guestMode = useDaw((s) => s.guestMode);
  const hasProject = useDaw((s) => s.project !== null);
  const projectPath = useDaw((s) => s.projectPath);
  if (!video || guestMode !== null || !hasProject) {
    return null;
  }
  const cleanPath = projectPath.trim();
  if (
    cleanPath === "" ||
    cleanPath.startsWith("share:") ||
    cleanPath.startsWith("record:")
  ) {
    return null;
  }
  return cleanPath;
}
