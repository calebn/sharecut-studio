import { useState } from "react";
import { readLocal, writeLocal } from "../utils/storage";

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
  readonly selectTab: (tab: VideoWorkspaceTabId) => void;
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

  const activeTab: VideoWorkspaceTabId = active
    ? (ownGet(tabByPath, cleanPath) ??
      readPersistedTab(cleanPath) ??
      fallbackTab)
    : fallbackTab;

  const selectTab = (tab: VideoWorkspaceTabId) => {
    if (!active || !isVideoWorkspaceTabId(tab)) return;
    setTabByPath((prev) => ({ ...prev, [cleanPath]: tab }));
    writeLocal(storageKey(cleanPath), tab);
  };

  return {
    activeTab,
    tabs: VIDEO_WORKSPACE_TABS,
    selectTab,
  };
}
