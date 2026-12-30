import type {
  VideoCameraMediaResponse,
  VideoCameraPreflightResponse,
  VideoCameraResponse,
  VideoFolderDiscoveryResponse,
  VideoStorageMode,
} from "../api";
import { plainNumberText } from "../utils/typedNumber";

export type DiscoveredCameraCandidate = {
  readonly sourcePaths: readonly string[];
  readonly label: string;
  readonly suggestedTrackId: string | null;
  /** They have no track to follow, and no audio file that could become one. */
  readonly newPerson?: boolean;
};

/** The camera of one person in a scanned folder. */
export type FolderCamera = {
  readonly sourcePaths: readonly string[];
  readonly label: string;
  /** Null for a new person, who gets a track from the sound of the files. */
  readonly followsTrackId: string | null;
};

export type ImportDraft = {
  readonly sourcePathsText: string;
  /** The camera that gets the files; empty for a new one. */
  readonly cameraId: string;
  readonly followsTrackId: string;
  /** The files are of someone who isn't in the show yet: their sound makes the track. */
  readonly newPerson: boolean;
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
  /** What came of the last action, a line each. Gone as soon as another one starts. */
  readonly result: readonly string[];
  /** Drops what the last action said, or failed with, as another starts. */
  readonly dropResult: () => void;
  readonly setSourcePathsText: (value: string) => void;
  readonly setCameraId: (value: string) => void;
  readonly setFollowsTrackId: (value: string) => void;
  readonly setNewPerson: () => void;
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
  /** Whose cameras the checked files become, one for each person; empty for the form's one. */
  readonly importPlanPeople: readonly FolderCamera[];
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
  /** Finds every file that is missing, in the folders that were typed or chosen. */
  readonly findMissing: () => Promise<void>;
  /** Takes out one file of a camera, or the camera. Undo has it back. */
  readonly removeCamera: (
    cameraId: string,
    mediaId?: string | null,
  ) => Promise<void>;
  /**
   * Every camera by its sound, or one of them, or of its files: that one goes to the offset
   * that was typed, if one was.
   */
  readonly syncCameras: (
    cameraId?: string | null,
    mediaId?: string | null,
  ) => Promise<void>;
  /** Takes the place that its timecode suggests for a file. */
  readonly acceptPlace: (
    cameraId: string,
    media: VideoCameraMediaResponse,
  ) => Promise<void>;
  /** Reads the cameras again at the host's press, and drops the last error. */
  readonly refresh: () => Promise<void>;
  /** Reads the cameras again by itself; what an action failed with stays. */
  readonly reload: () => Promise<void>;
};

export function defaultImportDraft(
  defaultTrackId: string,
): Omit<ImportDraft, "newPerson"> {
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

function parseFinite(text: string, unit: string, ask: string): number {
  const num = Number(plainNumberText(text, unit));
  if (!Number.isFinite(num)) throw new Error(ask);
  return num;
}

export function parseManualOffset(text: string): number {
  return parseFinite(
    text,
    "s",
    "Type the manual offset as a number of seconds, like 1.5.",
  );
}

export function parseLipOffset(text: string): number {
  return parseFinite(
    text,
    "ms",
    "Type the lip-sync offset as a number of milliseconds, like 40.",
  );
}

/**
 * Whose cameras an import makes, once *asked* was checked: those of a scanned folder, or the
 * new people of the form's files. A new person needs every file to be good.
 */
export function peopleToImport(
  { people: found = [] }: VideoCameraPreflightResponse,
  asked: readonly string[],
  scanned?: readonly FolderCamera[],
): readonly FolderCamera[] {
  const people = found.map(({ label, files }) => ({
    label,
    sourcePaths: files.flatMap((at) => asked[at] ?? []),
    followsTrackId: null,
  }));
  const good = new Set(people.flatMap((person) => person.sourcePaths));
  return (
    scanned?.filter(
      ({ followsTrackId, sourcePaths }) =>
        followsTrackId !== null || sourcePaths.every((path) => good.has(path)),
    ) ?? people
  );
}
