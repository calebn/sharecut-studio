import { useState } from "react";
import {
  type BucketInput,
  checkStorageBucket,
  removeStorageBucket,
  saveStorageBucket,
  setProjectStorageMode,
  startStorageCopy,
  startStorageFetch,
  startStorageFree,
} from "../api";
import { useViewportClass } from "../hooks/useViewportClass";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import { ApiError } from "../utils/apiError";
import {
  type StorageSection,
  StorageSheet,
  type StorageSheetError,
  type StorageSheetProps,
} from "./StorageSheet";
import {
  type ErrorContext,
  holdingEpisodes,
  storageErrorCopy,
} from "./storageCopy";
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
  const { panel, failed, run, outcome, spaceOutcome, reload } = useStoragePanel(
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
    context: ErrorContext = { bucket: panel?.status.byo_profile },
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
          text: storageErrorCopy(error, {
            ...context,
            episode: episodes[0],
          }),
          // The line for a running copy already names its episode.
          ...(episodes.length &&
          !(
            error instanceof ApiError && error.code === "storage_copy_elsewhere"
          )
            ? { episodes }
            : {}),
        },
      });
    }
    await reload();
  };

  const follow = (jobId: string, kind: StorageJobKind, verifyOnly = false) =>
    followStorageRun(
      projectPath,
      jobId,
      kind,
      panel?.status.byo_profile ?? "",
      verifyOnly,
    );

  const save = async (
    input: BucketInput,
    use: boolean,
    switching: () => void,
  ) => {
    try {
      await saveStorageBucket(input);
    } catch (error) {
      const named =
        input.replace ||
        (error instanceof ApiError && error.code === "storage_profile_exists");
      return storageErrorCopy(error, {
        bucket: named ? input.name : input.bucket,
      });
    }
    if (use) {
      switching();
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
      spaceOutcome={spaceOutcome}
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
          { bucket: panel?.status.byo_profile, switching: true },
        )
      }
      onCopy={(verifyOnly) =>
        void act("copy", "copies", async () => {
          const { job_id } = await startStorageCopy(projectPath, verifyOnly);
          follow(job_id, "storage_sync", verifyOnly);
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
      onFree={() =>
        void act("free", "space", async () => {
          const { job_id } = await startStorageFree(projectPath);
          follow(job_id, "storage_release");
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
            await removeStorageBucket(name, projectPath);
            return undefined;
          },
          { bucket: name },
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
          { bucket: name },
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
