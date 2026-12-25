import { useEffect, useState } from "react";
import { isShotAtPlayhead, showShot } from "../commands/showShot";
import { useDawStore } from "../state/dawStore";
import { readLocal, writeLocal } from "../utils/storage";
import { normalizeFocusId } from "../video/videoReframeMath";

export type VideoWorkspaceTabId =
  | "monitor"
  | "cameras"
  | "program"
  | "reframe"
  | "overlays"
  | "export"
  | "segments"
  | "multipart"
  | "capture";

export type VideoWorkspaceTabSpec = {
  readonly id: VideoWorkspaceTabId;
  readonly label: string;
};

export const VIDEO_WORKSPACE_TABS: readonly VideoWorkspaceTabSpec[] = [
  { id: "monitor", label: "Monitor" },
  { id: "cameras", label: "Cameras" },
  { id: "program", label: "Program" },
  { id: "reframe", label: "Reframe" },
  { id: "overlays", label: "Overlays" },
  { id: "export", label: "Export" },
  { id: "segments", label: "Segments" },
  { id: "multipart", label: "Multipart" },
  { id: "capture", label: "Capture" },
];

const VALID_TABS = new Set<string>(VIDEO_WORKSPACE_TABS.map((t) => t.id));
const STORAGE_KEY_PREFIX = "sharecut:video-workspace-tab:";

export type UseVideoWorkspaceOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly initialTab?: VideoWorkspaceTabId;
};

export type VideoWorkspaceModel = {
  readonly activeTab: VideoWorkspaceTabId;
  readonly tabs: readonly VideoWorkspaceTabSpec[];
  readonly focusedCameraId: string | null;
  /** The Monitor was opened for that one camera, not for the show. */
  readonly monitorsCamera: boolean;
  readonly focusedShotId: string | null;
  readonly selectTab: (tab: VideoWorkspaceTabId) => void;
  readonly selectCamera: (cameraId: string | null) => void;
  readonly selectShot: (shotId: string | null) => void;
  readonly openMonitorForCamera: (cameraId: string) => void;
  readonly openReframeForCamera: (cameraId: string) => void;
  readonly openReframeForShot: (shotId: string, cameraId?: string) => void;
};

function isVideoWorkspaceTabId(value: unknown): value is VideoWorkspaceTabId {
  return typeof value === "string" && VALID_TABS.has(value);
}

function ownGet<V>(record: Readonly<Record<string, V>>, key: string): V | null {
  return Object.hasOwn(record, key) ? (record[key] ?? null) : null;
}

function storageKey(cleanPath: string): string {
  return `${STORAGE_KEY_PREFIX}${encodeURIComponent(cleanPath)}`;
}

function readPersistedTab(cleanPath: string): VideoWorkspaceTabId | null {
  const saved = readLocal(storageKey(cleanPath));
  return isVideoWorkspaceTabId(saved) ? saved : null;
}

/**
 * Per-episode Video Studio workspace tab state (`VID-08` Slice 3):
 * isolates tab selection by `projectPath` via `Object.hasOwn`, persists across
 * reloads strictly via `utils/storage`, avoids sync `setState` in effects, and
 * refuses reads/writes when disabled, blank, or guest-scoped.
 */
