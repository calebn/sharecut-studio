import { useEffect, useRef } from "react";
import { useDawStore } from "../state/dawStore";
import { useDaw } from "../state/useDaw";
import type { AgentReviewMode } from "../types/project";
import { agentReviewToast } from "./agentReview";

let sentHere: { path: string; mode: AgentReviewMode } | null = null;

export function markAgentReviewSentHere(path: string, mode: AgentReviewMode) {
  sentHere = { path, mode };
}

export function clearAgentReviewSentHere() {
  sentHere = null;
}

function takeSentHere(path: string, mode: AgentReviewMode): boolean {
  const mine = sentHere?.path === path && sentHere.mode === mode;
  if (mine) sentHere = null;
  return mine;
}

export function useAgentReviewNotice() {
  const projectPath = useDaw((s) => s.projectPath);
  const mode = useDaw((s) => s.project?.meta.agent_review);
  const changed = useDaw((s) => s.project?.meta.agent_review_changed);
  const seen = useRef<{ path: string; mode: AgentReviewMode } | null>(null);
  useEffect(() => {
    const before = seen.current;
    seen.current = mode === undefined ? null : { path: projectPath, mode };
    if (mode === undefined) return;
    const mine = takeSentHere(projectPath, mode);
    if (before === null || before.path !== projectPath) return;
    if (before.mode === mode || mine) return;
    useDawStore.getState().announceStatus(agentReviewToast(mode, changed));
  }, [projectPath, mode, changed]);
}
