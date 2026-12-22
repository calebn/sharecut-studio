import { beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../state/dawStore";
import { emptyProgramSession } from "../state/programSessionSlice";
import { programShot } from "../test/programFixtures";
import { type ProgramReply, sendProgramCommand } from "./programCommands";
import { reviewCommand } from "./programEpisodeState";
import { sendProgram } from "./programSend";

vi.mock("./programCommands", () => ({ sendProgramCommand: vi.fn() }));

const PATH = "/episodes/ep/episode.sharecut";
const REPLY: ProgramReply = {
  changed: true,
  switchCount: 2,
  summary: "",
  stillLocked: [],
  queued: false,
  shotId: null,
  historyHead: null,
};
const SHOTS = [
  programShot("a", 0, 5, "cam-1"),
  programShot("b", 5, 9, "cam-1"),
];

const inFlight = () => useDawStore.getState().programSession?.inFlightShotIds;

function review(id: string) {
  const command = reviewCommand(SHOTS, [id]);
  if (command === null) throw new Error("nothing to review");
  return sendProgram(PATH, command);
}

describe("sendProgram", () => {
  beforeEach(() => {
    useDawStore.setState({ programSession: emptyProgramSession(PATH) });
  });

  it("holds each shot until its own reply, whichever comes first", async () => {
    const replies: ((reply: ProgramReply) => void)[] = [];
    vi.mocked(sendProgramCommand).mockImplementation(
      () => new Promise((resolve) => replies.push(resolve)),
    );
    const first = review("a");
    const second = review("b");
    const again = review("a");
    expect(inFlight()).toEqual(["a", "b", "a"]);
    replies[0]?.(REPLY);
    await first;
    expect(inFlight()).toEqual(["b", "a"]);
    replies[2]?.(REPLY);
    await again;
    expect(inFlight()).toEqual(["b"]);
    replies[1]?.(REPLY);
    await second;
    expect(inFlight()).toEqual([]);
  });

  it("lets go of the shot when the host refuses", async () => {
    vi.mocked(sendProgramCommand).mockRejectedValue(new Error("offline"));
    expect(await review("a")).toMatchObject({ status: "refused" });
    expect(inFlight()).toEqual([]);
  });
});
