import type { StatusRowState, StatusState } from "../../system/statusText";
import type {
  Fact,
  FeedCommand,
  FeedEdit,
  FeedView,
  FieldKey,
  FieldValue,
  Finding,
  Fix,
  Known,
  PinAuthor,
  Resolved,
  Severity,
  WriteRequest,
} from "../../types/feedView";
import type { StageRole } from "../../types/stage";
import { canEditStage, isHostRole } from "../../utils/can";
import { plural, thingsLeft } from "./deliverLogic";

export { plural };

/** The stages that own the facts the listing reads but never edits. */
export type SourceOwner = "chapters" | "clips" | "speakers" | "transcript";

export const KEY = {
  title: "item.title",
  intro: "item.intro",
  notes: "item.notes",
  published: "item.pubDate",
  duration: "item.duration",
  guid: "item.guid",
  hosting: "item.enclosure.url",
  showTitle: "channel.title",
} as const;

export function isKnown<T>(fact: Fact<T>): fact is Known<T> {
  return fact.source.kind !== "pending";
}

type Record_ = FeedView["item"];

function missing(key: FieldKey): Fact<never> {
  return {
    value: null,
    source: { kind: "pending", why: `${key} is not in the view.`, fix: null },
  };
}

/** A string fact by key. A value of another type reads as missing, so a wrong shape never reaches the screen. */
export function textFact(record: Record_, key: FieldKey): Fact<string> {
  const fact = record[key] ?? missing(key);
  if (!isKnown(fact)) return fact;
  return typeof fact.value === "string"
    ? { value: fact.value, source: fact.source }
    : missing(key);
}

export function numberFact(record: Record_, key: FieldKey): Fact<number> {
  const fact = record[key] ?? missing(key);
  if (!isKnown(fact)) return fact;
  return typeof fact.value === "number"
    ? { value: fact.value, source: fact.source }
    : missing(key);
}

type PinField = {
  /** Names the field for assistive technology and the reset button. */
  label: string;
  /** The button that supplies a missing value. */
  add: string;
  multiline: boolean;
  /** `Use auto` where the value falls back to a derived one, `Clear` where nothing stands in. */
  reset: "Use auto" | "Clear";
  /** A yes or no, asked with a choice instead of free text. */
  yesNo?: true;
  /** A flag the service only accepts switched on; there is no No to choose, a clear is the way back. */
  yesOnly?: true;
};

/** The rows a click can edit. A key not listed here is shown, never edited. */
export const PIN_FIELDS: Readonly<Record<FieldKey, PinField>> = {
  [KEY.title]: {
    label: "episode title",
    add: "Add a title",
    multiline: false,
    reset: "Use auto",
  },
  [KEY.intro]: {
    label: "episode intro",
    add: "Add a line about this episode",
    multiline: true,
    reset: "Clear",
  },
  [KEY.notes]: {
    label: "notes",
    add: "Add notes",
    multiline: true,
    reset: "Use auto",
  },
  [KEY.hosting]: {
    label: "episode hosting address",
    add: "Add address",
    multiline: false,
    reset: "Clear",
  },
};

