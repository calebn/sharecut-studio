import type { DeliverExportStatus } from "../../api";
import { capabilityOf } from "../../models";
import { LOOKING_REASON } from "../../stage/frame/invite/inviteLogic";
import type { StatusRowState } from "../../system/statusText";
import { OUTPUT_IDS, type OutputId } from "../../types/stage";
import type { DeliverFiles } from "./deliverFiles";
import {
  type ExportRequest,
  type ExportState,
  type LoudnessId,
  plural,
  staleCauses,
  staleTitle,
} from "./deliverLogic";
import type { FeedSummary, FeedSummaryKind } from "./feedLogic";
import { formatLastExportAge, lastExportSummaryOf } from "./lastExport";
import type { ExportedFilesLoad } from "./useExportedFiles";

export const OUTPUT_TITLE: Readonly<Record<OutputId, string>> = {
  episode: "Episode file",
  chapters: "Chapters",
  listen: "Listen link",
  feed: "Show notes and feed",
  clips: "Clips",
};

type Attention = "act" | "wait" | "none";

export type OutputVerbId =
  | "add-chapter"
  | "copy-listen-link"
  | "update-listen-link"
  | "retry-links"
  | "refresh-mix"
  | "copy-notes"
  | "retry-feed"
  | "find-clips";

export type OutputVerb = {
  id: OutputVerbId;
  label: string;
  name: string;
  disabledReason?: string;
};

export type OutputRow = {
  id: OutputId;
  title: string;
  need: "required" | "optional";
  state: StatusRowState;
  status: string;
  verb: OutputVerb | null;
  attention: Attention;
  progress?: number;
  skipped?: boolean;
  holdsNothing?: boolean;
};

export type OptionalOutputId = Exclude<OutputId, "episode">;

export type ListenFacts =
  | { kind: "loading" }
  | { kind: "failed" }
  | { kind: "blocked"; reason: string }
  | { kind: "needs-mix" }
  | { kind: "none" }
  | {
      kind: "made";
      version: string | null;
      opened: boolean;
      networkOnly: boolean;
      tracked?: boolean;
      older?: boolean;
    };

export type OutputFacts = {
  loading: boolean;
  exportState: ExportState;
  request: ExportRequest;
  staleContext: { namedFiles: boolean; loudnessChoice?: LoudnessId | null };
  exportStatus?: DeliverExportStatus | null;
  exportBlocker?: string;
  files?: DeliverFiles;
  filesLoad: ExportedFilesLoad;
  nowMs: number;
  chapters: number;
  clips: { total: number; approved: number; finding: boolean } | null;
  listen: ListenFacts | null;
  feed: FeedSummary | null;
  /** True when the system URL share sheet (`navigator.share` + coarse primary pointer) is available. */
  shareLink?: boolean;
  /** Editor view: when exports are disabled or omitted, Episode file never shows Next. */
  episodeNeverNextWithoutExport?: boolean;
  /** Optional outputs skipped for this episode. */
  deliverSkip?: readonly OptionalOutputId[];
  /** Server-reported empty status per optional output. */
  deliverEmpty?: Partial<Record<OptionalOutputId, boolean>>;
};

type RowBody = Omit<OutputRow, "id" | "title" | "need">;

const NEED: Readonly<Record<OutputId, OutputRow["need"]>> = {
  episode: "required",
  chapters: "optional",
  listen: "optional",
  feed: "optional",
  clips: "optional",
};

const LOADING_STATUS: Readonly<Record<OutputId, string>> = {
  episode: "Checking the last export",
  chapters: "Loading chapters",
  listen: "Checking your links",
  feed: "Loading the listing",
  clips: "Loading clips",
};

const dropStop = (text: string) => text.replace(/\.$/, "");

const body = (
  state: StatusRowState,
  status: string,
  attention: Attention,
  verb: OutputVerb | null = null,
): RowBody => ({ state, status, attention, verb });

function changedDetail(causes: readonly string[]): string {
  const chapters = causes.includes("chapters");
  const clips = causes.includes("clips");
  if (chapters && clips) return " · chapters and clips changed";
  if (chapters) return " · chapters changed";
  return clips ? " · clips changed" : "";
}

function persistedEpisode(facts: OutputFacts): RowBody {
  if (facts.filesLoad === "loading")
    return body("queued", LOADING_STATUS.episode, "wait");
  if (facts.filesLoad === "error")
    return body("failed", "Exported files could not be loaded", "wait");
  const summary = lastExportSummaryOf(facts.files, facts.nowMs);
  if (!summary || !facts.files?.lastExportedAt)
    return body("queued", "Never exported", "act");
  if (summary.state === "needs-you")
    return body("needs-you", "Edited since export", "act");
  const age = formatLastExportAge(facts.files.lastExportedAt, facts.nowMs);
  return body("done", `Exported ${age}`, "none");
}

