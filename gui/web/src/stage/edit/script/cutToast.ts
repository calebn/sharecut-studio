import {
  type CutToast,
  registerCutToastBuilder,
  registerSelectedWords,
} from "../../../commands/cutToastHost";
import { findMatches } from "../../../stages/edit/findMatches";
import type { RecordingName } from "../../../state/afterCutSlice";
import { useDawStore } from "../../../state/dawStore";
import type { ToastAction } from "../../../state/types";
import { formatSeconds } from "../../../system/seconds";
import type {
  ExactRangeTarget,
  ProjectView,
  Selection,
} from "../../../types/project";
import { errorMessage } from "../../../utils/apiError";
import { closeSpaces } from "../../../utils/wordSpacing";
import { cutHits } from "./cutHits";
import { type ScriptHostModel, scriptModelFor } from "./scriptHostModel";
import { wordKey } from "./scriptModel";

const CUT_ALL_MAX_HITS = 64;
const WORDS_MAX = 24;

type TranscriptRange = Extract<Selection, { kind: "transcriptRange" }>;

/** Words that were joined with a space each (as Find reads them), short enough for a toast. */
export function shortWords(words: string): string {
  const shown = closeSpaces(words);
  return shown.length <= WORDS_MAX
    ? shown
    : `${shown.slice(0, WORDS_MAX - 1)}…`;
}

export function recordingNameOf(
  { model, texts }: ScriptHostModel,
  index: number,
): RecordingName {
  const ref = model.refs[index];
  return JSON.stringify([
    ref?.trackId,
    ref?.sourceId,
    model.starts[index],
    texts[index],
  ]);
}

function cuttableHits(
  host: ScriptHostModel,
  words: string,
  cutNames: ReadonlySet<string>,
) {
  const { model, cutAway } = host;
  return findMatches(model.turns, words, false).filter(
    (hit) =>
      !hit.indices.some((index) => {
        const ref = model.refs[index];
        if (!ref) return false;
        return (
          cutNames.has(recordingNameOf(host, index)) ||
          cutAway.has(wordKey(ref))
        );
      }),
  );
}

export function navigableHits(
  host: ScriptHostModel,
  words: string,
  cutNames: ReadonlySet<string>,
) {
  const { refs } = host.model;
  return cuttableHits(host, words, cutNames).filter((hit) =>
    hit.indices.every((index) => refs[index]?.wordIndex != null),
  );
}

function cutAllAction(
  words: string,
  epoch: number,
  cutNames: ReadonlySet<string>,
): ToastAction {
  let running = false;
  const action: ToastAction = {
    label: "Cut all",
    run: async () => {
      if (running) return;
      running = true;
      const shown = useDawStore.getState().feedbackToast;
      const undo = shown?.action === action ? shown.undo : null;
      try {
        const live = useDawStore.getState();
        if (!live.project || live.projectEpoch !== epoch)
          throw new Error("Open the project again to cut these.");
        const hostModel = scriptModelFor(live.project);
        const hits = cuttableHits(hostModel, words, cutNames);
        if (hits.length === 0) throw new Error("No more matches to cut.");
        await cutHits(hostModel.model, hits);
      } catch (error) {
        useDawStore
          .getState()
          .announceStatus(errorMessage(error), { tone: "error", undo });
      } finally {
        running = false;
      }
    },
  };
  return action;
}

function selectedWords(
  host: ScriptHostModel,
  selection: TranscriptRange,
): { words: string; keys: string[]; names: string[] } | null {
  const { model, texts } = host;
  const keys: string[] = [];
  const names: string[] = [];
  const parts: string[] = [];
  for (let at = selection.startWordIndex; at <= selection.endWordIndex; at++) {
    const ref = {
      trackId: selection.trackId,
      sourceId: selection.sourceId ?? null,
      wordIndex: at,
    };
    const index = model.indexOf(ref);
    if (index === undefined) continue;
    keys.push(wordKey(ref));
    names.push(recordingNameOf(host, index));
    const text = texts[index];
    if (text !== undefined) parts.push(text);
  }
  const words = parts.join(" ");
  return words === "" ? null : { words, keys, names };
}

function buildCutToast(
  project: ProjectView,
  selection: TranscriptRange,
  target: ExactRangeTarget,
  epoch: number,
): CutToast | null {
  const hostModel = scriptModelFor(project);
  const picked = selectedWords(hostModel, selection);
  if (picked === null) return null;
  const words = picked.words;
  const cutNames = new Set<string>(picked.names);
  const previous = useDawStore.getState().afterCut;
  const undone = project.history?.can_redo;
  const base = project.history?.head_id ?? null;
  if (
    previous &&
    previous.epoch === epoch &&
    (base === previous.head || (base === previous.baseHead && !undone))
  )
    for (const name of previous.cutNames) cutNames.add(name);
  const seconds = target.intervals.reduce(
    (sum, span) => sum + span.end - span.start,
    0,
  );
  const more = navigableHits(hostModel, words, cutNames).length;
  const head = `Cut "${shortWords(words)}" · ${formatSeconds(seconds)}`;
  if (more === 0) return { message: head };
  return {
    message: `${head} · ${more} more like it`,
    follow: { words, cutNames: [...cutNames] },
    action:
      more <= CUT_ALL_MAX_HITS
        ? cutAllAction(words, epoch, cutNames)
        : undefined,
  };
}

export function registerCutToast(): void {
  registerCutToastBuilder(buildCutToast);
  registerSelectedWords((project, selection) => {
    const picked = selectedWords(scriptModelFor(project), selection);
    return picked
      ? { text: shortWords(picked.words), keys: picked.keys }
      : null;
  });
}
