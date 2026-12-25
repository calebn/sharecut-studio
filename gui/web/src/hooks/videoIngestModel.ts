import type {
  VideoCameraImportResponse,
  VideoCameraPreflightResponse,
  VideoCameraRelinkResponse,
  VideoCameraResponse,
  VideoFolderDiscoveryResponse,
  VideoStorageMode,
} from "../api";

export type DiscoveredCameraCandidate = {
  readonly sourcePaths: readonly string[];
  readonly label: string;
  readonly suggestedTrackId: string | null;
};

/** The camera of one person in a scanned folder. */
export type FolderCamera = {
  readonly sourcePaths: readonly string[];
  readonly label: string;
  readonly followsTrackId: string;
};

export type ImportDraft = {
  readonly sourcePathsText: string;
  /** The camera that gets the files; empty for a new one. */
  readonly cameraId: string;
  readonly followsTrackId: string;
  readonly label: string;
  readonly storageMode: VideoStorageMode;
  readonly manualOffsetText: string;
  readonly lipOffsetText: string;
};

export type UseVideoIngestOptions = {
  readonly enabled: boolean;
  readonly projectPath: string;
  readonly trackIds?: readonly string[];
};

export type VideoIngestModel = {
  readonly visible: boolean;
  readonly loading: boolean;
  readonly busy: boolean;
  readonly error: string | null;
  readonly cameras: readonly VideoCameraResponse[];
  readonly importDraft: ImportDraft;
  readonly searchRootsText: string;
  readonly folderPathText: string;
  readonly folderDiscovery: VideoFolderDiscoveryResponse | null;
  readonly lastImport: VideoCameraImportResponse | null;
  readonly lastRelink: VideoCameraRelinkResponse | null;
  readonly lastSync: string | null;
  readonly setSourcePathsText: (value: string) => void;
  readonly setCameraId: (value: string) => void;
  readonly setFollowsTrackId: (value: string) => void;
  readonly setCameraLabel: (value: string) => void;
  readonly setStorageMode: (mode: VideoStorageMode) => void;
  readonly setManualOffsetText: (value: string) => void;
  readonly setLipOffsetText: (value: string) => void;
  readonly setSearchRootsText: (value: string) => void;
  readonly setFolderPathText: (value: string) => void;
  /** Scans *folder*, or the one that was typed. */
  readonly discoverFolder: (folder?: string) => Promise<void>;
  readonly applyDiscoveredCandidate: (
    candidate: DiscoveredCameraCandidate,
  ) => void;
  /** What the import would do, once checked. */
  readonly importPlan: VideoCameraPreflightResponse | null;
  /** How many cameras the checked files become, one for each person; 0 for the form's one. */
  readonly importPlanPeople: number;
  /** Checks the files in the form, or those of several people of a scanned folder. */
  readonly checkImport: (people?: readonly FolderCamera[]) => Promise<void>;
  readonly dropImportPlan: () => void;
  readonly importCamera: () => Promise<void>;
  /** Finds a moved file, or with *useChanged* takes the one that is in its place now. */
  readonly relinkMedia: (
    cameraId: string,
    mediaId: string,
    useChanged?: boolean,
  ) => Promise<void>;
  /** Takes out one file of a camera, or the camera. Undo has it back. */
  readonly removeCamera: (
    cameraId: string,
    mediaId?: string | null,
  ) => Promise<void>;
  /** Every camera, one of them, or one of its files. */
  readonly syncCameras: (
    cameraId?: string | null,
    mediaId?: string | null,
  ) => Promise<void>;
  /** Reads the cameras again at the host's press, and drops the last error. */
  readonly refresh: () => Promise<void>;
  /** Reads the cameras again by itself; what an action failed with stays. */
  readonly reload: () => Promise<void>;
};

export function defaultImportDraft(defaultTrackId: string): ImportDraft {
  return {
    sourcePathsText: "",
    cameraId: "",
    followsTrackId: defaultTrackId,
    label: "",
    storageMode: "auto",
    manualOffsetText: "",
    lipOffsetText: "0",
  };
}

/** One path a line. A comma can be part of a name. */
export function splitLines(text: string): string[] {
  return text
    .split("\n")
    .map((entry) => entry.trim())
    .filter((entry) => entry.length > 0);
}

export function parseFinite(text: string, label: string): number {
  const num = Number(text);
  if (!Number.isFinite(num)) {
    throw new Error(`${label} must be a finite number.`);
  }
  return num;
}

/** The typed offset, or null when the sound is to tell it. */
export function parseManualOffset(text: string): number | null {
  return text.trim() ? parseFinite(text, "Manual offset") : null;
}

export function parseLipOffset(text: string): number {
  return parseFinite(text, "Lip-sync offset");
}