const exportingLine = (progress: number | null) =>
  progress === null
    ? "Exporting"
    : `Exporting · ${Math.floor(Math.min(1, Math.max(0, progress)) * 10) * 10}%`;

export function formatLufsValue(lufs: number): string {
  const abs = Math.abs(lufs);
  const formatted = Number.isInteger(abs) ? String(abs) : abs.toFixed(1);
  return `${lufs < 0 ? "−" : ""}${formatted} LUFS`;
}

export function formatListenExportTime(label: string): string {
  if (/^\d{4}-\d{2}-\d{2}T/.test(label)) {
    const parsed = new Date(label);
    if (!Number.isNaN(parsed.getTime())) {
      return parsed.toLocaleTimeString([], {
        hour: "numeric",
        minute: "2-digit",
      });
    }
  }
  return label;
}

function episodeRow(facts: OutputFacts): RowBody {
  const state = facts.exportState;
  const es = facts.exportStatus;
  if (es?.marker_only_exporting && state.phase !== "running") {
    return body("running", "Exporting", "wait");
  }
  const blocked = (): RowBody | null => {
    if (!facts.exportBlocker) return null;
    if (facts.exportBlocker === "Wait for the settings to load.")
      return body("queued", "Checking export settings", "wait");
    if (facts.exportBlocker === "Saving your changes first.")
      return body("queued", "Saving your changes", "wait");
    return body("needs-you", dropStop(facts.exportBlocker), "act");
  };
  const loudnessNote =
    es?.master_qc?.loudness_changed_lufs != null
      ? ` · loudness changed to ${formatLufsValue(es.master_qc.loudness_changed_lufs)}`
      : "";
  let result: RowBody;
  switch (state.phase) {
    case "running":
      return {
        ...body("running", exportingLine(state.progress), "wait"),
        ...(state.progress === null ? {} : { progress: state.progress }),
      };
    case "confirming":
      result = body("needs-you", "Answer the replacement question", "act");
      break;
    case "needs-model":
      result = body(
        "needs-you",
        dropStop(
          facts.exportBlocker ??
            `Needs ${capabilityOf(state.model.id, state.model.label).what}`,
        ),
        "act",
      );
      break;
    case "failed": {
      const blockerRow = blocked();
      if (blockerRow) {
        result = blockerRow;
        break;
      }
      const cause = dropStop(state.cause ?? "").trim();
      result = body(
        "failed",
        cause ? `Export failed · ${cause}` : "Export failed · try Export again",
        "act",
      );
      break;
    }
    case "stale": {
      const blockerRow = blocked();
      if (blockerRow) {
        result = blockerRow;
        break;
      }
      const title = staleTitle(state, facts.staleContext);
      const causeSuffix =
        title === "Edited since export"
          ? changedDetail(staleCauses(state.exported, facts.request))
          : "";
      const detail = `${causeSuffix}${loudnessNote}`;
      result = body("needs-you", `${title}${detail}`, "act");
      break;
    }
    case "done": {
      const blockerRow = blocked();
      if (blockerRow) {
        result = blockerRow;
        break;
      }
      if (es?.currency === "needs_redoing") {
        result = body(
          "needs-you",
          es.master_qc?.too_loud
            ? "Too loud in places"
            : "Export needs redoing",
          "act",
        );
        break;
      }
      if (es?.master_qc?.too_loud) {
        result = body(
          "needs-you",
          `Exported ${state.when} · too loud in places`,
          "act",
        );
        break;
      }
      result = body("done", `Exported ${state.when}`, "none");
      break;
    }
    case "unconfirmed":
      if (es?.master_qc?.too_loud) {
        result = body("needs-you", "Exported · too loud in places", "act");
        break;
      }
      result = body(
        "queued",
        "Current export settings could not be checked",
        "wait",
      );
      break;
    case "cancelled":
      result =
        blocked() ??
        (es?.currency === "needs_redoing"
          ? body("needs-you", "Export needs redoing", "act")
          : state.when
            ? body(
                "done",
                `Exported ${state.when} · last run cancelled`,
                "none",
              )
            : persistedEpisode(facts));
      break;
    default: {
      const blockerRow = blocked();
      if (blockerRow) {
        result = blockerRow;
        break;
      }
      if (es?.currency === "needs_redoing") {
        result = body(
          "needs-you",
          es.master_qc?.too_loud
            ? "Too loud in places"
            : "Export needs redoing",
          "act",
        );
        break;
      }
      if (es?.currency === "edited") {
        result = body("needs-you", `Edited since export${loudnessNote}`, "act");
        break;
      }
      if (es?.master_qc?.too_loud && es.currency === "current") {
        const persisted = persistedEpisode(facts);
        result = body(
          "needs-you",
          persisted.state === "done"
            ? `${persisted.status} · too loud in places`
            : "Too loud in places",
          "act",
        );
        break;
      }
      result = persistedEpisode(facts);
      break;
    }
  }
  if (facts.episodeNeverNextWithoutExport && result.attention === "act") {
    return { ...result, attention: "none" };
  }
  return result;
}