/** The show's own values, asked for in a small form when a fix names one the listing does not show. */
const SHOW_FIELDS: Readonly<Record<FieldKey, PinField>> = {
  "channel.title": {
    label: "show name",
    add: "Add a show name",
    multiline: false,
    reset: "Clear",
  },
  "channel.description": {
    label: "show description",
    add: "Describe the show",
    multiline: true,
    reset: "Clear",
  },
  "channel.link": {
    label: "show website",
    add: "Add a website",
    multiline: false,
    reset: "Clear",
  },
  "channel.language": {
    label: "language",
    add: "Add a language",
    multiline: false,
    reset: "Clear",
  },
  "channel.author": {
    label: "author",
    add: "Add an author",
    multiline: false,
    reset: "Clear",
  },
  "channel.category": {
    label: "category",
    add: "Add a category",
    multiline: false,
    reset: "Clear",
  },
  "channel.owner.name": {
    label: "owner name",
    add: "Add an owner",
    multiline: false,
    reset: "Clear",
  },
  "channel.owner.email": {
    label: "owner email",
    add: "Add an email",
    multiline: false,
    reset: "Clear",
  },
  "channel.copyright": {
    label: "copyright line",
    add: "Add a copyright line",
    multiline: false,
    reset: "Clear",
  },
  "channel.image": {
    label: "artwork address",
    add: "Choose artwork",
    multiline: false,
    reset: "Clear",
  },
  "channel.explicit": {
    label: "explicit content",
    add: "Say if it is explicit",
    multiline: false,
    reset: "Clear",
    yesNo: true,
  },
  "channel.block": {
    label: "hide from directories",
    add: "Choose whether to hide the show",
    multiline: false,
    reset: "Clear",
    yesNo: true,
    yesOnly: true,
  },
  "channel.complete": {
    label: "show is finished",
    add: "Say if the show is finished",
    multiline: false,
    reset: "Clear",
    yesNo: true,
    yesOnly: true,
  },
  "channel.mediaUrl": {
    label: "hosting address template",
    add: "Add address",
    multiline: false,
    reset: "Clear",
  },
  "channel.feedUrl": {
    label: "feed address",
    add: "Add the feed's address",
    multiline: false,
    reset: "Clear",
  },
  "channel.podcastGuid": {
    label: "podcast guid",
    add: "Add the show's guid",
    multiline: false,
    reset: "Clear",
  },
};

/** The words for any key a person can be asked to supply. An unlisted key reads as its own name. */
export function fieldOf(key: FieldKey): PinField {
  return (
    PIN_FIELDS[key] ??
    SHOW_FIELDS[key] ?? {
      label: key,
      add: "Add",
      multiline: false,
      reset: "Clear",
    }
  );
}

const COMMAND_LABEL: Record<FeedCommand, string> = {
  export_episode: "Export episode",
  create_show: "Set up your show",
  link_show: "Choose a show",
  choose_art: "Choose artwork",
  write_feed: "Write",
};

/** The words on a fix's button. They live here so the wire carries none. */
export function fixLabel(fix: Fix): string {
  if (fix.kind === "command") return COMMAND_LABEL[fix.command];
  return fieldOf(fix.kind === "input" ? fix.key : fix.edit.key).add;
}

export type SourceOpenArgs =
  [owner: SourceOwner] | [owner: "chapters", chapterAt: number];
export type OpenSource = (owner: SourceOwner, chapterAt?: number) => void;

export function openFindingSource(
  open: OpenSource,
  args: SourceOpenArgs,
): void {
  if (args.length === 2) open(args[0], args[1]);
  else open(args[0]);
}

export function findingSourceArgs(finding: Finding): SourceOpenArgs | null {
  if (finding.key !== "item.chapters") return null;
  return typeof finding.chapterAt === "number" &&
    Number.isFinite(finding.chapterAt)
    ? ["chapters", finding.chapterAt]
    : ["chapters"];
}

/** The key a fix still needs a value for, so a click opens its editor instead of sending. */
export function needsInput(fix: Fix): FieldKey | null {
  if (fix.kind === "command" && fix.command === "choose_art")
    return "channel.image";
  return fix.kind === "input" ? fix.key : null;
}

export const AGENT_MARK = "Agent";
export const GUEST_MARK = "Guest";
export const GUEST_MARK_WHY = "Set with an edit link";

type Mark = (source: Resolved) => string | null;
const MARKS: { [K in Resolved["kind"]]: Mark } = {
  derived: () => "Auto",
  inherited: () => "From your show",
  measured: () => null,
  minted: () => null,
  pinned: (source) => {
    if (source.kind !== "pinned") return "Edited";
    if (source.by === "agent") return AGENT_MARK;
    return source.by === "guest" ? GUEST_MARK : "Edited";
  },
};

