import type {
  AgentReviewChanged,
  AgentReviewMode,
  PendingEditView,
} from "../types/project";
import { agentSlugOf } from "../utils/agentDisplayName";

export const AGENT_REVIEW_LABEL =
  "Let AI assistants apply edits without asking";
const AGENT_REVIEW_ON =
  "Edits from connected assistants take effect right away and show who made them. You can undo them in History. Anything already waiting in the Review Queue stays there until you decide it.";
const AGENT_REVIEW_OFF =
  "Most edits from connected assistants wait in the Review Queue until you approve them.";
export const AGENT_REVIEW_ALWAYS =
  "Assistants can still ask for your review, and they can't approve, reject or undo edits you or a guest made in the Review Queue or History.";

export const AGENT_REVIEW_QUEUED =
  "Not saved yet: ShareCut sends the change when it reconnects. Until then the switch shows the saved setting.";

const SURFACE_PHRASE: Record<AgentReviewChanged["surface"], string> = {
  studio: "from Studio or another app",
  cli: "from the command line",
  file: "outside ShareCut",
  unknown: "outside ShareCut",
};

export function agentReviewStateCopy(mode: AgentReviewMode): string {
  return mode === "off" ? AGENT_REVIEW_ON : AGENT_REVIEW_OFF;
}

export function waitingAssistantEdits(
  edits: readonly PendingEditView[],
): PendingEditView[] {
  return edits.filter(
    (edit) => !edit.applied && agentSlugOf(edit.author) !== null,
  );
}

export function waitingCountText(count: number): string {
  return count === 1
    ? "1 edit from an assistant is waiting for your review."
    : `${count} edits from assistants are waiting for your review.`;
}

function whenText(at: Date, now: Date): string {
  const time = at.toLocaleTimeString(undefined, {
    hour: "numeric",
    minute: "2-digit",
  });
  return at.toDateString() === now.toDateString()
    ? time
    : `${at.toLocaleDateString(undefined, { month: "short", day: "numeric" })}, ${time}`;
}

export function lastChangedLine(
  changed: AgentReviewChanged,
  now: Date = new Date(),
): string {
  const where = SURFACE_PHRASE[changed.surface] ?? SURFACE_PHRASE.unknown;
  const at = changed.at === null ? null : new Date(changed.at);
  const when =
    at === null || Number.isNaN(at.getTime()) ? "" : `, ${whenText(at, now)}`;
  return `Last changed ${where}${when}.`;
}

export function agentReviewToast(
  mode: AgentReviewMode,
  changed: AgentReviewChanged | undefined,
): string {
  const state =
    mode === "off"
      ? "AI assistants can now apply edits without asking."
      : "AI assistants now wait for your review again.";
  const where =
    changed === undefined
      ? ""
      : changed.surface === "cli"
        ? " Changed from the command line."
        : changed.surface === "studio"
          ? " Changed from Studio or another app."
          : " Changed outside ShareCut.";
  return `${state}${where}`;
}
