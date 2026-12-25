import { useEffect, useState } from "react";
import { fetchProjectStorage, type StoragePanelResponse } from "../../api";
import { copiesToBucket } from "../../projectStorage/storageModel";
import { type RecordSnapshot, StorageHeadroomWarning } from "../../record";
import { useRoomLiveVideoCapable } from "../../record/useRoomLiveVideoCapable";
import { useDaw } from "../../state/useDaw";

function RecordStorageLine({
  projectPath,
  snapshot,
}: {
  projectPath: string;
  snapshot: RecordSnapshot | null;
}) {
  const takesVideo = useRoomLiveVideoCapable({ snapshot });
  const sheetOpen = useDaw((s) => s.chrome.storageSheetOpen);
  const [read, setRead] = useState<{
    projectPath: string;
    panel: StoragePanelResponse;
  } | null>(null);
  useEffect(() => {
    if (sheetOpen) return;
    const controller = new AbortController();
    fetchProjectStorage(projectPath, controller.signal)
      .then((panel) => {
        if (!controller.signal.aborted) setRead({ projectPath, panel });
      })
      .catch(() => {
        if (!controller.signal.aborted) setRead(null);
      });
    return () => controller.abort();
  }, [projectPath, sheetOpen]);

  if (read?.projectPath !== projectPath) return null;
  return (
    <p className="stage-host-note">
      {!takesVideo && copiesToBucket(read.panel)
        ? "Saved here first, then copied to your bucket."
        : "Recordings are saved on this computer."}
    </p>
  );
}

/** The host's storage notes: low space on this computer, and where recordings go. */
export function RecordStorageNotes({
  projectPath,
  betweenTakes,
  stopped,
  snapshot,
}: {
  projectPath: string;
  snapshot: RecordSnapshot | null;
  betweenTakes: boolean;
  stopped: boolean;
}) {
  return (
    <>
      <StorageHeadroomWarning visible={betweenTakes} recheck={stopped} />
      {betweenTakes ? (
        <RecordStorageLine projectPath={projectPath} snapshot={snapshot} />
      ) : null}
    </>
  );
}
