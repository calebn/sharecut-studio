import type { ReactNode } from "react";
import type { StageId } from "../../types/stage";
import type { ClipWord } from "./clipTrim";
import type { DeliverFiles, NamedExportFiles } from "./deliverFiles";
import type {
  Chapter,
  Clip,
  EpisodeSettings,
  ExportOptions,
  ExportRequest,
  ExportState,
  ReadinessFacts,
} from "./deliverLogic";
import type { FeedBenchProps } from "./FeedBench";
import type { ExportScope } from "./outputFacts";
import type { ListenFacts, OutputVerbId } from "./outputLogic";
import type { TranscriptOptions } from "./transcriptLogic";

export type DeliverStageProps = {
  facts: ReadinessFacts;
  /** Episode length in seconds. */
  total: number;
  initialSettings: EpisodeSettings;
  initialChapters: readonly Chapter[];
  initialClips: readonly Clip[];
  saveTo?: string;
  exportState: ExportState;
  exportScope?: ExportScope;
  /** The files the export folder holds, shown as rows in the section that owns each. */
  files?: DeliverFiles;
  namedFiles?: NamedExportFiles;
  /** Fixed reference timestamp in ms for deterministic Last export age formatting in tests/stories. */
  lastExportNowMs?: number;
  clock?: { time: string; total: string };

  /** Playhead in seconds, where Add at playhead puts a chapter. */
  getPlayheadSec: () => number;
  /** Episode words in seconds, sorted by start; clip trim handles snap to them. Without them the handles move freely. */
  words?: readonly ClipWord[];
  /** Peaks spread evenly over the episode, 0 to 1, for the clip trim strip. */
  peaks?: readonly number[];
  /** "wide" is the rail and one open output; "phone" the single column. */
  layout?: "wide" | "phone";
  /** Where the open output is remembered on this device. */
  projectPath?: string | null;
  /** The Listen link row's facts for the rail; null or absent hides the row there. */
  listenFacts?: ListenFacts | null;
  /** Rail verbs the host owns: the Listen link's copy, retry and Refresh mix. */
  onOutputVerb?: (id: OutputVerbId) => void;
  state?: "ready" | "loading" | "error";
  /** Guests get Review only; Deliver shows a Cover instead of controls. */
  guest?: boolean;
  toastMs?: number;
  /** Each change to the chapters or clips, after the first values. */
  onChapters?: (chapters: readonly Chapter[]) => void;
  onClips?: (clips: readonly Clip[]) => void;
  /** False hides the Listen link section even when the host offers one. */
  showLink?: boolean;
  /** False when the app frame already carries the Player bar. */
  showPlayer?: boolean;
  exportOptions?: ExportOptions;
  /** Without it the Transcript section is not shown. */
  transcript?: TranscriptOptions;
  /**
   * The host's Listen link row, in the Listen link section. It gets
   * `highlight` once an export is done, and `phone`. Without it the section is not shown.
   */
  listen?: (state: {
    highlight: boolean;
    phone: boolean;
    returnFocus: () => HTMLHeadingElement | null;
  }) => ReactNode;
  /** The Podcast listing, loaded above this body, shown after the Listen link. Without it the section is not shown. */
  feed?: FeedBenchProps;
  dawSession?: ReactNode;
  /** Called when Undo brings a removed clip back, so a host can take the removal back too. */
  onClipRestore?: (clip: Clip) => void;
  /** True when each clip title is saved as it is finished (Enter or leaving the field), not on every keystroke. */
  clipTitleCommit?: boolean;
  onFix: (stage: StageId, target?: string) => void;
  onExport: (request: ExportRequest, ownsDraft?: () => boolean) => void;
  onCancel?: () => void;
  /** Without it the Saves to line is not shown. */
  onChangeFolder?: () => void;
  onPlayFrom: (seconds: number) => void;
  onPlayClip: (id: string) => void;
  onFindClips: () => void;
  /** True while Find clips runs; the button reads unavailable with the reason. */
  findingClips?: boolean;
  onOpenClipInEdit: (id: string) => void;
  onRetry?: () => void;
};
