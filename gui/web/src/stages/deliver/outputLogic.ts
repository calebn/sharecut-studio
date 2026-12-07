import { capabilityOf } from "../../models";
import { LOOKING_REASON } from "../../stage/frame/invite/inviteLogic";
import type { StatusRowState } from "../../system/statusText";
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

export const OUTPUT_IDS = [
  "episode",
  "chapters",
  "listen",
  "feed",
  "clips",
] as const;

export type OutputId = (typeof OUTPUT_IDS)[number];

export const OUTPUT_TITLE: Readonly<Record<OutputId, string>> = {
  episode: "Episode file",
  chapters: "Chapters",
  listen: "Listen link",
  feed: "Show notes and feed",
  clips: "Clips",
};

export type Attention = "act" | "wait" | "offer" | "none";

export type OutputVerbId =
  | "reveal"
  | "download"
  | "add-chapter"
  | "copy-listen-link"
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
};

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
    };

export type OutputFacts = {
  loading: boolean;
  exportState: ExportState;
  request: ExportRequest;
  staleContext: { namedFiles: boolean; loudnessChoice?: LoudnessId | null };
  exportBlocker?: string;
  files?: DeliverFiles;
  filesLoading: boolean;
  nowMs: number;
  chapters: number;
  clips: { total: number; approved: number; finding: boolean };
  listen: ListenFacts | null;
  feed: FeedSummary | null;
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

function lastFilesVerb(files: DeliverFiles | undefined): OutputVerb | null {
  if (!files) return null;
  return files.access === "reveal"
    ? { id: "reveal", label: "Reveal", name: "Reveal the last export" }
    : { id: "download", label: "Download", name: "Download the last export" };
}

function changedDetail(causes: readonly string[]): string {
  const chapters = causes.includes("chapters");
  const clips = causes.includes("clips");
  if (chapters && clips) return " · chapters and clips changed";
  if (chapters) return " · chapters changed";
  return clips ? " · clips changed" : "";
}

function persistedEpisode(facts: OutputFacts): RowBody {
  if (facts.filesLoading) return body("queued", LOADING_STATUS.episode, "wait");
  const summary = lastExportSummaryOf(facts.files, facts.nowMs);
  if (!summary || !facts.files?.lastExportedAt)
    return body("queued", "Not exported yet", "act");
  if (summary.state === "needs-you")
    return body(
      "needs-you",
      "Edited since export",
      "act",
      lastFilesVerb(facts.files),
    );
  const age = formatLastExportAge(facts.files.lastExportedAt, facts.nowMs);
  return body("done", `Exported ${age}`, "none");
}

function episodeRow(facts: OutputFacts): RowBody {
  const state = facts.exportState;
  switch (state.phase) {
    case "running":
      return {
        ...body("running", "Exporting", "wait"),
        ...(state.progress === null ? {} : { progress: state.progress }),
      };
    case "confirming":
      return body("needs-you", "Answer the replacement question", "act");
    case "needs-model":
      return body(
        "needs-you",
        dropStop(
          facts.exportBlocker ??
            `Needs ${capabilityOf(state.model.id, state.model.label).what}`,
        ),
        "act",
      );
    case "failed":
      return body("failed", "Export failed · try Export again", "act");
    case "stale": {
      const title = staleTitle(state, facts.staleContext);
      const detail =
        title === "Edited since export"
          ? changedDetail(staleCauses(state.exported, facts.request))
          : "";
      return body(
        "needs-you",
        `${title}${detail}`,
        "act",
        lastFilesVerb(facts.files),
      );
    }
    case "done":
      return body("done", `Exported ${state.when}`, "none");
    case "unconfirmed":
      return body(
        "done",
        "Current export settings could not be checked",
        "wait",
      );
    case "cancelled":
      return state.when
        ? body("done", `Exported ${state.when} · last run cancelled`, "none")
        : body("needs-you", "Export cancelled", "act");
    default:
      return persistedEpisode(facts);
  }
}

function chaptersRow(count: number): RowBody {
  const add: OutputVerb = {
    id: "add-chapter",
    label: "Add",
    name: "Add chapter at playhead",
  };
  return count === 0
    ? body("queued", "Optional · helps listeners skip around", "none", add)
    : body("done", plural(count, "chapter"), "none", add);
}

const COPY_LINK: OutputVerb = {
  id: "copy-listen-link",
  label: "Copy link",
  name: "Copy listen link",
};

function listenRow(listen: ListenFacts): RowBody {
  switch (listen.kind) {
    case "loading":
      return body("queued", LOADING_STATUS.listen, "wait", {
        ...COPY_LINK,
        disabledReason: LOOKING_REASON,
      });
    case "failed":
      return body("failed", "Could not check your links", "none", {
        id: "retry-links",
        label: "Try again",
        name: "Check your links again",
      });
    case "blocked":
      return body("unavailable", dropStop(listen.reason), "none");
    case "needs-mix":
      return body("needs-you", "Make a mix to share", "act", {
        id: "refresh-mix",
        label: "Refresh mix",
        name: "Refresh mix for the listen link",
      });
    case "none":
      return body(
        "queued",
        "Optional · a link people can play",
        "offer",
        COPY_LINK,
      );
    default: {
      if (listen.networkOnly)
        return body(
          "needs-you",
          "Only people on this network can open it",
          "act",
          COPY_LINK,
        );
      const made = listen.version ? `Pinned to ${listen.version}` : "Link made";
      const opened = listen.opened ? "opened" : "not opened yet";
      return body("done", `${made} · ${opened}`, "none", COPY_LINK);
    }
  }
}

const FEED_ATTENTION: Readonly<Record<FeedSummaryKind, Attention>> = {
  loading: "wait",
  error: "none",
  writing: "wait",
  "write-failed": "act",
  "no-show": "offer",
  "choose-show": "offer",
  "not-written": "offer",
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
      name: "Load the listing again",
    };
  return {
    id: "copy-notes",
    label: "Copy notes",
    name: "Copy show notes",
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

function clipsRow(clips: OutputFacts["clips"]): RowBody {
  if (clips.finding) return body("running", "Finding clips", "none");
  if (clips.total === 0)
    return body("queued", "Optional · short clips to share", "offer", {
      id: "find-clips",
      label: "Find",
      name: "Find clips",
    });
  if (clips.approved === 0)
    return body(
      "queued",
      `${plural(clips.total, "clip")} found · none approved yet`,
      "offer",
    );
  const open = clips.total - clips.approved;
  return body(
    "done",
    open > 0
      ? `${clips.approved} approved · ${open} to decide`
      : `${clips.approved} approved`,
    "none",
  );
}

function bodyOf(id: OutputId, facts: OutputFacts): RowBody | null {
  if (id === "listen" && facts.listen === null) return null;
  if (id === "feed" && facts.feed === null) return null;
  if (facts.loading) return body("queued", LOADING_STATUS[id], "wait");
  if (id === "episode") return episodeRow(facts);
  if (id === "chapters") return chaptersRow(facts.chapters);
  if (id === "listen" && facts.listen) return listenRow(facts.listen);
  if (id === "feed" && facts.feed) return feedRow(facts.feed);
  return clipsRow(facts.clips);
}

export function outputRows(facts: OutputFacts): OutputRow[] {
  return OUTPUT_IDS.flatMap((id) => {
    const row = bodyOf(id, facts);
    return row ? [{ id, title: OUTPUT_TITLE[id], need: NEED[id], ...row }] : [];
  });
}

const NEXT_ORDER: readonly OutputId[] = OUTPUT_IDS.filter(
  (id) => id !== "chapters",
);

export function nextOutput(rows: readonly OutputRow[]): OutputId | null {
  const byId = new Map(rows.map((row) => [row.id, row]));
  const present = NEXT_ORDER.flatMap((id) => byId.get(id) ?? []);
  for (const row of present) {
    if (row.attention === "act") return row.id;
    if (row.attention === "wait")
      return row.id === "episode" && row.state === "running" ? "episode" : null;
  }
  return present.find((row) => row.attention === "offer")?.id ?? null;
}
