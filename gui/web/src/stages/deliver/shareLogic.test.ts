import { describe, expect, it } from "vitest";
import { first } from "../../test/at";
import { hostShareRow } from "../../test/fixtures";

import type { HostShareRow } from "../../types/shares";
import type { TunnelStatus } from "../../types/tunnel";
import { ApiError } from "../../utils/apiError";
import { shareOptionsFixture } from "./shareFixture";
import {
  createRecoveryOf,
  LISTEN_CHOICES,
  reachOf,
  reviewMeta,
  roleLabel,
  roleOf,
  SHARE_DEFAULTS,
  SHARE_WARNING_COPY,
  type ShareLinkWarning,
  type ShareOptions,
  shareCopyKey,
  shareRowsOf,
  shareWarning,
  shownLinkWarning,
} from "./shareLogic";
import {
  CLOUD_STORAGE_GUIDE_URL,
  ONLINE_SHARING_GUIDE_URL,
} from "./tunnelStatusCopy";

const tunnel = (state: TunnelStatus["state"]): TunnelStatus => ({
  schema: 1,
  state,
  reason: null,
  reason_kind: null,
  relay_host: null,
  public_base_url: null,
  share_count: null,
  retry_at: null,
});

describe("SHARE_DEFAULTS", () => {
  it("starts a link as a Commenter that follows the latest, without MCP", () => {
    expect(SHARE_DEFAULTS).toEqual({
      role: "commenter",
      withMcp: false,
      freeze: false,
    });
  });
});

describe("shareCopyKey", () => {
  it("keeps a link and its MCP URL apart", () => {
    expect(shareCopyKey("link", "a")).toBe("link:a");
    expect(shareCopyKey("mcp", "a")).toBe("mcp:a");
  });
});

describe("roleLabel and roleOf", () => {
  it("names the three roles", () => {
    expect(roleLabel(hostShareRow({ docs_role: "viewer" }))).toBe("Viewer");
    expect(roleLabel(hostShareRow({ docs_role: "editor" }))).toBe("Editor");
    expect(roleOf(hostShareRow({ docs_role: "commenter" }))).toBe("commenter");
  });
  it("falls back for a role it does not know", () => {
    expect(roleLabel(hostShareRow({ docs_role: null }))).toBe("Review");
    expect(roleLabel(hostShareRow({ docs_role: "owner" }))).toBe("owner");
    expect(roleOf(hostShareRow({ docs_role: "owner" }))).toBe("viewer");
  });
});

describe("reviewMeta", () => {
  it("says Follows latest or Frozen, with the version", () => {
    expect(reviewMeta(hostShareRow({ follow_latest: true }))).toBe(
      "Follows latest: Share mix",
    );
    expect(reviewMeta(hostShareRow({ follow_latest: false }))).toBe(
      "Frozen on Share mix",
    );
  });
  it("adds the MCP, creation, last opened and expiry in order", () => {
    const meta = reviewMeta(
      hostShareRow({
        mcp_url: "http://x/mcp",
        created_at: "2026-09-01T10:00:00Z",
        last_used_at: "2026-09-05T12:00:00Z",
        expires_at: "2026-10-01T10:00:00Z",
      }),
    );
    const parts = meta.split(" · ");
    expect(parts[0]).toBe("Follows latest: Share mix");
    expect(parts[1]).toBe("AI assistants allowed");
    expect(parts[2]).toMatch(/^Created /);
    expect(parts[3]).toMatch(/^Last opened /);
    expect(parts[4]).toMatch(/^Expires /);
  });
  it("skips Last opened when the link was never opened after it was made", () => {
    expect(
      reviewMeta(
        hostShareRow({
          review_version_label: null,
          created_at: "2026-09-01T10:00:00Z",
          last_used_at: "2026-09-01T10:00:00Z",
        }),
      ),
    ).toMatch(/^Created [^·]+$/);
  });
  it("is empty with nothing to say", () => {
    expect(reviewMeta(hostShareRow({ review_version_label: null }))).toBe("");
  });
});