/** What a value says about itself. A measured or minted value is a fact, so it carries no mark. */
export function markOf(source: Resolved): string | null {
  return MARKS[source.kind](source);
}

export function isDrifted(fact: Fact<FieldValue> | undefined): boolean {
  return (
    fact !== undefined && fact.source.kind === "pinned" && fact.source.drifted
  );
}

export const DRIFT_COPY = "This changed since you edited it";

const SEVERITY_RANK: Record<Severity, number> = {
  blocker: 0,
  warn: 1,
  info: 2,
};

export function sortFindings(findings: readonly Finding[]): Finding[] {
  return [...findings].sort(
    (a, b) =>
      SEVERITY_RANK[a.severity] - SEVERITY_RANK[b.severity] ||
      Number(a.fix === null) - Number(b.fix === null),
  );
}

export type Readiness =
  | { kind: "ready" }
  | { kind: "open"; left: number; first: Finding; blockers: number }
  | { kind: "check"; first: Finding };

/**
 * Info does not count toward what is left. An info finding on a pin whose
 * auto value changed still holds the strip back from "Ready to publish".
 */
export function readiness(view: FeedView): Readiness {
  const sorted = sortFindings(view.findings);
  const open = sorted.filter((f) => f.severity !== "info");
  const firstOpen = open[0];
  if (firstOpen)
    return {
      kind: "open",
      left: open.length,
      first: firstOpen,
      blockers: open.filter((f) => f.severity === "blocker").length,
    };
  const drift = sorted.find((f) => f.key && isDrifted(view.item[f.key]));
  return drift ? { kind: "check", first: drift } : { kind: "ready" };
}

/** What the Checks summary counts: findings to fix, else pins whose auto value changed. */
export function checksSummary(view: FeedView): string {
  const open = view.findings.filter((f) => f.severity !== "info").length;
  if (open > 0) return `${open} to fix`;
  const drift = view.findings.filter(
    (f) => f.key && isDrifted(view.item[f.key]),
  ).length;
  return drift > 0 ? `${drift} to check` : "All clear";
}

/** The strip's tone: only a blocker stops the feed, so warnings and drift read as a check, not a failure. */
export function readinessTone(state: Readiness): "blocker" | "warn" | "ok" {
  if (state.kind === "ready") return "ok";
  return state.kind === "open" && state.blockers > 0 ? "blocker" : "warn";
}

export function readinessTitle(state: Readiness): string {
  if (state.kind === "ready") return "Ready to publish";
  if (state.kind === "check") {
    const field = state.first.key ? PIN_FIELDS[state.first.key] : undefined;
    return `Check the ${field?.label ?? "listing"}`;
  }
  return thingsLeft(state.left);
}

const NOTHING: Fact<never> = {
  value: null,
  source: { kind: "pending", why: "", fix: null },
};

/** What the section holds while the listing has not loaded: nothing it would show. */
export const EMPTY_VIEW: FeedView = {
  show: { kind: "choose", shows: [] },
  channel: {},
  item: {},
  sections: {
    art: NOTHING,
    audio: NOTHING,
    chapters: NOTHING,
    credits: NOTHING,
    transcripts: NOTHING,
    soundbites: NOTHING,
  },
  notesHtml: "",
  findings: [],
  file: "none",
};

/** Who is looking: the host, someone on an Editor link, or someone who can only read. */
export type FeedAccess = "host" | "editor" | "viewer";

/** What a stage role may do to the listing: only an Editor link edits; Viewer and Commenter read. */
export function feedAccessOf(role: StageRole): FeedAccess {
  if (isHostRole(role)) return "host";
  return canEditStage(role) ? "editor" : "viewer";
}

export function isHostFeed(access: FeedAccess): boolean {
  return access === "host";
}

export function canEditFeed(access: FeedAccess): boolean {
  return access === "host" || access === "editor";
}

