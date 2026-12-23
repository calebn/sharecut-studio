import { useState } from "react";
import {
  type BucketInput,
  checkStorageBucket,
  removeStorageBucket,
  saveStorageBucket,
  setProjectStorageMode,
  startStorageCopy,
  startStorageFetch,
} from "../api";
import { useViewportClass } from "../hooks/useViewportClass";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import {
  type StorageSection,
  StorageSheet,
  type StorageSheetError,
  type StorageSheetProps,
} from "./StorageSheet";
import { holdingEpisodes, storageErrorCopy } from "./storageCopy";
import {
  followStorageRun,
  type StorageJobKind,
  stopStorageRun,
} from "./storageRuns";
import { useStoragePanel } from "./useStoragePanel";

type Scoped = {
  path: string;
  busy: string | null;
  error: StorageSheetError | null;
  checked: StorageSheetProps["checked"];
  note: string | null;
};

const idle = (path: string): Scoped => ({
  path,
  busy: null,
  error: null,
  checked: null,
  note: null,
});

function Storage({ projectPath }: { projectPath: string }) {
  const open = useDaw((s) => s.chrome.storageSheetOpen);
  const phone = useViewportClass() === "phone";
  const { panel, failed, run, outcome, reload } = useStoragePanel(
    open,
    projectPath,
  );
  const [scoped, setScoped] = useState(() => idle(projectPath));
  const [wasOpen, setWasOpen] = useState(open);
  if (scoped.path !== projectPath || (wasOpen && !open)) {
    setScoped(idle(projectPath));
  }
  if (wasOpen !== open) setWasOpen(open);
  const patch = (change: Partial<Scoped>) =>
    setScoped((current) =>
      current.path === projectPath ? { ...current, ...change } : current,
    );

  /** One request at a time: its error lands in the section that asked. */
  const act = async (
    busy: string,
    section: StorageSection,
    work: () => Promise<Partial<Scoped> | undefined>,
    bucket = panel?.status.byo_profile,
  ) => {
    patch({ busy, error: null, checked: null, note: null });
    try {
      patch({ ...(await work()), busy: null });
    } catch (error) {
      const episodes = holdingEpisodes(error);
      patch({
        busy: null,
        error: {
          section,
          text: storageErrorCopy(error, { bucket }),
          ...(episodes.length ? { episodes } : {}),
        },
      });
    }
    await reload();
  };

  const follow = (jobId: string, kind: StorageJobKind) =>
    followStorageRun(projectPath, jobId, kind, panel?.status.byo_profile ?? "");

  const save = async (input: BucketInput, use: boolean) => {
    try {
      await saveStorageBucket(input);
    } catch (error) {
      return storageErrorCopy(error, {
        bucket: input.replace ? input.name : input.bucket,
      });
    }
    if (use) {
      await act("mode", "where", async () => {
        await setProjectStorageMode(projectPath, "hybrid", input.name);
        return undefined;
      });
    } else {
      await reload();
    }
    return null;
  };

  return (
    <StorageSheet
      open={open}
      onClose={() => useDawStore.getState().setStorageSheetOpen(false)}
      phone={phone}
      panel={panel}
      failed={failed}
      onRetry={() => void reload()}
      run={run}
      outcome={outcome}
      busy={scoped.busy}
      error={scoped.error}
      checked={scoped.checked}
      note={scoped.note}
      onMode={(mode, bucket) =>
        void act(
          "mode",
          "where",
          async () => {
            const from = panel?.status.byo_profile;
            await setProjectStorageMode(projectPath, mode, bucket);
            return mode === "local" && from
              ? { note: `Copies already in ${from} stay there.` }
              : undefined;
          },
          bucket,
        )
      }
      onCopy={(verifyOnly) =>
        void act("copy", "copies", async () => {
          const { job_id } = await startStorageCopy(projectPath, verifyOnly);
          follow(job_id, "storage_sync");
          return undefined;
        })
      }
      onFetch={() =>
        void act("fetch", "space", async () => {
          const { job_id } = await startStorageFetch(projectPath);
          follow(job_id, "storage_restore");
          return undefined;
        })
      }
      onStop={() => {
        if (run) void stopStorageRun(run.jobId);
      }}
      onSave={save}
      onRemove={(name) =>
        void act(
          `remove:${name}`,
          "buckets",
          async () => {
            await removeStorageBucket(name);
            return undefined;
          },
          name,
        )
      }
      onCheck={(name) =>
        void act(
          `check:${name}`,
          "buckets",
          async () => {
            const { reachable } = await checkStorageBucket(name);
            return { checked: { name, reachable } };
          },
          name,
        )
      }
    />
  );
}

/**
 * The Storage sheet for the open episode. Guests, record links and Home render
 * nothing here, so they send no storage request.
 */
export function StorageHost() {
  const guest = useDaw((s) => s.guestMode !== null);
  const hasProject = useDaw((s) => s.project !== null);
  const projectPath = useDaw((s) => s.projectPath);
  if (guest || !hasProject || projectPath === "") return null;
  return <Storage projectPath={projectPath} />;
}
