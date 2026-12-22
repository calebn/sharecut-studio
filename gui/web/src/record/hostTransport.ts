import { loadHostRecordState, postHostRecordCommand } from "../api";
import { publishDesktopCloseGuard } from "../desktop/useDesktopCloseGuard";
import { useDawStore } from "../state/dawStore";
import { prepareHostKeeperStorage } from "./hostKeeperStorage";
import { hostRecordsMic } from "./hostRecording";
import { useRecordHostStore } from "./hostStore";
import { isWaitingStart, TAKE_CHANGED_REASON } from "./startRefusals";

const EXPECTED: Record<string, string> = {
  Start: "recording",
  Pause: "paused",
  Resume: "recording",
  Stop: "stopped",
};

let transportEpoch = 0;

/** The server's definite refusal of a Start whose `expected_take_index` was stale. */
function isSupersededStart(err: unknown): boolean {
  return err instanceof Error && err.message.includes("start superseded");
}

async function storeCurrentRoom(path: string): Promise<boolean> {
  const current = await loadHostRecordState(path).catch(() => null);
  if (!current || useDawStore.getState().projectPath !== path) {
    return false;
  }
  useRecordHostStore.getState().setSnapshot(current);
  return current.state === "recording";
}

export async function submitHostRecordTransport(
  commandType: string,
  payload: Record<string, unknown> = {},
): Promise<void> {
  const path = useDawStore.getState().projectPath;
  if (!path) {
    return;
  }
  if (
    commandType === "RoomToneCountdown" ||
    commandType === "PreRoll" ||
    commandType === "SetPreRoll" ||
    commandType === "SetTarget" ||
    commandType === "SetGuestsSeeNotes" ||
    commandType === "Consent"
  ) {
    try {
      useRecordHostStore
        .getState()
        .setSnapshot(await postHostRecordCommand(path, commandType, payload));
    } catch (err) {
      if (commandType === "PreRoll" && isWaitingStart(err)) {
        await storeCurrentRoom(path);
      }
      throw err;
    }
    return;
  }
  const token = ++transportEpoch;
  if (commandType === "Start") {
    if (hostRecordsMic(useRecordHostStore.getState().snapshot)) {
      await prepareHostKeeperStorage();
    }
    if (token !== transportEpoch) {
      return;
    }
    // The server can enter REC before the HTTP response updates the snapshot.
    // Publish after local storage is ready and before Start reaches the server.
    publishDesktopCloseGuard(true, "host");
    useRecordHostStore.getState().beginStart();
  }
  let outcomeVerified = false;
  try {
    const snap = await postHostRecordCommand(path, commandType, payload);
    if (token !== transportEpoch) {
      return;
    }
    useRecordHostStore.getState().setSnapshot(snap);
    outcomeVerified = true;
  } catch (err) {
    if (token !== transportEpoch) {
      return;
    }
    if (commandType === "Start" && isWaitingStart(err)) {
      outcomeVerified = true;
      await storeCurrentRoom(path);
      throw err;
    }
    if (commandType === "Start" && isSupersededStart(err)) {
      // The server answered: another surface changed the take first. The risk is over.
      outcomeVerified = true;
      if (await storeCurrentRoom(path)) {
        return;
      }
      throw new Error(TAKE_CHANGED_REASON);
    }
    const current = await loadHostRecordState(path);
    if (token !== transportEpoch) {
      return;
    }
    if (current && current.state === EXPECTED[commandType]) {
      useRecordHostStore.getState().setSnapshot(current);
      outcomeVerified = true;
      return;
    }
    // A safe-looking read can race ahead of an uncertain Start mutation.
    // Only a completed command or its expected state can clear the guard.
    throw err;
  } finally {
    if (token === transportEpoch) {
      useRecordHostStore.getState().finishStartRisk(outcomeVerified);
    }
  }
}