describe("shareRowsOf", () => {
  it("keeps usable rows only and splits review links from record rooms", () => {
    const review = hostShareRow({ token: "r1" });
    const gone = hostShareRow({ token: "r2", usable: false, revoked: true });
    const guest = hostShareRow({
      token: "g1",
      kind: "record",
      record_role: "guest",
      session_id: "s1",
    });
    const producer = hostShareRow({
      token: "p1",
      kind: "record",
      record_role: "producer",
      session_id: "s1",
    });
    const otherRoom = hostShareRow({
      token: "g2",
      kind: "record",
      record_role: "guest",
      session_id: "s2",
    });
    const out = shareRowsOf([review, gone, guest, producer, otherRoom]);
    expect(out.review.map((r) => r.token)).toEqual(["r1"]);
    expect(out.rooms.map((r) => r.sessionId)).toEqual(["s1", "s2"]);
    expect(first(out.rooms).guests.map((r) => r.token)).toEqual(["g1"]);
    expect(first(out.rooms).producers.map((r) => r.token)).toEqual(["p1"]);
  });
  it("takes the Viewer link frozen on a version out of the review links as the listen link", () => {
    const review = hostShareRow({ token: "r1" });
    const followsLatest = hostShareRow({ token: "v1", docs_role: "viewer" });
    const listen = hostShareRow({
      token: "l1",
      docs_role: "viewer",
      follow_latest: false,
    });
    const revoked = hostShareRow({
      token: "l0",
      docs_role: "viewer",
      follow_latest: false,
      usable: false,
    });
    const out = shareRowsOf([review, followsLatest, revoked, listen]);
    expect(out.listen?.token).toBe("l1");
    expect(out.review.map((r) => r.token)).toEqual(["r1", "v1"]);
    expect(shareRowsOf([review]).listen).toBeUndefined();
  });
  it("makes the listen link a frozen Viewer link without AI assistants", () => {
    expect(LISTEN_CHOICES).toEqual({
      role: "viewer",
      withMcp: false,
      freeze: true,
    });
  });
  it("groups a record row with no session by its own token", () => {
    const out = shareRowsOf([
      hostShareRow({ token: "lone", kind: "record", session_id: null }),
    ]);
    expect(first(out.rooms).sessionId).toBe("lone");
  });
});

describe("reachOf", () => {
  it("is network only when online sharing is off, whatever the link says", () => {
    expect(reachOf(tunnel("online"), "http://127.0.0.1:8765/r/a")).toBe(
      "anywhere",
    );
    expect(reachOf(tunnel("off"), "https://share.example.test/r/a")).toBe(
      "network",
    );
  });
  it("adds no note while online sharing is connecting, reconnecting or offline", () => {
    for (const state of ["connecting", "reconnecting", "offline"] as const) {
      expect(reachOf(tunnel(state), "http://127.0.0.1:8765/r/a")).toBe(
        "anywhere",
      );
    }
  });
  it("reads the link's address when the tunnel is unknown, absent or not set up", () => {
    for (const status of [null, undefined, tunnel("not_set_up")]) {
      expect(reachOf(status, "http://127.0.0.1:8765/r/a")).toBe("network");
      expect(reachOf(status, "http://localhost:8765/r/a")).toBe("network");
      expect(reachOf(status, "http://192.168.1.20:8765/r/a")).toBe("network");
      expect(reachOf(status, "http://172.20.0.4:8765/r/a")).toBe("network");
      expect(reachOf(status, "http://studio.local:8765/r/a")).toBe("network");
      expect(reachOf(status, "https://share.example.test/r/a")).toBe(
        "anywhere",
      );
      expect(reachOf(status, "http://172.31.255.254/r/a")).toBe("network");
      expect(reachOf(status, "http://203.0.113.9/r/a")).toBe("anywhere");
    }
  });
  it("says anywhere for a row with no address", () => {
    expect(reachOf(null, null)).toBe("anywhere");
    expect(reachOf(null, "not a url")).toBe("anywhere");
  });
});

describe("createRecoveryOf", () => {
  it("pairs no_mix and stale_mix with Refresh mix and its own copy", () => {
    expect(createRecoveryOf(new ApiError("x", "no_mix", 409))).toEqual({
      kind: "refresh",
      message:
        "This project has no mix yet. Refresh the mix to create the link.",
    });
    expect(
      createRecoveryOf(new ApiError("premix.wav", "stale_mix", 409)),
    ).toEqual({
      kind: "refresh",
      message:
        "The mix preview is out of date. Refresh it before creating a review link.",
    });
  });
  it("sends stale_master to an export, not to Refresh mix", () => {
    expect(createRecoveryOf(new ApiError("x", "stale_master", 409))).toEqual({
      kind: "stale_master",
      message:
        "The mastered mix is out of date. Export a new master before creating a review link.",
    });
  });
  it("leaves any other error as an error", () => {
    expect(createRecoveryOf(new ApiError("x", "other", 500))).toEqual({
      kind: "error",
    });
    expect(createRecoveryOf(new ApiError("x", null, 500))).toEqual({
      kind: "error",
    });
    expect(createRecoveryOf(new Error("x"))).toEqual({ kind: "error" });
  });
});

const NOT_SET_UP_TEXT =
  "Online sharing isn't set up on this computer, so only people on this network can open this link. Turn on online sharing to reach anyone.";
const STORAGE_TEXT =
  "Guests can play this link, but its audio comes through this computer's internet connection, which can be slower. Your cloud storage doesn't let guests' browsers play from it yet.";

const editorRow = (overrides: Partial<HostShareRow> = {}) =>
  hostShareRow({ docs_role: "editor", ...overrides });

