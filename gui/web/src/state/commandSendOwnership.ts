import { isShareProjectKey } from "../shareMode";

type HostActivity =
  | { kind: "sending"; count: number }
  | { kind: "moving"; unconfirmed?: boolean };

const hostActivity = new Map<string, HostActivity>();
export const MOVE_IN_PROGRESS =
  "This episode is moving. Try the edit again after it opens.";
export const MOVE_WAIT_FOR_EDITS =
  "Some edits are still waiting to be saved. Wait for them to send, or restart the app if they stay stuck, then move the episode.";

export const MOVE_UNCONFIRMED_BLOCK =
  "Studio couldn't confirm the move. Reload to check where the episode is, then try the edit again.";

function movingRefusal(current: { unconfirmed?: boolean }): string {
  return current.unconfirmed ? MOVE_UNCONFIRMED_BLOCK : MOVE_IN_PROGRESS;
}

export class MoveOutcomeUnknown extends Error {
  constructor(cause: unknown) {
    super("The move may have finished.", { cause });
  }
}

export function supportsCommandSendOwnership(): boolean {
  return typeof navigator !== "undefined" && navigator.locks !== undefined;
}

function withMoveLock<T>(
  projectPath: string,
  mode: LockMode,
  refusal: string,
  action: () => Promise<T>,
): Promise<T> {
  if (!supportsCommandSendOwnership()) return action();
  return navigator.locks.request(
    `sharecut:project-move:${projectPath}`,
    { mode, ifAvailable: true },
    (lock) => {
      if (!lock) throw new Error(refusal);
      return action();
    },
  );
}

async function withHostSend<T>(
  projectPath: string,
  action: () => Promise<T>,
): Promise<T> {
  const current = hostActivity.get(projectPath);
  if (current?.kind === "moving") throw new Error(movingRefusal(current));
  const sending = current ?? { kind: "sending", count: 0 };
  sending.count++;
  hostActivity.set(projectPath, sending);
  try {
    return await withMoveLock(projectPath, "shared", MOVE_IN_PROGRESS, action);
  } finally {
    if (--sending.count === 0) hostActivity.delete(projectPath);
  }
}

export function isHostMoveFenced(projectPath: string): boolean {
  return hostActivity.get(projectPath)?.kind === "moving";
}

/** Keep the old path fenced in this tab after a confirmed move until reload. */
export async function withHostMove(
  projectPath: string,
  move: () => Promise<string>,
): Promise<string> {
  const current = hostActivity.get(projectPath);
  if (current?.kind === "moving") throw new Error(movingRefusal(current));
  if (current) throw new Error(MOVE_WAIT_FOR_EDITS);
  hostActivity.set(projectPath, { kind: "moving" });
  try {
    return await withMoveLock(
      projectPath,
      "exclusive",
      MOVE_WAIT_FOR_EDITS,
      move,
    );
  } catch (error) {
    if (error instanceof MoveOutcomeUnknown) {
      hostActivity.set(projectPath, { kind: "moving", unconfirmed: true });
    } else {
      hostActivity.delete(projectPath);
    }
    throw error;
  }
}

export function withCommandSendOwnership<T>(
  projectPath: string,
  mode: LockMode,
  action: () => Promise<T>,
): Promise<T> {
  const send = () => requestCommandSendOwnership(projectPath, mode, action);
  return isShareProjectKey(projectPath)
    ? send()
    : withHostSend(projectPath, send);
}

function requestCommandSendOwnership<T>(
  projectPath: string,
  mode: LockMode,
  action: () => Promise<T>,
): Promise<T> {
  if (!supportsCommandSendOwnership()) {
    if (mode === "exclusive") {
      return Promise.reject(
        new Error(
          "Undo and Redo are unavailable in this browser. Open the project in a supported browser.",
        ),
      );
    }
    return action();
  }
  return navigator.locks.request(
    `sharecut:command-send:${projectPath}`,
    { mode },
    action,
  );
}