export function isFeedReadOnly(access: FeedAccess): boolean {
  return access === "viewer";
}

export const HOST_ONLY_WHY = "Only the host can change this.";
export const READ_ONLY_WHY =
  "This link can read the listing but not change it.";
const ART_WHY = "An edit link can set artwork only as an https address.";
const HOSTING_WHY =
  "Episode hosting address must be an https address with no spaces or special characters.";

/** The settings an Editor link leaves with the host: the show itself and where its files live. */
const HOST_ONLY_KEYS: ReadonlySet<FieldKey> = new Set([
  "show",
  "channel.mediaUrl",
  "channel.feedUrl",
  "channel.podcastGuid",
]);

function ownsKey(key: FieldKey): boolean {
  return key.startsWith("item.") || key.startsWith("channel.");
}

/** Why this link cannot send `edit`, or null. The service refuses the same edits, so this only spares a round trip. */
export function editBlock(access: FeedAccess, edit: FeedEdit): string | null {
  if (isHostFeed(access)) return null;
  if (isFeedReadOnly(access)) return READ_ONLY_WHY;
  if (HOST_ONLY_KEYS.has(edit.key) || !ownsKey(edit.key)) return HOST_ONLY_WHY;
  if (edit.op === "set" && typeof edit.value === "string") {
    const secure = /^https:\/\//i.test(edit.value.trim());
    if (edit.key === "channel.image" && !secure) return ART_WHY;
    if (edit.key === KEY.hosting && !secure && edit.value.trim() !== "")
      return HOSTING_WHY;
  }
  return null;
}

/** Why this link cannot start `fix`, or null. */
export function fixBlock(access: FeedAccess, fix: Fix): string | null {
  if (isHostFeed(access)) return null;
  if (isFeedReadOnly(access)) return READ_ONLY_WHY;
  if (fix.kind === "edit") return editBlock(access, fix.edit);
  if (fix.kind === "input")
    return HOST_ONLY_KEYS.has(fix.key) ? HOST_ONLY_WHY : null;
  return fix.command === "write_feed" || fix.command === "choose_art"
    ? null
    : HOST_ONLY_WHY;
}

/**
 * The view as it will read once the service takes `edit`: a set value shows as pinned by whoever
 * sent it. An unset waits for the service, which alone knows the automatic value.
 */
export function previewEdit(
  view: FeedView,
  edit: FeedEdit,
  by: PinAuthor,
): FeedView {
  if (edit.op !== "set") return view;
  if (typeof edit.value === "string" && edit.value.trim() === "") return view;
  const fact: Fact<FieldValue> = {
    value: edit.value,
    source: { kind: "pinned", by, drifted: false },
  };
  if (edit.key.startsWith("item."))
    return { ...view, item: { ...view.item, [edit.key]: fact } };
  if (edit.key.startsWith("channel."))
    return { ...view, channel: { ...view.channel, [edit.key]: fact } };
  return view;
}

export type WriteLine = {
  status: string;
  action: string | null;
  writing: boolean;
  /** Why Write and Copy feed item wait; undefined when they can run. */
  blockedReason: string | undefined;
};

export type FileLine = FeedView["file"] | WriteRequest;

const FILE_LINE: Record<FileLine, { status: string; action: string | null }> = {
  none: { status: "No feed file yet.", action: "Write feed file" },
  writing: { status: "Writing the feed file.", action: null },
  stale: { status: "Feed file is out of date.", action: "Write" },
  current: { status: "Feed file is up to date.", action: null },
  failed: { status: "Could not write the feed file.", action: "Try again" },
};

export const FILE_LINE_STATE: Record<FileLine, StatusState> = {
  none: "not-yet",
  writing: "running",
  stale: "needs-you",
  current: "done",
  failed: "failed",
};

