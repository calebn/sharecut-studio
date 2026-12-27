import { render, screen, within } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { shareOptionsFixture } from "../../../stages/deliver/shareFixture";
import {
  SHARE_WARNING_COPY,
  type ShareLinkWarning,
  type ShareLinkWarningCode,
  type ShareOptions,
} from "../../../stages/deliver/shareLogic";
import {
  CLOUD_STORAGE_GUIDE_URL,
  ONLINE_SHARING_GUIDE_URL,
} from "../../../stages/deliver/tunnelStatusCopy";
import { expectNoA11yViolations } from "../../../test/a11y";
import { hostShareRow } from "../../../test/fixtures";
import type { TunnelStatus } from "../../../types/tunnel";
import { InviteBody } from "./InviteBody";
import { ListenLinkRow } from "./ListenLinkRow";

const tunnel = (state: TunnelStatus["state"]): TunnelStatus => ({
  schema: 1,
  state,
  reason: state === "offline" ? "Relay is down" : null,
  reason_kind: state === "offline" ? "network" : null,
  relay_host: "relay.example.test",
  public_base_url: "https://share.example.test",
  share_count: 1,
  retry_at: null,
});

const EDITOR = hostShareRow({
  token: "editor-1",
  docs_role: "editor",
  url: "http://127.0.0.1:8765/r/editor-1",
});
const REVIEW = hostShareRow({
  token: "review-1",
  url: "http://127.0.0.1:8765/r/review-1",
});
const LISTEN = hostShareRow({
  token: "listen-1",
  url: "http://127.0.0.1:8765/r/listen-1",
  docs_role: "viewer",
  follow_latest: false,
});
const GUEST = hostShareRow({
  token: "rec-g",
  url: "http://127.0.0.1:8765/rec/rec-g",
  kind: "record",
  docs_role: null,
  record_role: "guest",
  session_id: "room-1",
  invite_closed: false,
});
const PRODUCER = hostShareRow({
  ...GUEST,
  token: "rec-p",
  url: "http://127.0.0.1:8765/rec/rec-p",
  record_role: "producer",
});

const warningFor = (
  code: ShareLinkWarningCode,
  token: string,
): ShareLinkWarning => ({ code, token, ...SHARE_WARNING_COPY[code] });

const CASES: [ShareLinkWarningCode, string, string, string][] = [
  [
    "online_sharing_not_set_up",
    "review-1",
    "How to turn on online sharing (opens in a new tab)",
    ONLINE_SHARING_GUIDE_URL,
  ],
  [
    "object_store_cors",
    "editor-1",
    "How to set up your cloud storage for guests (opens in a new tab)",
    CLOUD_STORAGE_GUIDE_URL,
  ],
];

const PLAIN = /docs\/|\.md\b|bucket|\bcors\b/i;
const RELAY_DOC = "docs/host-online-relay.md";
const ONLINE_URL =
  "https://github.com/calebn/sharecut-studio/blob/main/docs/host-online-relay.md#tunnel-status";
const STORAGE_URL =
  "https://github.com/calebn/sharecut-studio/blob/main/docs/host-online-relay.md#proxy-media-sharecut-studio-view";

