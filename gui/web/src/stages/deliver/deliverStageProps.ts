import { cloneElement, isValidElement, type ReactNode } from "react";
import type { DeliverExportStatus } from "../../api";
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
import type {
  ListenFacts,
  OptionalOutputId,
  OutputVerbId,
} from "./outputLogic";
import type { TranscriptOptions } from "./transcriptLogic";
import type { ExportedFilesLoad } from "./useExportedFiles";

export type DeliverStageProps = {
  facts: ReadinessFacts;
  total: number;
  initialSettings: EpisodeSettings;
  initialChapters: readonly Chapter[];
  initialClips: readonly Clip[];
  saveTo?: string;
  exportState: ExportState;
  exportStatus?: DeliverExportStatus | null;
  exportScope?: ExportScope;
  files?: DeliverFiles;
  filesLoad?: ExportedFilesLoad;
  namedFiles?: NamedExportFiles;
  lastExportNowMs?: number;
  clock?: { time: string; total: string };

  getPlayheadSec: () => number;
  words?: readonly ClipWord[];
  peaks?: readonly number[];
  layout?: "wide" | "phone";
  projectPath?: string | null;
  listenFacts?: ListenFacts | null;
  deliverSkip?: readonly OptionalOutputId[];
  deliverEmpty?: Partial<Record<OptionalOutputId, boolean>>;
  skippableOutputs?: readonly OptionalOutputId[];
  afterExportLine?: boolean;
  onSkipOutput?: (
    id: OptionalOutputId,
    skip: boolean,
  ) => Promise<void | (() => Promise<void>)> | void;
  onOutputVerb?: (id: OutputVerbId) => void;
  state?: "ready" | "loading" | "error";
  guest?: boolean;
  toastMs?: number;
  onChapters?: (chapters: readonly Chapter[]) => void;
  onClips?: (clips: readonly Clip[]) => void;
  showLink?: boolean;
  showClips?: boolean;
  showPlayer?: boolean;
  editorReadiness?: boolean;
  episodeNeverNextWithoutExport?: boolean;
  customFoot?: ReactNode;
  exportOptions?: ExportOptions;
  transcript?: TranscriptOptions;
  listen?: (state: {
    highlight: boolean;
    phone: boolean;
    share: boolean;
    returnFocus: () => HTMLHeadingElement | null;
  }) => ReactNode;
  feed?: FeedBenchProps;
  dawSession?: ReactNode;
  onClipRestore?: (clip: Clip) => void;
  clipTitleCommit?: boolean;
  onFix: (stage: StageId, target?: string) => void;
  onExport: (request: ExportRequest, ownsDraft?: () => boolean) => void;
  onCancel?: () => void;
  onChangeFolder?: () => void;
  onPlayFrom: (seconds: number) => void;
  onPlayClip: (id: string) => void;
  onFindClips: () => void;
  findingClips?: boolean;
  onOpenClipInEdit: (id: string) => void;
  onSelectChapter?: (chapter: Chapter | null) => void;
  onSelectClip?: (clipId: string | null) => void;
  selectedChapterId?: string | null;
  selectedClipId?: string | null;
  onBackToOrigin?: () => void;
  onRetry?: () => void;
};

export function withDawFormatFocus(
  dawSession: ReactNode,
  focusSeq: number,
  onHandled: () => void,
): ReactNode {
  if (
    focusSeq <= 0 ||
    !isValidElement<{
      focusFormatSeq?: number;
      onFocusFormatHandled?: () => void;
    }>(dawSession)
  ) {
    return dawSession;
  }
  return cloneElement(dawSession, {
    focusFormatSeq: focusSeq,
    onFocusFormatHandled: onHandled,
  });
}
