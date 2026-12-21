import type { DawStore, ShellBreakpoint } from "../state/types";
import { programShown } from "../video/videoProgramViewModel";
import type { ContextPredicateId } from "./types";

export type ProgramContext = {
  programVideo: boolean;
  programShown: boolean;
  programStudioOpen: boolean;
  programLivePin: boolean;
  shotSelected: boolean;
};

export const PROGRAM_PREDICATES = [
  "programShown",
  "programKeysActive",
  "programLivePin",
  "shotSelected",
] as const satisfies readonly ContextPredicateId[];

export type ProgramPredicateId = (typeof PROGRAM_PREDICATES)[number];

export function isProgramPredicate(
  when: ContextPredicateId,
): when is ProgramPredicateId {
  return (PROGRAM_PREDICATES as readonly string[]).includes(when);
}

export function programContext(s: DawStore): ProgramContext {
  const session = s.programSession;
  const video = s.project?.video;
  return {
    programVideo: session !== null && video != null,
    programShown: session !== null && programShown(video),
    programStudioOpen: session?.studioOpen ?? false,
    programLivePin: session?.livePin != null,
    shotSelected: session !== null && s.selection?.kind === "shot",
  };
}

type Gate = { ok: true } | { ok: false; reason: string };

export function evaluateProgramWhen(
  when: ProgramPredicateId,
  ctx: ProgramContext & {
    stage: string;
    shellBreakpoint: ShellBreakpoint;
  },
): Gate {
  if (!ctx.programShown) {
    return { ok: false, reason: "This project has no Program to switch" };
  }
  switch (when) {
    case "programShown":
      return { ok: true };
    case "programKeysActive":
      return (ctx.stage === "edit" || ctx.programStudioOpen) &&
        ctx.shellBreakpoint !== "phone"
        ? { ok: true }
        : {
            ok: false,
            reason: "Open Edit or the Video studio to switch cameras",
          };
    case "shotSelected":
      return ctx.shotSelected
        ? { ok: true }
        : { ok: false, reason: "Select a shot first" };
    case "programLivePin":
      return ctx.programLivePin
        ? { ok: true }
        : { ok: false, reason: "No live switch is running" };
  }
}
