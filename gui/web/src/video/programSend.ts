import { useDawStore } from "../state/dawStore";
import { NO_SHOT_IN_FLIGHT } from "../state/programSessionSlice";
import { ApiError, errorMessage } from "../utils/apiError";
import { PROGRAM_REFUSAL_COPY, toastCopy } from "../utils/toastCatalog";
import {
  type ProgramCommand,
  type ProgramReply,
  sendProgramCommand,
} from "./programCommands";

const SEND_FAILED = "Couldn't update the Program. Try again.";

type ProgramOutcome =
  | { readonly status: "sent"; readonly reply: ProgramReply }
  | { readonly status: "queued" }
  | {
      readonly status: "refused";
      readonly message: string;
      readonly code: string | null;
      readonly told: boolean;
    };

function shotIdOf(command: ProgramCommand): string | null {
  switch (command.kind) {
    case "angle":
      return command.payload.shot_id;
    case "unpin":
    case "review": {
      const ids = "shot_ids" in command.payload ? command.payload.shot_ids : [];
      return ids?.length === 1 ? (ids[0] ?? null) : null;
    }
    default:
      return null;
  }
}

function updateInFlight(
  path: string,
  next: (ids: readonly string[]) => readonly string[],
): void {
  const { programSession, patchProgramSession } = useDawStore.getState();
  if (programSession?.hostPath === path) {
    patchProgramSession({
      inFlightShotIds: next(programSession.inFlightShotIds),
    });
  }
}

export async function sendProgram(
  path: string,
  command: ProgramCommand,
): Promise<ProgramOutcome> {
  const mine = shotIdOf(command) ?? NO_SHOT_IN_FLIGHT;
  updateInFlight(path, (ids) => [...ids, mine]);
  try {
    const reply = await sendProgramCommand(path, command);
    if (reply.queued) {
      useDawStore.getState().announceStatus(toastCopy("program.queued"));
      return { status: "queued" };
    }
    return { status: "sent", reply };
  } catch (err) {
    const code = err instanceof ApiError ? err.code : null;
    const copy = code === null ? undefined : PROGRAM_REFUSAL_COPY[code];
    if (copy !== undefined) {
      const live = useDawStore.getState();
      live.announceStatus(copy, { tone: "error" });
      const { selection } = live;
      if (
        code === "shot_not_found" &&
        selection?.kind === "shot" &&
        selection.id === shotIdOf(command)
      ) {
        live.setSelection(null, null);
      }
    }
    return {
      status: "refused",
      message: copy ?? errorMessage(err, SEND_FAILED),
      code,
      told: copy !== undefined,
    };
  } finally {
    updateInFlight(path, (ids) =>
      ids.filter((_, index) => index !== ids.indexOf(mine)),
    );
  }
}
