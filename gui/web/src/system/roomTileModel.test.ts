import { describe, expect, it } from "vitest";
import {
  type RoomTileProps,
  roomTileLabel,
  roomTileStatus,
} from "./roomTileModel";

const live = (rest: Partial<Extract<RoomTileProps, { presence: "live" }>>) =>
  ({
    presence: "live",
    person: { name: "Ava", colorIndex: 1 },
    ...rest,
  }) as RoomTileProps;

describe("roomTileLabel for a take that was not recorded", () => {
  it("says so on the own tile, even through a lost connection", () => {
    expect(roomTileLabel(live({ you: true, saving: "not-recorded" }))).toBe(
      "Ava, you, Not recorded",
    );
    expect(
      roomTileStatus(live({ saving: "not-recorded", connection: "lost" })),
    ).toBe("Not recorded");
  });
});

describe("roomTileLabel for a take that was saved in part", () => {
  it("says part is missing on the own tile", () => {
    expect(roomTileLabel(live({ you: true, saving: "partly-saved" }))).toBe(
      "Ava, you, Part missing",
    );
  });
});

describe("roomTileLabel for the viewer's own tile", () => {
  it("says you right after the name", () => {
    expect(roomTileLabel(live({ you: true }))).toBe("Ava, you");
    expect(roomTileLabel(live({ you: true, clipped: 1 }))).toBe(
      "Ava, you, clipped 1 time",
    );
    expect(roomTileLabel(live({ you: true, muted: true }))).toBe(
      "Ava, you, muted",
    );
  });

  it("leaves a tile without you as it was", () => {
    expect(
      roomTileLabel(
        live({ host: true, person: { name: "Host", colorIndex: 0 } }),
      ),
    ).toBe("Host, host");
    expect(roomTileLabel(live({}))).toBe("Ava");
  });
});

describe("a tile for a device that can't record", () => {
  it("says so in the status and the label", () => {
    const props: RoomTileProps = {
      presence: "cantRecord",
      person: { name: "Ava", colorIndex: 1 },
    };
    expect(roomTileStatus(props)).toBe("Can't record on this device");
    expect(roomTileLabel(props)).toBe("Ava, Can't record on this device");
  });
});