describe("shareWarning", () => {
  it("says online sharing is not set up, with the guide", () => {
    expect(
      shareWarning(
        hostShareRow({
          token: "t1",
          warnings: [{ code: "online_sharing_not_set_up" }],
        }),
      ),
    ).toEqual({
      code: "online_sharing_not_set_up",
      token: "t1",
      text: NOT_SET_UP_TEXT,
      guide: {
        label: "How to turn on online sharing",
        href: ONLINE_SHARING_GUIDE_URL,
      },
    });
  });
  it("says cloud storage blocks guests for an Editor link, with or without an origin", () => {
    const expected = {
      code: "object_store_cors",
      token: "sample-review-link",
      text: STORAGE_TEXT,
      guide: {
        label: "How to set up your cloud storage for guests",
        href: CLOUD_STORAGE_GUIDE_URL,
      },
    };
    expect(
      shareWarning(
        editorRow({
          warnings: [
            {
              code: "object_store_cors",
              origin: "https://sharecut.studio",
              rule: { a: 1 },
            },
          ],
        }),
      ),
    ).toEqual(expected);
    expect(
      shareWarning(editorRow({ warnings: [{ code: "object_store_cors" }] })),
    ).toEqual(expected);
    expect(STORAGE_TEXT).not.toMatch(/sharecut\.studio/);
  });
  it("gives a Viewer or Commenter link no storage note, followed or not", () => {
    const warnings = [{ code: "object_store_cors" }];
    expect(
      shareWarning(hostShareRow({ docs_role: "viewer", warnings })),
    ).toBeNull();
    expect(
      shareWarning(
        hostShareRow({ docs_role: "commenter", follow_latest: true, warnings }),
      ),
    ).toBeNull();
    expect(
      shareWarning(
        hostShareRow({
          docs_role: "commenter",
          follow_latest: false,
          warnings,
        }),
      ),
    ).toBeNull();
  });
  it("returns nothing for unknown codes or no warnings", () => {
    expect(
      shareWarning(hostShareRow({ warnings: [{ code: "other" }] })),
    ).toBeNull();
    expect(shareWarning(hostShareRow())).toBeNull();
  });
  it("puts not set up before storage in either order", () => {
    const both = [
      { code: "object_store_cors" },
      { code: "online_sharing_not_set_up" },
    ];
    expect(shareWarning(editorRow({ warnings: both }))?.code).toBe(
      "online_sharing_not_set_up",
    );
    expect(
      shareWarning(editorRow({ warnings: [...both].reverse() }))?.code,
    ).toBe("online_sharing_not_set_up");
    expect(
      shareWarning(hostShareRow({ warnings: [{ code: "other" }, ...both] }))
        ?.code,
    ).toBe("online_sharing_not_set_up");
  });
  it("keeps every string plain: no file, bucket, CORS, address or relay words", () => {
    const hrefs: string[] = [CLOUD_STORAGE_GUIDE_URL, ONLINE_SHARING_GUIDE_URL];
    for (const copy of Object.values(SHARE_WARNING_COPY)) {
      expect(copy.text).not.toMatch(
        /docs\/|\.md\b|bucket|\bcors\b|https?:|tunnel|relay/i,
      );
      expect(copy.guide.label).not.toMatch(
        /docs\/|\.md\b|bucket|\bcors\b|https?:|tunnel|relay/i,
      );
      expect(hrefs).toContain(copy.guide.href);
    }
  });
});

describe("shownLinkWarning", () => {
  const note = (over: Partial<ShareLinkWarning> = {}): ShareLinkWarning => ({
    code: "online_sharing_not_set_up",
    token: "sample-review-link",
    ...SHARE_WARNING_COPY.online_sharing_not_set_up,
    ...over,
  });
  const options = (over: Partial<ShareOptions> = {}): ShareOptions => ({
    ...shareOptionsFixture(),
    rows: [hostShareRow()],
    linkWarning: note(),
    ...over,
  });
  it("returns the note for a listed link on this network", () => {
    expect(shownLinkWarning(options())?.code).toBe("online_sharing_not_set_up");
    expect(shownLinkWarning(options(), "sample-review-link")).not.toBeNull();
  });
  it("returns nothing without a note, for another link, or when the link is gone or no longer usable", () => {
    expect(shownLinkWarning(options({ linkWarning: null }))).toBeNull();
    expect(shownLinkWarning(options(), "other")).toBeNull();
    expect(shownLinkWarning(options({ rows: [] }))).toBeNull();
    expect(
      shownLinkWarning(options({ rows: [hostShareRow({ usable: false })] })),
    ).toBeNull();
  });
  it("hides not set up for a public-looking address with no tunnel, when online, or while the status is unread", () => {
    const publicRow = hostShareRow({
      url: "https://studio.example.ts.net/r/x",
    });
    expect(
      shownLinkWarning(options({ rows: [publicRow], tunnel: null })),
    ).toBeNull();
    expect(shownLinkWarning(options({ tunnel: tunnel("online") }))).toBeNull();
    expect(shownLinkWarning(options({ tunnelPending: true }))).toBeNull();
    expect(shownLinkWarning(options({ tunnel: tunnel("off") }))).not.toBeNull();
  });
  it("shows the storage note without a reach check", () => {
    const row = editorRow({ url: "https://studio.example.ts.net/r/x" });
    expect(
      shownLinkWarning(
        options({
          rows: [row],
          linkWarning: note({
            code: "object_store_cors",
            ...SHARE_WARNING_COPY.object_store_cors,
          }),
        }),
      )?.code,
    ).toBe("object_store_cors");
  });
});