function chaptersRow(count: number): RowBody {
  const add: OutputVerb = {
    id: "add-chapter",
    label: "Add chapter",
    name: "Add chapter",
  };
  return count === 0
    ? body("queued", "Optional · helps listeners skip around", "none", add)
    : body("done", plural(count, "chapter"), "none", add);
}

const COPY_LINK: OutputVerb = {
  id: "copy-listen-link",
  label: "Copy link",
  name: "Copy link to the episode",
};

const SHARE_LINK: OutputVerb = {
  id: "copy-listen-link",
  label: "Share link",
  name: "Share link to the episode",
};

const UPDATE_LINK: OutputVerb = {
  id: "update-listen-link",
  label: "Update link",
  name: "Update link to the latest export",
};

function listenRow(
  listen: ListenFacts,
  exported: boolean,
  shareLink = false,
): RowBody {
  const linkVerb = shareLink ? SHARE_LINK : COPY_LINK;
  switch (listen.kind) {
    case "loading":
      return body("queued", LOADING_STATUS.listen, "wait", {
        ...linkVerb,
        disabledReason: LOOKING_REASON,
      });
    case "failed":
      return body("failed", "Could not check your links", "none", {
        id: "retry-links",
        label: "Try again",
        name: "Try again to check your links",
      });
    case "blocked":
      return body("unavailable", dropStop(listen.reason), "none");
    case "needs-mix":
      return body("needs-you", "Make a mix to share", "none", {
        id: "refresh-mix",
        label: "Refresh mix",
        name: "Refresh mix for the listen link",
      });
    case "none":
      return exported
        ? body("queued", "Optional · a link people can play", "act", linkVerb)
        : body("queued", "Optional · a link people can play", "none");
    default: {
      if (listen.tracked && listen.older) {
        const statusText = listen.version
          ? `Plays the ${formatListenExportTime(listen.version)} export`
          : "Plays an older export";
        return exported
          ? body("needs-you", statusText, "act", UPDATE_LINK)
          : body("needs-you", statusText, "none", linkVerb);
      }
      if (listen.networkOnly)
        return body(
          "needs-you",
          "Only people on this network can open it",
          "none",
          linkVerb,
        );
      if (listen.tracked) {
        const made = listen.version
          ? `Plays the ${formatListenExportTime(listen.version)} export`
          : "Link made";
        const opened = listen.opened ? "opened" : "not opened yet";
        return body("done", `${made} · ${opened}`, "none", linkVerb);
      }
      const made = listen.version ? `Pinned to ${listen.version}` : "Link made";
      const opened = listen.opened ? "opened" : "not opened yet";
      return body("done", `${made} · ${opened}`, "none", linkVerb);
    }
  }
}

const FEED_ATTENTION: Readonly<Record<FeedSummaryKind, Attention>> = {
  loading: "wait",
  error: "none",
  writing: "none",
  "write-failed": "act",
  "no-show": "none",
  "choose-show": "none",
  "not-written": "none",
  stale: "act",
  check: "act",
  current: "none",
};

function feedVerb(feed: FeedSummary): OutputVerb | null {
  if (feed.kind === "loading") return null;
  if (feed.kind === "error")
    return {
      id: "retry-feed",
      label: "Try again",
      name: "Try again to load the listing",
    };
  return {
    id: "copy-notes",
    label: "Copy notes",
    name: "Copy notes",
    ...(feed.notes ? {} : { disabledReason: "Nothing to copy yet." }),
  };
}

function feedRow(feed: FeedSummary): RowBody {
  return body(
    feed.state,
    feed.status,
    FEED_ATTENTION[feed.kind],
    feedVerb(feed),
  );
}

const FIND_CLIPS: OutputVerb = {
  id: "find-clips",
  label: "Find clips",
  name: "Find clips",
};

