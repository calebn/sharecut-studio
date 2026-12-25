import type { DawStore, ShellBreakpoint } from "../state/types";
import { pictureOffered } from "../video/editPicturePref";
import { pictureWindowOpen } from "../video/pictureWindow";
import {
  canDirect,
  hasUnreviewed,
  programShown,
} from "../video/videoProgramViewModel";
import type { ContextPredicateId } from "./types";

export type ProgramContext = {
  programVideo: boolean;
  programShown: boolean;
  programStudioOpen: boolean;
  programPictureOffered: boolean;
  programPictureShown: boolean;
  programLivePin: boolean;
  shotSelected: boolean;
  programReviewing: boolean;
  programHasUnreviewed: boolean;
  programCanDirect: boolean;
};

const PROGRAM_PREDICATES = [
  "pictureInEdit",
  "programShown",
  "programKeysActive",
  "programPreviewActive",
  "programLivePin",
  "shotSelected",
  "programReviewing",
  "programHasUnreviewed",
  "programCanDirect",
] as const satisfies readonly ContextPredicateId[];

type ProgramPredicateId = (typeof PROGRAM_PREDICATES)[number];

export function isProgramPredicate(
  when: ContextPredicateId,
): when is ProgramPredicateId {
  return (PROGRAM_PREDICATES as readonly string[]).includes(when);
}

export function programContext(s: DawStore): ProgramContext {
  const session = s.programSession;
  const video = s.project?.video;
  const selected = s.selection?.kind === "shot" ? s.selection.id : null;
  return {
    programVideo: session !== null && video != null,
    programShown: session !== null && programShown(video),
    programStudioOpen: session?.studioOpen ?? false,
    programPictureOffered: pictureOffered(s),
    programPictureShown:
      session !== null &&
      (session.studioOpen || session.editPictureShown || pictureWindowOpen()),
    programLivePin: session?.livePin != null,
    shotSelected:
      session !== null &&
      selected !== null &&
      (video?.shots.some((x) => x.id === selected) ?? false),
    programReviewing:
      session?.reviewShotId != null &&
      (video?.shots.some((x) => x.id === session.reviewShotId) ?? false),
    programHasUnreviewed:
      session !== null && video != null && hasUnreviewed(video),
    programCanDirect: session !== null && video != null && canDirect(video),
  };
}

type Gate = { ok: true } | { ok: false; reason: string };

type ProgramGateContext = ProgramContext & {
  stage: string;
  shellBreakpoint: ShellBreakpoint;
};

function onProgramSurface(ctx: ProgramGateContext): boolean {
  return (
    (ctx.stage === "edit" || ctx.programStudioOpen) &&
    ctx.shellBreakpoint !== "phone"
  );
}

export function evaluateProgramWhen(
  when: ProgramPredicateId,
  ctx: ProgramGateContext,
): Gate {
  if (when === "pictureInEdit") {
    if (!ctx.programVideo) {
      return { ok: false, reason: "This project has no video" };
    }
    return ctx.stage === "edit" && ctx.programPictureOffered
      ? { ok: true }
      : {
          ok: false,
          reason: "The picture needs a camera, and Edit in a wider window",
        };
  }
  if (!ctx.programShown) {
    return { ok: false, reason: "This project has no Program to switch" };
  }
  switch (when) {
    case "programShown":
      return { ok: true };
    case "programKeysActive":
      return onProgramSurface(ctx)
        ? { ok: true }
        : {
            ok: false,
            reason: "Open Edit or the Video studio to switch cameras",
          };
    case "programPreviewActive":
      return onProgramSurface(ctx) && ctx.programPictureShown
        ? { ok: true }
        : { ok: false, reason: "Show the picture to preview a camera" };
    case "shotSelected":
      return ctx.shotSelected
        ? { ok: true }
        : { ok: false, reason: "Select a shot first" };
    case "programReviewing":
      return ctx.programReviewing && onProgramSurface(ctx)
        ? { ok: true }
        : { ok: false, reason: "Not reviewing switches" };
    case "programHasUnreviewed":
      return ctx.programHasUnreviewed
        ? { ok: true }
        : { ok: false, reason: "Every switch is reviewed" };
    case "programCanDirect":
      return ctx.programCanDirect
        ? { ok: true }
        : {
            ok: false,
            reason:
              "Direct the show needs two synced cameras and the director off",
          };
    case "programLivePin":
      return ctx.programLivePin
        ? { ok: true }
        : { ok: false, reason: "No live switch is running" };
  }
}
