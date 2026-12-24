import { describe, expect, it, vi } from "vitest";
import type { HostRecordRoom, HostShareRow } from "../../types/shares";

const keys = vi.hoisted(() => ({
  fingerprint: "F".repeat(43),
  linkSecret: new Uint8Array(32).fill(7),
}));

vi.mock("./hostRoomKeys", () => ({
  hostRoomKeys: vi.fn(async (sessionId: string) => {
    if (sessionId === "s_broken") throw new Error("no keys");
    return { ...keys, identity: null, persisted: true };
  }),
}));

import {
  roomWithLiveKeys,
  sharesWithLiveKeys,
  shareWithLiveKeys,
  withLiveKeys,
} from "./hostLinkKeys";
import { readRoomLinkKeys } from "./roomLink";

const row = (over: Partial<HostShareRow> = {}): HostShareRow => ({
  token: "t",
  url: "https://rec.example/rec/t",
  kind: "record",
  docs_role: null,
  record_role: "guest",
  session_id: "s_1",
  mcp_url: null,
  usable: true,
  invite_closed: false,
  ...over,
});

const fragmentKeys = (url: string | null) =>
  readRoomLinkKeys(new URL(String(url)).hash);

describe("the room's keys in the host's record links (#6557)", () => {
  it("puts them in a record link's fragment", async () => {
    const url = await withLiveKeys("https://rec.example/rec/t", "s_1");
    expect(url.startsWith("https://rec.example/rec/t#e2ee=")).toBe(true);
    expect(fragmentKeys(url)?.hostFingerprint).toBe(keys.fingerprint);
    expect(fragmentKeys(url)?.linkSecret).toEqual(keys.linkSecret);
  });

  it("gives the link unchanged when the keys can't be had", async () => {
    expect(await withLiveKeys("https://rec.example/rec/t", "s_broken")).toBe(
      "https://rec.example/rec/t",
    );
  });

  it("touches record shares only, and only those with a room and a link", async () => {
    const data = await sharesWithLiveKeys({
      public_origin: "https://rec.example",
      shares: [
        row(),
        row({ record_role: "producer", token: "p" }),
        row({ kind: "review", record_role: null, url: "https://r.example/x" }),
        row({ session_id: null }),
        row({ url: null }),
        row({ usable: false }),
        row({ invite_closed: true }),
        row({
          kind: "review",
          record_role: "guest",
          url: "https://r.example/y",
        }),
        row({ kind: undefined }),
      ],
    });
    const [guest, producer, review, noRoom, noLink, closed, ended, odd, old] =
      data.shares;
    expect(fragmentKeys(old?.url ?? null)).not.toBeNull();
    expect(closed?.url).toBe("https://rec.example/rec/t");
    expect(ended?.url).toBe("https://rec.example/rec/t");
    expect(odd?.url).toBe("https://r.example/y");
    expect(fragmentKeys(guest?.url ?? null)).not.toBeNull();
    expect(fragmentKeys(producer?.url ?? null)).not.toBeNull();
    expect(review?.url).toBe("https://r.example/x");
    expect(noRoom?.url).toBe("https://rec.example/rec/t");
    expect(noLink?.url).toBeNull();
  });

  it("gives a new room's guest and producer links its keys", async () => {
    const room: HostRecordRoom = {
      session_id: "s_1",
      guest: row({ session_id: undefined }),
      producer: row({ session_id: undefined, record_role: "producer" }),
    };
    const made = await roomWithLiveKeys(room);
    expect(fragmentKeys(made.guest.url)).not.toBeNull();
    expect(fragmentKeys(made.producer.url)).not.toBeNull();
    const replaced = await shareWithLiveKeys(row());
    expect(fragmentKeys(replaced.url)).not.toBeNull();
  });
});
