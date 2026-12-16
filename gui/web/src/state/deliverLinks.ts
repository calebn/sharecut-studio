import {
  OUTPUT_IDS,
  type OutputId,
  type StageId,
  type StageRole,
} from "../types/stage";
import { canEditStage, isHostRole } from "../utils/can";
import { stagesForRole } from "./stageRoutes";

type ChapterTarget = Readonly<{ id: string; at: number; title: string }>;

export type ParsedDeliverTarget = {
  output: OutputId | null;
  item: string | null;
};

export type ResolvedDeliverDeepLink =
  | { kind: "redirect"; stage: StageId }
  | { kind: "deliver"; output: OutputId | null; item: string | null };

const EDITOR_OUTPUTS: readonly OutputId[] = ["episode", "chapters", "feed"];
const EMPTY_OUTPUTS: readonly OutputId[] = [];

/** Outputs visible on Deliver for each role; Viewer/Commenter have none. */
export function deliverVisibleOutputs(role: StageRole): readonly OutputId[] {
  if (isHostRole(role)) return OUTPUT_IDS;
  if (canEditStage(role)) return EDITOR_OUTPUTS;
  return EMPTY_OUTPUTS;
}

function decodeSegment(raw: string): string {
  try {
    return decodeURIComponent(raw);
  } catch {
    return raw;
  }
}

/**
 * Parse a `deliver/<output>[/<item>]` or `<output>[/<item>]` deep-link string.
 * Unknown output names return `output: null` so callers fall back without error.
 */
export function parseDeliverTarget(raw: string): ParsedDeliverTarget {
  const cleaned = raw.trim().replace(/^[#/]+/, "");
  if (!cleaned) return { output: null, item: null };
  const withoutPrefix = cleaned.startsWith("deliver/")
    ? cleaned.slice("deliver/".length)
    : cleaned === "deliver"
      ? ""
      : cleaned;
  if (!withoutPrefix) return { output: null, item: null };
  const slash = withoutPrefix.indexOf("/");
  const head = slash === -1 ? withoutPrefix : withoutPrefix.slice(0, slash);
  const rest = slash === -1 ? "" : withoutPrefix.slice(slash + 1);
  if (!(OUTPUT_IDS as readonly string[]).includes(head)) {
    return { output: null, item: null };
  }
  const item = rest.length > 0 ? decodeSegment(rest) : null;
  return { output: head as OutputId, item };
}

/**
 * Resolve a deep-link target for the active role: non-Deliver roles land on
 * their default stage; hidden or unknown outputs fall back to Deliver memory.
 */
export function resolveDeliverDeepLink(
  target: string,
  role: StageRole,
): ResolvedDeliverDeepLink {
  const allowed = stagesForRole(role);
  if (!allowed.includes("deliver")) {
    return { kind: "redirect", stage: allowed[0] ?? "review" };
  }
  const parsed = parseDeliverTarget(target);
  const visible = deliverVisibleOutputs(role);
  if (!parsed.output || !visible.includes(parsed.output)) {
    return { kind: "deliver", output: null, item: null };
  }
  return { kind: "deliver", output: parsed.output, item: parsed.item };
}

/** Build a stable chapter item identifier shared between Edit Inspector and Deliver. */
export function chapterTargetId(at: number, title: string): string {
  return `${at}:${title}`;
}

/** Match a chapter item deep-link id (`ch-N`, `<at>:<title>`, or `<title>`). */
export function findChapterByTarget<T extends ChapterTarget>(
  chapters: readonly T[],
  item: string,
): T | null {
  const byId = chapters.find((chapter) => chapter.id === item);
  if (byId) return byId;
  const byKey = chapters.find(
    (chapter) => chapterTargetId(chapter.at, chapter.title) === item,
  );
  if (byKey) return byKey;
  const colon = item.indexOf(":");
  if (colon > 0) {
    const parsedTime = Number(item.slice(0, colon));
    const parsedTitle = item.slice(colon + 1);
    if (Number.isFinite(parsedTime)) {
      const byTimeTitle = chapters.find(
        (chapter) =>
          Math.abs(chapter.at - parsedTime) < 1e-6 &&
          chapter.title === parsedTitle,
      );
      if (byTimeTitle) return byTimeTitle;
    }
  }
  return chapters.find((chapter) => chapter.title === item) ?? null;
}