function clipsRow(clips: NonNullable<OutputFacts["clips"]>): RowBody {
  if (clips.finding) return body("running", "Finding clips", "none");
  if (clips.total === 0)
    return body(
      "queued",
      "Optional · short clips to share",
      "none",
      FIND_CLIPS,
    );
  const ideas = clips.total - clips.approved;
  const toDecide = `${plural(ideas, "idea")} to decide`;
  if (clips.approved === 0) return body("queued", toDecide, "act");
  const toExport = `${plural(clips.approved, "clip")} to export`;
  return ideas > 0
    ? body("done", `${toExport} · ${toDecide}`, "act")
    : body("done", toExport, "none", FIND_CLIPS);
}

function bodyOf(
  id: OutputId,
  facts: OutputFacts,
  exported: boolean,
): RowBody | null {
  if (id === "listen" && facts.listen === null) return null;
  if (id === "feed" && facts.feed === null) return null;
  if (id === "clips" && facts.clips === null) return null;
  if (facts.loading) return body("queued", LOADING_STATUS[id], "wait");
  if (id === "episode") return episodeRow(facts);
  if (id === "chapters") return chaptersRow(facts.chapters);
  if (id === "listen")
    return facts.listen
      ? listenRow(facts.listen, exported, facts.shareLink)
      : null;
  if (id === "feed") return facts.feed ? feedRow(facts.feed) : null;
  return facts.clips ? clipsRow(facts.clips) : null;
}

function holdsNothingOf(
  id: OptionalOutputId,
  facts: OutputFacts,
): boolean | undefined {
  switch (id) {
    case "chapters":
      return facts.chapters === 0;
    case "listen": {
      if (!facts.listen) return facts.deliverEmpty?.listen;
      if (facts.listen.kind === "none") return true;
      if (facts.listen.kind === "made") return false;
      return facts.deliverEmpty?.listen ?? facts.listen.kind === "needs-mix";
    }
    case "feed": {
      if (!facts.feed) return facts.deliverEmpty?.feed;
      if (facts.feed.kind === "loading" || facts.feed.kind === "error") {
        return facts.deliverEmpty?.feed;
      }
      if (
        facts.feed.kind === "no-show" ||
        facts.feed.kind === "choose-show" ||
        facts.feed.kind === "not-written" ||
        facts.feed.kind === "write-failed"
      ) {
        return (
          facts.deliverEmpty?.feed ??
          (facts.feed.kind === "no-show" || facts.feed.kind === "choose-show")
        );
      }
      return false;
    }
    case "clips":
      return facts.clips
        ? facts.clips.total === 0 && !facts.clips.finding
        : facts.deliverEmpty?.clips;
  }
}

export function outputRows(facts: OutputFacts): OutputRow[] {
  const exported = !facts.loading && episodeRow(facts).state === "done";
  return OUTPUT_IDS.flatMap((id) => {
    const row = bodyOf(id, facts, exported);
    if (!row) return [];
    if (id === "episode" || facts.loading) {
      return [{ id, title: OUTPUT_TITLE[id], need: NEED[id], ...row }];
    }
    const holdsNothing = holdsNothingOf(id, facts);
    const skipped =
      Boolean(facts.deliverSkip?.includes(id)) && Boolean(holdsNothing);
    if (skipped) {
      return [
        {
          id,
          title: OUTPUT_TITLE[id],
          need: NEED[id],
          state: "queued",
          status: "Skipped for this episode",
          attention: "none",
          verb: null,
          skipped: true,
          holdsNothing: true,
        },
      ];
    }
    return [
      {
        id,
        title: OUTPUT_TITLE[id],
        need: NEED[id],
        ...row,
        skipped: false,
        ...(holdsNothing === undefined ? {} : { holdsNothing }),
      },
    ];
  });
}

export function thenTargetOf(
  current: OutputId,
  rows: readonly OutputRow[],
): OutputId | null {
  const start = OUTPUT_IDS.indexOf(current);
  if (start < 0) return null;
  const byId = new Map(rows.map((row) => [row.id, row]));
  for (let i = start + 1; i < OUTPUT_IDS.length; i += 1) {
    const id = OUTPUT_IDS[i];
    if (!id) continue;
    const row = byId.get(id);
    if (row && !row.skipped) return id;
  }
  return null;
}

const NEXT_ORDER: readonly OutputId[] = OUTPUT_IDS.filter(
  (id) => id !== "chapters",
);

export function nextOutput(rows: readonly OutputRow[]): OutputId | null {
  const byId = new Map(rows.map((row) => [row.id, row]));
  for (const id of NEXT_ORDER) {
    const row = byId.get(id);
    if (row?.attention === "act") return id;
    if (row?.attention === "wait") return null;
  }
  return null;
}
