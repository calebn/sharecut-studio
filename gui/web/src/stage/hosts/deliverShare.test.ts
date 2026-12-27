import { describe, expect, it, vi } from "vitest";
import {
  LISTEN_CHOICES,
  SHARE_DEFAULTS,
  SHARE_WARNING_COPY,
} from "../../stages/deliver/shareLogic";
import { hostShareRow } from "../../test/fixtures";
import type { TunnelStatus } from "../../types/tunnel";
import { listenVerbOf, shareOptionsOf } from "./deliverShare";
import type { ShareFlow } from "./shareFlowContext";

function flow(over: Partial<ShareFlow> = {}): ShareFlow {
  return {
    rows: [hostShareRow()],
    loaded: true,
    listFailed: false,
    choices: SHARE_DEFAULTS,
    setChoices: vi.fn(),
    busy: false,
    creatingReview: false,
    recovery: { kind: "idle" },
    refreshFor: null,
    error: null,
    status: null,
    linkWarning: null,
    copiedKey: null,
    blockedKey: null,
    tunnel: null,
    tunnelPending: false,
    tunnelUnreadable: false,
    reload: vi.fn(),
    create: vi.fn(),
    refreshMix: vi.fn(),
    copy: vi.fn(),
    share: vi.fn(),
    stop: vi.fn(),
    createRecord: vi.fn(),
    replaceInvite: vi.fn(),
    endRoom: vi.fn(),
    endRoomAsync: vi.fn(),
    ...over,
  };
}

const host = () => ({
  onOpenRecord: vi.fn(),
});

describe("shareOptionsOf", () => {
  it("hands the flow's state and actions to the stage as they are", () => {
    const linkWarning = {
      code: "online_sharing_not_set_up" as const,
      token: "t",
      ...SHARE_WARNING_COPY.online_sharing_not_set_up,
    };
    const f = flow({
      linkWarning,
      busy: true,
      error: "Boom",
      status: "Done",
      copiedKey: "link:a",
      blockedKey: "link:b",
      recovery: { kind: "refreshing" },
      choices: { role: "editor", withMcp: true, freeze: true },
    });
    const o = shareOptionsOf(f, host());
    expect(o).toMatchObject({
      rows: f.rows,
      loaded: true,
      busy: true,
      error: "Boom",
      status: "Done",
      linkWarning,
      copiedKey: "link:a",
      blockedKey: "link:b",
      recovery: { kind: "refreshing" },
      choices: { role: "editor", withMcp: true, freeze: true },
    });
    expect(o.onChoices).toBe(f.setChoices);
    expect(o.onCreate).toBe(f.create);
    expect(o.onRefreshMix).toBe(f.refreshMix);
    expect(o.onCopy).toBe(f.copy);
    expect(o.onShare).toBe(f.share);
    expect(o.onStop).toBe(f.stop);
    expect(o.onCreateRecord).toBe(f.createRecord);
    expect(o.onReplaceInvite).toBe(f.replaceInvite);
    expect(o.onEndRoom).toBe(f.endRoom);
  });

  it("adds what only the host knows: why sharing is blocked and the Record stage", () => {
    const tunnel: TunnelStatus = {
      schema: 1,
      state: "online",
      reason: null,
      reason_kind: null,
      relay_host: null,
      public_base_url: null,
      share_count: null,
      retry_at: null,
    };
    const h = { ...host(), blockedReason: "Open a project first." };
    const o = shareOptionsOf(flow({ tunnel }), h);
    expect(o.tunnel).toBe(tunnel);
    expect(o.blockedReason).toBe("Open a project first.");
    expect(o.onOpenRecord).toBe(h.onOpenRecord);
  });

  it("passes on that the tunnel status is still pending", () => {
    expect(
      shareOptionsOf(flow({ tunnelPending: true }), host()).tunnelPending,
    ).toBe(true);
  });

  it("passes on that the tunnel status cannot be read", () => {
    expect(shareOptionsOf(flow(), host()).tunnelUnreadable).toBe(false);
    expect(
      shareOptionsOf(flow({ tunnelUnreadable: true }), host()).tunnelUnreadable,
    ).toBe(true);
  });

  it("has no tunnel without the feature", () => {
    expect(shareOptionsOf(flow(), host()).tunnel).toBeNull();
  });
});

describe("listenVerbOf", () => {
  it("uses share sheet flow when viaShare is enabled", () => {
    const reload = vi.fn();
    const unminted = flow({ rows: [] });
    const optsUnminted = shareOptionsOf(unminted, host());
    listenVerbOf(optsUnminted, reload, true)("copy-listen-link");
    expect(unminted.create).toHaveBeenCalledWith(LISTEN_CHOICES, {
      viaShare: true,
    });

    const listenRow = hostShareRow({
      token: "ls-1",
      docs_role: "viewer",
      follow_latest: false,
    });
    const minted = flow({ rows: [listenRow] });
    const optsMinted = shareOptionsOf(minted, host());
    listenVerbOf(optsMinted, reload, true)("copy-listen-link");
    expect(minted.share).toHaveBeenCalledWith(
      "link",
      "ls-1",
      "Link",
      listenRow.url,
    );
  });
});