export function writeLine(view: FeedView, request?: WriteRequest): WriteLine {
  const line = request ?? view.file;
  return {
    ...FILE_LINE[line],
    writing: line === "writing",
    blockedReason: writeBlockedReason(feedBlockers(view)),
  };
}

export type FeedBlocker = {
  id: string;
  label: string;
  hint?: string;
  fix: Fix | null;
};

const SHOW_COMMANDS: ReadonlySet<FeedCommand> = new Set([
  "create_show",
  "link_show",
]);

const capitalise = (text: string) =>
  text.charAt(0).toUpperCase() + text.slice(1);

function showBlocker(view: FeedView, access: FeedAccess): FeedBlocker {
  const hint = !isHostFeed(access)
    ? "The host sets it up"
    : view.show.kind === "none"
      ? "Set it up above"
      : view.show.kind === "choose"
        ? "Choose it above"
        : undefined;
  return {
    id: "show",
    label: "Your show",
    fix: null,
    ...(hint ? { hint } : {}),
  };
}

function blockerOf(
  finding: Finding,
  view: FeedView,
  access: FeedAccess,
): FeedBlocker {
  const fix = finding.fix;
  if (fix?.kind === "command") {
    if (fix.command === "export_episode")
      return {
        id: "command:export_episode",
        label: "An MP3 or M4A export",
        fix,
      };
    if (SHOW_COMMANDS.has(fix.command)) return showBlocker(view, access);
    if (fix.command === "choose_art")
      return { id: "command:choose_art", label: "Show artwork", fix };
  }
  if (finding.key === "show") return showBlocker(view, access);
  if (fix && fix.kind !== "command") {
    const key = fix.kind === "input" ? fix.key : fix.edit.key;
    const field = PIN_FIELDS[key] ?? SHOW_FIELDS[key];
    return {
      id: `key:${key}`,
      label: field ? capitalise(field.label) : finding.message,
      fix,
    };
  }
  return {
    id: `message:${finding.message}`,
    label: finding.message,
    fix: null,
  };
}

export function feedBlockers(
  view: FeedView,
  access: FeedAccess = "host",
): FeedBlocker[] {
  const seen = new Set<string>();
  const out: FeedBlocker[] = [];
  for (const finding of view.findings) {
    if (finding.severity !== "blocker") continue;
    const item = blockerOf(finding, view, access);
    if (seen.has(item.id)) continue;
    seen.add(item.id);
    out.push(item);
  }
  return out;
}

export function writeBlockedReason(
  blockers: readonly FeedBlocker[],
): string | undefined {
  return blockers.length === 0
    ? undefined
    : `${plural(blockers.length, "thing")} needed before you can write the feed file.`;
}

export function fixShownInPlace(fix: Fix, view: FeedView): boolean {
  return (
    fix.kind === "command" &&
    SHOW_COMMANDS.has(fix.command) &&
    view.show.kind !== "ready"
  );
}

export type FeedSummaryKind =
  | "loading"
  | "error"
  | "writing"
  | "write-failed"
  | "no-show"
  | "choose-show"
  | "not-written"
  | "stale"
  | "check"
  | "current";

export type FeedSummary = {
  kind: FeedSummaryKind;
  state: StatusRowState;
  status: string;
  needs: number;
  notes: boolean;
};

