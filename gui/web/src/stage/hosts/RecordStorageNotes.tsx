import { useEffect, useState } from "react";
import { fetchProjectStorage, type StoragePanelResponse } from "../../api";
import { copiesToBucket } from "../../projectStorage/storageModel";
import { StorageHeadroomWarning } from "../../record";
import { useDaw } from "../../state/useDaw";

/**
 * Where the recordings of the open episode go. Read when shown and again when
 * the Storage sheet closes. It says nothing until a read succeeds.
 */
function RecordStorageLine({ projectPath }: { projectPath: string }) {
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
      {copiesToBucket(read.panel)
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
}: {
  projectPath: string;
  betweenTakes: boolean;
  stopped: boolean;
}) {
  return (
    <>
      <StorageHeadroomWarning visible={betweenTakes} recheck={stopped} />
      {betweenTakes ? <RecordStorageLine projectPath={projectPath} /> : null}
    </>
  );
}
