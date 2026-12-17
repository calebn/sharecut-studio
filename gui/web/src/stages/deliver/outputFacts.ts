import type { DeliverExportStatus } from "../../api";
import { needsMixFor } from "../../stage/frame/invite/inviteLogic";
import type { OutputId } from "../../types/stage";
import type { DeliverFiles, NamedExportFiles } from "./deliverFiles";
import {
  type Chapter,
  type Clip,
  currentExportState,
  type EpisodeSettings,
  type ExportOptions,
  type ExportPart,
  type ExportState,
  exportBlocker,
  exportRequest,
  type LoudnessId,
} from "./deliverLogic";
import type { FeedSummary } from "./feedLogic";
import type { InThisExportProps } from "./InThisExport";
import type {
  ListenFacts,
  OptionalOutputId,
  OutputFacts,
  OutputRow,
} from "./outputLogic";
import { reachOf, type ShareOptions, shareRowsOf } from "./shareLogic";
import type { ExportedFilesLoad } from "./useExportedFiles";

export function listenFactsOf(
  options: ShareOptions | null,
): ListenFacts | null {
  if (!options) return null;
  if (!options.loaded) return { kind: "loading" };
  if (options.listFailed) return { kind: "failed" };
  if (options.blockedReason)
    return { kind: "blocked", reason: options.blockedReason };
  if (needsMixFor(options, { listen: true })) return { kind: "needs-mix" };
  const { listen } = shareRowsOf(options.rows);
  if (!listen) return { kind: "none" };
  return {
    kind: "made",
    version: listen.review_version_label ?? null,
    opened: Boolean(listen.last_used_at),
    networkOnly: reachOf(options.tunnel, listen.url) === "network",
    ...(listen.tracked === undefined ? {} : { tracked: listen.tracked }),
    ...(listen.older === undefined ? {} : { older: listen.older }),
  };
}

export type ExportScope =
  | { current: "whole" }
  | { current: "part"; previousWhole: ExportState };

type WholeEpisodeInput = {
  exportState: ExportState;
  exportScope?: ExportScope;
  settings: EpisodeSettings;
  clips: readonly Clip[];
  chapters: readonly Chapter[];
  edits?: string | null;
  loudnessChoice?: LoudnessId | null;
  wholeNamedFiles?: NamedExportFiles;
};

function wholeExportStateOf(
  exportState: ExportState,
  exportScope?: ExportScope,
): ExportState {
  return exportScope?.current === "part"
    ? exportScope.previousWhole
    : exportState;
}

export function wholeExportBlocker({
  loading,
  settings,
  exportState,
  exportScope,
  exportOptions,
  total,
}: {
  loading: boolean;
  settings: EpisodeSettings;
  exportState: ExportState;
  exportScope?: ExportScope;
  exportOptions?: ExportOptions;
  total: number;
}): string | undefined {
  return loading
    ? "Still loading."
    : exportBlocker(
        { ...settings, part: { mode: "whole" } },
        wholeExportStateOf(exportState, exportScope),
        exportOptions,
        total,
      );
}

export function wholeEpisodeFacts({
  exportState,
  exportScope,
  settings,
  clips,
  chapters,
  edits,
  loudnessChoice,
  wholeNamedFiles,
}: WholeEpisodeInput): Pick<
  OutputFacts,
  "exportState" | "request" | "staleContext"
> {
  const state = wholeExportStateOf(exportState, exportScope);
  const request = exportRequest(
    { ...settings, part: { mode: "whole" } },
    clips,
    chapters,
    undefined,
    edits,
    loudnessChoice,
  );
  return {
    exportState: currentExportState(state, request),
    request,
    staleContext: {
      namedFiles: Boolean(wholeNamedFiles),
      ...(loudnessChoice === undefined ? {} : { loudnessChoice }),
    },
  };
}

export function outputFactsOf({
  loading,
  whole,
  exportStatus,
  exportBlocker,
  files,
  filesLoad,
  nowMs,
  chapters,
  clips,
  findingClips,
  listen,
  shareLink,
  feed,
  episodeNeverNextWithoutExport,
  deliverSkip,
  deliverEmpty,
}: {
  loading: boolean;
  whole: Pick<OutputFacts, "exportState" | "request" | "staleContext">;
  exportStatus?: DeliverExportStatus | null;
  exportBlocker?: string;
  files?: DeliverFiles;
  filesLoad: ExportedFilesLoad;
  nowMs: number;
  chapters: number;
  clips: readonly Clip[] | null;
  findingClips: boolean;
  listen: ListenFacts | null;
  shareLink?: boolean;
  feed: FeedSummary | null;
  episodeNeverNextWithoutExport?: boolean;
  deliverSkip?: readonly OptionalOutputId[];
  deliverEmpty?: Partial<Record<OptionalOutputId, boolean>>;
}): OutputFacts {
  return {
    loading,
    ...whole,
    ...(exportStatus === undefined ? {} : { exportStatus }),
    ...(exportBlocker === undefined ? {} : { exportBlocker }),
    ...(files === undefined ? {} : { files }),
    filesLoad,
    nowMs,
    chapters,
    clips:
      clips === null
        ? null
        : {
            total: clips.length,
            approved: clips.filter((c) => c.approved).length,
            finding: findingClips,
          },
    listen,
    ...(shareLink === undefined ? {} : { shareLink }),
    feed,
    ...(episodeNeverNextWithoutExport
      ? { episodeNeverNextWithoutExport: true }
      : {}),
    ...(deliverSkip ? { deliverSkip } : {}),
    ...(deliverEmpty ? { deliverEmpty } : {}),
  };
}

export function episodeManifestOf({
  part,
  named,
  hasTranscriptSection,
  chaptersCount,
  clips,
  showClips,
  pendingCuts,
  rows,
  onOpenChapters,
}: {
  part: ExportPart;
  named: boolean;
  hasTranscriptSection: boolean;
  chaptersCount: number;
  clips: readonly Clip[];
  showClips: boolean;
  pendingCuts: number;
  rows: readonly OutputRow[];
  onOpenChapters: () => void;
}): InThisExportProps {
  const byId = new Map(rows.map((r) => [r.id, r]));
  return {
    part,
    named,
    hasTranscriptSection,
    chaptersCount,
    chaptersSkipped: Boolean(byId.get("chapters")?.skipped),
    showClips,
    clipsSkipped: Boolean(byId.get("clips")?.skipped),
    approvedClips: clips.filter((c) => c.approved).length,
    clipIdeas: clips.filter((c) => !c.approved).length,
    pendingCuts,
    onOpenChapters,
  };
}

export function resolveOpen({
  view,
  stored,
  visible,
  next,
  loading,
  personOpened = true,
}: {
  view: OutputId | null;
  stored: OutputId | null;
  visible: readonly OutputId[];
  next: OutputId | null;
  loading: boolean;
  personOpened?: boolean;
}): OutputId | null {
  if (
    view &&
    (personOpened || !stored || !visible.includes(stored)) &&
    visible.includes(view)
  ) {
    return view;
  }
  if (stored && visible.includes(stored)) return stored;
  if (loading) return null;
  if (next && visible.includes(next)) return next;
  return "episode";
}