describe("the Invite sheet's link note", () => {
  it.each(CASES)(
    "shows the %s note under the status line, with its guide, as polite text",
    async (code, token, name, href) => {
      const { container } = render(
        <InviteBody
          options={shareOptionsFixture({
            rows: [REVIEW, EDITOR],
            status: "Review link created and copied",
            linkWarning: warningFor(code, token),
          })}
        />,
      );
      const guide = screen.getByRole("link", { name });
      expect(guide).toHaveAttribute("href", href);
      expect(guide).toHaveAttribute("target", "_blank");
      expect(guide).toHaveAttribute("rel", "noreferrer");
      expect(guide).toHaveClass("share-warning-guide");
      expect(screen.getByText("Review link created and copied")).toBeVisible();
      const note = guide.closest(".share-warning") as HTMLElement;
      expect(note).toHaveTextContent(SHARE_WARNING_COPY[code].text);
      const region = note.closest('[aria-live="polite"]');
      expect(region).toBe(container.querySelector(".inv-feedback"));
      expect(within(note).queryByRole("alert")).toBeNull();
      expect(within(note).queryByRole("status")).toBeNull();
      expect(note.closest('[role="alert"]')).toBeNull();
      expect((region as HTMLElement).firstElementChild?.textContent).toBe(
        "Review link created and copied",
      );
      await expectNoA11yViolations(container);
    },
  );

  it("shows nothing for a note whose link is no longer listed", () => {
    render(
      <InviteBody
        options={shareOptionsFixture({
          rows: [],
          linkWarning: warningFor("online_sharing_not_set_up", "review-1"),
        })}
      />,
    );
    expect(document.querySelector(".share-warning")).toBeNull();
  });

  it("shows nothing for not set up when the link is reachable from anywhere", () => {
    render(
      <InviteBody
        options={shareOptionsFixture({
          rows: [REVIEW],
          tunnel: tunnel("online"),
          linkWarning: warningFor("online_sharing_not_set_up", "review-1"),
        })}
      />,
    );
    expect(document.querySelector(".share-warning")).toBeNull();
  });
});

describe("the Listen row's note on Deliver", () => {
  const options = (over: Partial<ShareOptions> = {}) =>
    shareOptionsFixture({
      rows: [LISTEN],
      linkWarning: warningFor("online_sharing_not_set_up", "listen-1"),
      ...over,
    });

  it("shows the note inside its own polite region for the link it is about", () => {
    const { container } = render(
      <ListenLinkRow options={options()} showWarning />,
    );
    const guide = screen.getByRole("link", {
      name: "How to turn on online sharing (opens in a new tab)",
    });
    const region = guide.closest('[aria-live="polite"]');
    expect(region).toBe(container.querySelector(".share-link-feedback"));
    expect(region?.closest(".share-link-group")).not.toBeNull();
  });

  it("keeps the empty polite region mounted before the note arrives", () => {
    const { container, rerender } = render(
      <ListenLinkRow options={options({ linkWarning: null })} showWarning />,
    );
    const region = container.querySelector(".share-link-feedback");
    expect(region).toBeEmptyDOMElement();
    rerender(<ListenLinkRow options={options()} showWarning />);
    expect(container.querySelector(".share-link-feedback")).toBe(region);
    expect(region?.querySelector(".share-warning")).not.toBeNull();
  });

  it("keeps the region mounted from the ready row to the made row", () => {
    const { container, rerender } = render(
      <ListenLinkRow
        options={options({ rows: [], linkWarning: null })}
        showWarning
      />,
    );
    const region = container.querySelector(".share-link-feedback");
    expect(region).not.toBeNull();
    rerender(<ListenLinkRow options={options()} showWarning />);
    expect(container.querySelector(".share-link-feedback")).toBe(region);
  });

  it("shows nothing for another link's note, and no region without showWarning", () => {
    const other = render(
      <ListenLinkRow
        options={options({
          linkWarning: warningFor("online_sharing_not_set_up", "elsewhere"),
        })}
        showWarning
      />,
    );
    expect(other.container.querySelector(".share-warning")).toBeNull();
    other.unmount();
    const plain = render(<ListenLinkRow options={options()} />);
    expect(plain.container.querySelector(".share-link-feedback")).toBeNull();
    expect(plain.container.querySelector(".share-warning")).toBeNull();
  });

  it("never shows the storage note", () => {
    const { container } = render(
      <ListenLinkRow
        options={options({
          linkWarning: warningFor("object_store_cors", "listen-1"),
        })}
        showWarning
      />,
    );
    expect(container.querySelector(".share-warning")).toBeNull();
    expect(
      container.querySelector(".share-link-feedback"),
    ).toBeEmptyDOMElement();
    expect(screen.queryByRole("link", { name: /cloud storage/ })).toBeNull();
  });
});