export function useVideoWorkspace(
  options: UseVideoWorkspaceOptions,
): VideoWorkspaceModel {
  const { enabled, projectPath, initialTab = "monitor" } = options;
  const cleanPath = projectPath.trim();
  const active =
    enabled &&
    cleanPath !== "" &&
    !cleanPath.startsWith("share:") &&
    !cleanPath.startsWith("record:");

  const fallbackTab: VideoWorkspaceTabId = isVideoWorkspaceTabId(initialTab)
    ? initialTab
    : "monitor";

  const [tabByPath, setTabByPath] = useState<
    Readonly<Record<string, VideoWorkspaceTabId>>
  >({});
  const [focusedCameraByPath, setFocusedCameraByPath] = useState<
    Readonly<Record<string, string | null>>
  >({});
  const [focusedShotByPath, setFocusedShotByPath] = useState<
    Readonly<Record<string, string | null>>
  >({});

  const [monitorsCamera, setMonitorsCamera] = useState(false);

  const activeTab: VideoWorkspaceTabId = active
    ? (ownGet(tabByPath, cleanPath) ??
      readPersistedTab(cleanPath) ??
      fallbackTab)
    : fallbackTab;
  const focusedCameraId: string | null = active
    ? ownGet(focusedCameraByPath, cleanPath)
    : null;
  const focusedShotId: string | null = active
    ? ownGet(focusedShotByPath, cleanPath)
    : null;

  const switchTab = (tab: VideoWorkspaceTabId) => {
    setMonitorsCamera(false);
    setTabByPath((prev) => ({ ...prev, [cleanPath]: tab }));
    writeLocal(storageKey(cleanPath), tab);
  };

  const intent = useDawStore((s) => s.programSession?.studioIntent ?? null);
  useEffect(() => {
    if (!active || !intent) return;
    useDawStore.getState().patchProgramSession({ studioIntent: null });
    if (intent.shotId !== null) {
      setFocusedShotByPath((prev) => ({ ...prev, [cleanPath]: intent.shotId }));
    }
    if (intent.cameraId !== null) {
      const cameraId = intent.cameraId;
      setFocusedCameraByPath((prev) => ({ ...prev, [cleanPath]: cameraId }));
    }
    setTabByPath((prev) => ({ ...prev, [cleanPath]: intent.tab }));
    writeLocal(storageKey(cleanPath), intent.tab);
    if (intent.tab === "reframe" && intent.shotId) showShot(intent.shotId);
  }, [active, cleanPath, intent]);

  const selectTab = (tab: VideoWorkspaceTabId) => {
    if (!active || !isVideoWorkspaceTabId(tab)) return;
    if (tab === "reframe" && tab !== activeTab) dropShotLeftBehind();
    switchTab(tab);
  };

  const selectCamera = (cameraId: string | null) => {
    if (!active) return;
    const nextId = normalizeFocusId(cameraId);
    setFocusedCameraByPath((prev) => ({ ...prev, [cleanPath]: nextId }));
  };

  const selectShot = (shotId: string | null) => {
    if (!active) return;
    const nextId = normalizeFocusId(shotId);
    setFocusedShotByPath((prev) => ({ ...prev, [cleanPath]: nextId }));
  };

  /** Back in Reframe, a shot the playhead has left would be framed by another shot's picture. */
  const dropShotLeftBehind = () => {
    if (focusedShotId !== null && !isShotAtPlayhead(focusedShotId)) {
      selectShot(null);
    }
  };

  const openMonitorForCamera = (cameraId: string) => {
    if (!active) return;
    const nextCamera = normalizeFocusId(cameraId);
    if (nextCamera !== null) {
      setFocusedCameraByPath((prev) => ({
        ...prev,
        [cleanPath]: nextCamera,
      }));
    }
    switchTab("monitor");
    setMonitorsCamera(true);
  };

  const openReframeForCamera = (cameraId: string) => {
    if (!active) return;
    const nextCamera = normalizeFocusId(cameraId);
    if (nextCamera !== null) {
      setFocusedCameraByPath((prev) => ({
        ...prev,
        [cleanPath]: nextCamera,
      }));
    }
    dropShotLeftBehind();
    switchTab("reframe");
  };

  const openReframeForShot = (shotId: string, cameraId?: string) => {
    if (!active) return;
    const nextShot = normalizeFocusId(shotId);
    if (nextShot !== null) {
      setFocusedShotByPath((prev) => ({ ...prev, [cleanPath]: nextShot }));
      showShot(nextShot);
    }
    if (cameraId !== undefined) {
      const nextCamera = normalizeFocusId(cameraId);
      setFocusedCameraByPath((prev) => ({
        ...prev,
        [cleanPath]: nextCamera,
      }));
    }
    switchTab("reframe");
  };

  return {
    activeTab,
    tabs: VIDEO_WORKSPACE_TABS,
    focusedCameraId,
    monitorsCamera,
    focusedShotId,
    selectTab,
    selectCamera,
    selectShot,
    openMonitorForCamera,
    openReframeForCamera,
    openReframeForShot,
  };
}
