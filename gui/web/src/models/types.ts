import type {
  BootstrapFailureKind,
  BootstrapHost,
  BootstrapStatus,
  WhisperModelChoice,
} from "../api";

export type ModelFailure = {
  /** Null for untyped plain text (an unexpected error). */
  kind: BootstrapFailureKind | null;
  /** Plain text safe to show: it contains no local path or URL. */
  plain: string;
};

export type ModelFailureKey = `${string}/${string}`;
export type StoredModelFailure = ModelFailure & { jobWide?: true };
export type ModelFailures = Partial<
  Record<ModelFailureKey, StoredModelFailure>
>;

export type ModelState =
  | { kind: "checking" }
  | { kind: "unavailable" }
  | { kind: "installed" }
  | { kind: "missing" }
  | { kind: "update_needed" }
  /** The server's hint explains why a download is unavailable. */
  | { kind: "unsupported"; hint: string }
  | { kind: "queued" }
  | { kind: "downloading"; bytes: number; total: number | null }
  | { kind: "failed"; failure: ModelFailure };

export type ModelObservation = {
  kind: "checking" | "current" | "unavailable";
  generation: number;
};

export type VariantStatus = {
  status: BootstrapStatus | null;
  observation: ModelObservation;
};

export type VariantStatuses = Partial<Record<string, VariantStatus>>;

export type TargetObservation = {
  row: ModelView | null;
  observation: ModelObservation;
};

export type ModelView = {
  id: string;
  label: string;
  purpose: string;
  tier: "required" | "recommended";
  size: string;
  sizeBytes: number | null;
  /** The model variant (a Whisper size, the aligner model); null when the model has one only. */
  variant: string | null;
  state: ModelState;
};

export type DownloadOutcome =
  | { kind: "ok" }
  | { kind: "failed"; failed: string[] }
  | { kind: "busy" }
  | { kind: "cancelled" };

export type RemoveOutcome =
  | { kind: "ok" }
  /** A download or job holds the server now; the model stays. */
  | { kind: "busy" }
  | { kind: "failed"; plain: string };

export type DownloadOptions = { whisperModel?: string };

export type WhisperChoice = {
  /** The engine this host transcribes with; a whisper.cpp host is an iPhone. */
  engine: BootstrapHost["transcription"];
  variant: string;
  variants: WhisperModelChoice[];
  choose: (variant: string) => void;
};
