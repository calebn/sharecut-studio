import { useEffect, useState } from "react";
import { loadOtherVersions, type OtherVersion, revealProject } from "../../api";
import { useDawStore } from "../../state/dawStore";
import { useDaw } from "../../state/useDaw";
import { errorMessage } from "../../utils/apiError";
import { relativeTime } from "../../utils/relativeTime";
import { readLocal, writeLocal } from "../../utils/storage";
import { FRAME_ALERT_PRIORITY, useFrameAlert } from "./useFrameAlert";

const seenKey = (path: string) => `sharecut.otherVersions.seen:${path}`;

const mark = ({ name, saved_at }: OtherVersion) =>
  JSON.stringify([name, saved_at]);

function readSeen(path: string): ReadonlySet<string> {
  try {
    const marks: unknown = JSON.parse(readLocal(seenKey(path)) ?? "[]");
    return new Set(Array.isArray(marks) ? marks : []);
  } catch {
    return new Set();
  }
}

/** Tells a host that a second project file is in the folder, which Studio never opens by itself. */
export function OtherVersionNotice({ guestShare }: { guestShare: boolean }) {
  const path = useDaw((s) => s.projectPath);
  const epoch = useDaw((s) => s.projectEpoch);
  const guestMode = useDaw((s) => s.guestMode);
  const enabled = !guestShare && guestMode === null && path !== "";
  const scope = JSON.stringify([path, epoch]);
  const [found, setFound] = useState<{
    scope: string;
    versions: OtherVersion[];
  } | null>(null);
  const [hidden, setHidden] = useState<{
    path: string;
    marks: readonly string[];
  } | null>(null);

  useEffect(() => {
    if (!enabled) return;
    let current: AbortController | null = null;
    const read = async () => {
      current?.abort();
      const { signal } = (current = new AbortController());
      try {
        const versions = await loadOtherVersions(path, signal);
        if (!signal.aborted) setFound({ scope, versions });
      } catch {
        if (!signal.aborted) setFound(null);
      }
    };
    const onFocus = () => void read();
    onFocus();
    window.addEventListener("focus", onFocus);
    return () => {
      current?.abort();
      window.removeEventListener("focus", onFocus);
    };
  }, [enabled, path, scope]);

  const listed = enabled && found?.scope === scope ? found.versions : [];
  const seen = new Set([
    ...readSeen(path),
    ...(hidden?.path === path ? hidden.marks : []),
  ]);
  const versions = listed.filter((version) => !seen.has(mark(version)));
  const newest = versions[0];

  useFrameAlert(
    FRAME_ALERT_PRIORITY.needsYou + 5,
    newest
      ? {
          state: "needs-you",
          title:
            versions.length === 1
              ? "Another saved version is in this episode's folder"
              : `${versions.length} other saved versions are in this episode's folder`,
          detail: `${newest.name}, saved ${relativeTime(newest.saved_at, new Date())}. It may have edits that aren't here.`,
          action: {
            label: "Show in folder",
            onAction: () =>
              void revealProject(path).catch((error: unknown) =>
                useDawStore
                  .getState()
                  .announceStatus(
                    errorMessage(error, "Could not show the folder."),
                    { tone: "error" },
                  ),
              ),
          },
          secondaryAction: {
            label: "Dismiss",
            onAction: () => {
              const marks = listed.map(mark);
              writeLocal(seenKey(path), JSON.stringify(marks));
              setHidden({ path, marks });
            },
          },
        }
      : null,
  );
  return null;
}
