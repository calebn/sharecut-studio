import {
  type AfterCutPick,
  registerAfterCutNavigator,
} from "../../../commands/afterCutHost";
import type { AfterCut, AfterCutDirection } from "../../../state/afterCutSlice";
import type { ProjectView } from "../../../types/project";
import { navigableHits, recordingNameOf, shortWords } from "./cutToast";
import { scriptModelFor } from "./scriptHostModel";

type Stop = Pick<AfterCutPick, "selection" | "at"> & {
  sec: number;
};

/** Float slack between the cut's start and the word the ripple moved there. */
const JOIN_SLACK_SEC = 1e-3;

/** The other matches, in script order. */
function stopsOf(project: ProjectView, afterCut: AfterCut): Stop[] {
  const host = scriptModelFor(project);
  const { refs, seekSecOf } = host.model;
  const stops: Stop[] = [];
  for (const hit of navigableHits(
    host,
    afterCut.words,
    new Set(afterCut.cutNames),
  )) {
    const firstIndex = hit.indices[0];
    const lastIndex = hit.indices.at(-1);
    if (firstIndex === undefined || lastIndex === undefined) continue;
    const first = refs[firstIndex];
    const last = refs[lastIndex];
    if (first?.wordIndex == null || last?.wordIndex == null) continue;
    stops.push({
      sec: seekSecOf(firstIndex) ?? Number.NEGATIVE_INFINITY,
      at: recordingNameOf(host, firstIndex),
      selection: {
        kind: "transcriptRange",
        trackId: first.trackId,
        sourceId: first.sourceId ?? null,
        startWordIndex: first.wordIndex,
        endWordIndex: last.wordIndex,
      },
    });
  }
  return stops;
}

function pickAfterCut(
  project: ProjectView,
  afterCut: AfterCut,
  direction: AfterCutDirection,
): AfterCutPick | null {
  const stops = stopsOf(project, afterCut);
  if (stops.length === 0) return null;
  const here = stops.findIndex((stop) => stop.at === afterCut.at);
  const edge = afterCut.from - JOIN_SLACK_SEC;
  const found =
    direction === "next"
      ? stops.find((stop, i) => (here < 0 ? stop.sec >= edge : i > here))
      : stops.findLast((stop, i) => (here < 0 ? stop.sec < edge : i < here));
  const target =
    found ?? (direction === "next" ? stops[0] : stops[stops.length - 1]);
  if (!target) return null;
  const reversed =
    afterCut.direction !== null && afterCut.direction !== direction;
  const startedAt = reversed ? afterCut.at : afterCut.startedAt;
  if (startedAt === target.at) return null;
  return {
    selection: target.selection,
    at: target.at,
    startedAt: startedAt ?? target.at,
    words: shortWords(afterCut.words),
    ordinal: stops.indexOf(target) + 1,
    total: stops.length,
  };
}

export function registerAfterCutNav(): void {
  registerAfterCutNavigator(pickAfterCut);
}
