import { describe, expect, it } from "vitest";
import { ROOM_UNDO, roomUndoCopy } from "./shareUndo";

describe("roomUndoCopy", () => {
  it("keeps today's copy when every link can come back", () => {
    expect(roomUndoCopy(0)).toEqual(ROOM_UNDO);
    expect(ROOM_UNDO).toEqual({
      ended: "Room ended.",
      restored: "Room restored.",
    });
  });

  it("names one link that Undo cannot restore", () => {
    expect(roomUndoCopy(1)).toEqual({
      ended: "Room ended. 1 link can't be restored by Undo.",
      restored: "Room restored. 1 link stays ended; send a new invite.",
    });
  });

  it("pluralizes for several links", () => {
    expect(roomUndoCopy(3)).toEqual({
      ended: "Room ended. 3 links can't be restored by Undo.",
      restored: "Room restored. 3 links stay ended; send new invites.",
    });
  });
});
