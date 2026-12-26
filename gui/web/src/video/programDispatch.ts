import { useDawStore } from "../state/dawStore";
import type { ExecuteResult } from "../types/executeResult";
import type { ProgramView } from "../types/project.generated";
import { formatTimeShort } from "../utils/time";
import { toastCopy } from "../utils/toastCatalog";
import { cameraNameOf } from "./programBarCopy";
import type { ProgramCommand, ProgramReply } from "./programCommands";
import { replyNotice } from "./programEpisodeState";
import { sendProgram } from "./programSend";
import type { ProgramOpResult } from "./programSessionOps";

function cameraLabel(
  view: Pick<ProgramView, "cameras"> | null | undefined,
  id: string,
  grid: number,
): string {
  if (grid > 1) return `a ${String(grid)}-up grid`;
  return cameraNameOf(view ?? { cameras: [] }, id);
}

function announceReply(
  command: ProgramCommand,
  reply: ProgramReply,
  done?: ProgramOpResult["done"],
  kind?: ProgramOpResult["kind"],
): void {
  const live = useDawStore.getState();
  if (done !== undefined && reply.changed && reply.stillLocked.length === 0) {
    live.announceStatus(typeof done === "function" ? done(reply) : done, {
      undo: reply.historyHead,
      ...(kind ? { kind } : {}),
    });
    return;
  }
  if (reply.changed && reply.stillLocked.length === 0) {
    if (command.kind === "pin") {
      const { cam, also, end } = command.payload;
      const [from, to] = reply.shotSpan ?? [command.payload.start, end];
      live.announceStatus(
        toastCopy(
          "program.switched",
          cameraLabel(live.project?.video, cam, (also?.length ?? 0) + 1),
          formatTimeShort(from),
          end == null || to == null ? null : formatTimeShort(to),
        ),
        { undo: reply.historyHead },
      );
      return;
    }
    if (command.kind === "angle") {
      const { cam, also } = command.payload;
      live.announceStatus(
        toastCopy(
          "program.reangled",
          cameraLabel(live.project?.video, cam, (also?.length ?? 0) + 1),
        ),
        { undo: reply.historyHead },
      );
      return;
    }
  }
  const notice = replyNotice(command, reply);
  if (notice !== null) live.announceStatus(notice, { undo: reply.historyHead });
}

export async function dispatchProgram(
  result: ProgramOpResult | null,
): Promise<ExecuteResult> {
  if (result === null) return { status: "ok" };
  const live = useDawStore.getState();
  if (result.notice !== null) {
    live.announceStatus(result.notice, { toast: false });
    if (result.send === null) {
      return { status: "disabled", reason: result.notice, told: true };
    }
  }
  if (result.send === null) return { status: "ok" };
  const outcome = await sendProgram(result.path, result.send);
  if (outcome.status === "refused") {
    if (!outcome.told) {
      useDawStore.getState().announceStatus(outcome.message, { tone: "error" });
    }
    return { status: "disabled", reason: outcome.message, told: true };
  }
  if (outcome.status === "sent")
    announceReply(result.send, outcome.reply, result.done, result.kind);
  return { status: "ok" };
}