export function feedSummary(feed: {
  load: "loading" | "ready" | "error";
  view: FeedView | null;
  request?: WriteRequest;
}): FeedSummary {
  const { view, request } = feed;
  if (!view)
    return feed.load === "error"
      ? {
          kind: "error",
          state: "failed",
          status: "Could not load the listing",
          needs: 0,
          notes: false,
        }
      : {
          kind: "loading",
          state: "queued",
          status: "Loading the listing",
          needs: 0,
          notes: false,
        };
  const needs = feedBlockers(view).length;
  const base = { needs, notes: view.notesHtml !== "" };
  const of = (
    kind: FeedSummaryKind,
    state: StatusRowState,
    status: string,
  ) => ({
    kind,
    state,
    status,
    ...base,
  });
  const needed = `${plural(needs, "thing")} needed before writing`;
  if (request === "writing")
    return of("writing", "running", "Writing the feed file");
  if (request === "failed")
    return of("write-failed", "failed", "Could not write the feed file");
  if (view.show.kind === "none")
    return of(
      "no-show",
      "queued",
      "Optional · name your show once, then it fills in",
    );
  if (view.show.kind === "choose")
    return of(
      "choose-show",
      "queued",
      "Optional · choose which show this episode is in",
    );
  if (view.file === "stale")
    return of(
      "stale",
      "needs-you",
      needs > 0
        ? `Feed file is out of date · ${needed}`
        : "Feed file is out of date",
    );
  if (view.file === "none")
    return of(
      "not-written",
      "queued",
      needs > 0 ? `Optional · ${needed}` : "Ready to write the feed file",
    );
  if (needs > 0)
    return of(
      "check",
      "needs-you",
      `Feed file is up to date · ${needed} again`,
    );
  const state = readiness(view);
  if (state.kind === "check")
    return of("check", "needs-you", readinessTitle(state));
  const worth = view.findings.filter((f) => f.severity === "warn").length;
  return worth > 0
    ? of("current", "done", `Feed file is up to date · ${worth} worth fixing`)
    : of("current", "done", "Feed file is up to date");
}

const DATE = new Intl.DateTimeFormat("en-US", { dateStyle: "medium" });
const UTC_DATE = new Intl.DateTimeFormat("en-US", {
  dateStyle: "medium",
  timeZone: "UTC",
});

const DATE_TIME = new Intl.DateTimeFormat("en-US", {
  year: "numeric",
  month: "short",
  day: "numeric",
  hour: "numeric",
  minute: "2-digit",
  timeZoneName: "short",
});

/**
 * The reader's own day; a date set without a time is that day everywhere. Midnight UTC can be a
 * real time (5 PM in Denver) or a date from before dates were kept as such, so it is shown whole.
 */
export function formatDate(iso: string): string {
  const format = /^\d{4}-\d{2}-\d{2}$/.test(iso)
    ? UTC_DATE
    : iso.endsWith("T00:00:00Z")
      ? DATE_TIME
      : DATE;
  return format.format(new Date(iso));
}

const AUDIO_LABEL: Record<string, string> = {
  "audio/mpeg": "MP3",
  "audio/mp4": "M4A",
  "audio/x-m4a": "M4A",
};

export function audioLabel(mime: string): string {
  return AUDIO_LABEL[mime] ?? mime;
}

export function creditRoleLabel(role: string): string {
  return role === "host" ? "Host" : role === "guest" ? "Guest" : role;
}

/** The avatar hue is a rendering choice, so it comes from the name and never from the wire. */
export function colorIndexOf(name: string): number {
  let hash = 0;
  for (const ch of name) hash = (hash * 31 + ch.charCodeAt(0)) % 8;
  return hash;
}

export type XmlLine = {
  id: number;
  segments: { id: number; text: string; tag: boolean }[];
};

/** The XML split into lines of markup and content. Text inside CDATA is content, so it is never tinted as markup. */
export function xmlLines(xml: string): XmlLine[] {
  let cdata = false;
  return xml.split("\n").map((line, id) => {
    const segments: XmlLine["segments"] = [];
    const push = (text: string, tag: boolean) => {
      if (text !== "") segments.push({ id: segments.length, text, tag });
    };
    for (const part of line.split(/(<!\[CDATA\[|\]\]>)/)) {
      if (part === "<![CDATA[" || part === "]]>") {
        cdata = part === "<![CDATA[";
        push(part, true);
      } else if (cdata) push(part, false);
      else
        for (const piece of part.split(/(<[^>]*>)/))
          push(piece, piece.startsWith("<"));
    }
    return { id, segments };
  });
}