describe("the guide links", () => {
  it("pin the literal guide URLs, and no note names the relay file outside them", () => {
    expect(ONLINE_SHARING_GUIDE_URL).toBe(ONLINE_URL);
    expect(CLOUD_STORAGE_GUIDE_URL).toBe(STORAGE_URL);
    for (const [code, token, name, url] of [
      [
        "online_sharing_not_set_up",
        "review-1",
        "How to turn on online sharing (opens in a new tab)",
        ONLINE_URL,
      ],
      [
        "object_store_cors",
        "editor-1",
        "How to set up your cloud storage for guests (opens in a new tab)",
        STORAGE_URL,
      ],
    ] as const) {
      const { container, unmount } = render(
        <InviteBody
          options={shareOptionsFixture({
            rows: [REVIEW, EDITOR],
            linkWarning: warningFor(code, token),
          })}
        />,
      );
      expect(screen.getByRole("link", { name })).toHaveAttribute("href", url);
      expect(container.textContent).not.toContain(RELAY_DOC);
      for (const a of container.querySelectorAll("a[href]")) {
        const href = a.getAttribute("href") ?? "";
        expect(href.replace(url, "")).not.toContain(RELAY_DOC);
      }
      unmount();
    }
  });

  it("show the same literal URLs in a Listen row on Deliver", () => {
    render(
      <ListenLinkRow
        options={shareOptionsFixture({
          rows: [LISTEN],
          linkWarning: warningFor("online_sharing_not_set_up", "listen-1"),
        })}
        showWarning
      />,
    );
    expect(
      screen.getByRole("link", {
        name: "How to turn on online sharing (opens in a new tab)",
      }),
    ).toHaveAttribute("href", ONLINE_URL);
  });
});

describe("the words a host reads", () => {
  const states: TunnelStatus["state"][] = [
    "online",
    "limited",
    "connecting",
    "reconnecting",
    "offline",
    "off",
    "not_set_up",
  ];
  const warnings = [
    null,
    warningFor("online_sharing_not_set_up", "review-1"),
    warningFor("object_store_cors", "editor-1"),
  ];

  it("names no file, bucket or CORS rule anywhere in the Invite sheet", () => {
    for (const state of states) {
      for (const linkWarning of warnings) {
        for (const error of [null, "Could not make the link."]) {
          const { container, unmount } = render(
            <InviteBody
              options={shareOptionsFixture({
                rows: [REVIEW, EDITOR, LISTEN, GUEST, PRODUCER],
                status: "Review link created and copied",
                tunnel: tunnel(state),
                error,
                linkWarning,
              })}
            />,
          );
          expect(container.textContent).not.toMatch(PLAIN);
          unmount();
        }
      }
    }
    for (const [tunnelValue, tunnelUnreadable] of [
      [null, true],
      [null, false],
    ] as const) {
      const { container, unmount } = render(
        <InviteBody
          options={shareOptionsFixture({
            rows: [REVIEW],
            tunnel: tunnelValue,
            tunnelUnreadable,
            tunnelPending: true,
            linkWarning: warningFor("online_sharing_not_set_up", "review-1"),
          })}
        />,
      );
      expect(container.textContent).not.toMatch(PLAIN);
      unmount();
    }
  });

  it("names no file, bucket or CORS rule in Deliver's Listen row", () => {
    for (const linkWarning of warnings) {
      for (const rows of [[], [LISTEN]]) {
        const { container, unmount } = render(
          <ListenLinkRow
            options={shareOptionsFixture({ rows, linkWarning })}
            showWarning
          />,
        );
        expect(container.textContent).not.toMatch(PLAIN);
        unmount();
      }
    }
  });
});
