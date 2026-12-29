import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { shareOptionsFixture } from "../../../stages/deliver/shareFixture";
import { expectNoA11yViolations } from "../../../test/a11y";
import { hostShareRow } from "../../../test/fixtures";
import type { HostShareQrResponse } from "../../../types/shares";
import { RecordLinks } from "./RecordLinks";
import { ReviewLinks } from "./ReviewLinks";

const READY_QR: HostShareQrResponse = {
  token: "editor-tok",
  url: "https://share.example.com/r/editor-tok",
  role: "editor",
  svg: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 29 29"><rect width="29" height="29" fill="#fff"/></svg>',
  delivery: {
    ok: true,
    delivery_ready: true,
    url: "https://share.example.com/r/editor-tok",
    scheme: "https",
    is_https: true,
    is_loopback: false,
    reachable: true,
    http_status: 200,
    code: "ready",
    message: "HTTPS link verified and reachable.",
    hint: null,
    relay_capacity: {
      state: "online",
      limit: null,
      share_count: 1,
      at_capacity: false,
      public_base_url: "https://share.example.com",
      summary: "Online relay is connected (1 live share registered).",
    },
  },
};

const CAPACITY_503_QR: HostShareQrResponse = {
  token: "editor-tok",
  url: "https://share.example.com/r/editor-tok",
  role: "editor",
  svg: null,
  delivery: {
    ok: false,
    delivery_ready: false,
    url: "https://share.example.com/r/editor-tok",
    scheme: "https",
    is_https: true,
    is_loopback: false,
    reachable: false,
    http_status: 503,
    code: "relay_capacity_503",
    message:
      "HTTPS link returned HTTP 503: Relay live-share limit reached (1 live share active).",
    hint: "Free an occupied relay slot or deliver over an explicit host-authorized HTTPS LAN listener.",
    relay_capacity: {
      state: "limited",
      limit: "shares",
      share_count: 1,
      at_capacity: true,
      public_base_url: "https://share.example.com",
      summary:
        "Relay live-share limit reached (1 live share active); extra links return HTTP 503.",
    },
  },
};

describe("ReviewLinks QR code dialog", () => {
  it("loads and renders a verified HTTPS QR code and Copy action from More menu with zero axe violations", async () => {
    const onLoadQr = vi.fn().mockResolvedValue(READY_QR);
    const onCopy = vi.fn();
    const editorRow = hostShareRow({
      token: "editor-tok",
      url: "https://share.example.com/r/editor-tok",
      docs_role: "editor",
      follow_latest: true,
      review_version_label: "Share mix",
    });

    render(
      <main>
        <h2 id="rev-heading">Review links</h2>
        <ReviewLinks
          labelledBy="rev-heading"
          options={shareOptionsFixture({
            rows: [editorRow],
            onLoadQr,
            onCopy,
          })}
          onStop={vi.fn()}
        />
      </main>,
    );

    await userEvent.click(
      screen.getByRole("button", { name: "More for Editor link" }),
    );
    await userEvent.click(
      screen.getByRole("menuitem", { name: /Show QR code/i }),
    );

    await waitFor(() => {
      expect(onLoadQr).toHaveBeenCalledWith("editor-tok");
      expect(
        screen.getByRole("img", { name: "QR code for Editor link" }),
      ).toBeInTheDocument();
    });

    const img = screen.getByRole("img", { name: "QR code for Editor link" });
    expect(img.getAttribute("src")).toMatch(
      /^data:image\/svg\+xml;charset=utf-8,/,
    );
    expect(
      screen.getByText("HTTPS link verified and reachable."),
    ).toBeInTheDocument();

    await expectNoA11yViolations(screen.getByRole("dialog"));

    await userEvent.click(screen.getByRole("button", { name: "Copy link" }));
    expect(onCopy).toHaveBeenCalledWith(
      "link",
      "editor-tok",
      "Link",
      "https://share.example.com/r/editor-tok",
    );
  });

  it("shows truthful relay capacity 503 error instead of a working QR when link is not reachable", async () => {
    const onLoadQr = vi.fn().mockResolvedValue(CAPACITY_503_QR);
    const editorRow = hostShareRow({
      token: "editor-tok",
      url: "https://share.example.com/r/editor-tok",
      docs_role: "editor",
      follow_latest: true,
      review_version_label: "Share mix",
    });

    render(
      <main>
        <h2 id="rev-heading">Review links</h2>
        <ReviewLinks
          labelledBy="rev-heading"
          options={shareOptionsFixture({
            rows: [editorRow],
            onLoadQr,
          })}
          onStop={vi.fn()}
        />
      </main>,
    );

    await userEvent.click(
      screen.getByRole("button", { name: "More for Editor link" }),
    );
    await userEvent.click(
      screen.getByRole("menuitem", { name: /Show QR code/i }),
    );

    await waitFor(() => {
      expect(
        screen.getByText(/HTTPS link returned HTTP 503/),
      ).toBeInTheDocument();
    });
    expect(screen.getByText(/extra links return HTTP 503/)).toBeInTheDocument();
    expect(screen.queryByRole("img", { name: /QR code/i })).toBeNull();
    expect(screen.queryByRole("button", { name: "Copy link" })).toBeNull();

    await expectNoA11yViolations(screen.getByRole("dialog"));
  });
});

const KEYED_RECORD_QR: HostShareQrResponse = {
  token: "guest-rec-tok",
  url: `https://share.example.com/rec/guest-rec-tok#e2ee=${"A".repeat(43)}.${"B".repeat(43)}`,
  role: "guest",
  svg: '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 45 45"><rect width="45" height="45" fill="#fff"/></svg>',
  delivery: {
    ok: true,
    delivery_ready: true,
    url: "https://share.example.com/rec/guest-rec-tok",
    scheme: "https",
    is_https: true,
    is_loopback: false,
    reachable: true,
    http_status: 200,
    code: "ready",
    message: "HTTPS link verified and reachable.",
    hint: null,
    relay_capacity: {
      state: "online",
      limit: null,
      share_count: 1,
      at_capacity: false,
      public_base_url: "https://share.example.com",
      summary: "Online relay is connected (1 live share registered).",
    },
  },
};

const NO_KEYS_RECORD_QR: HostShareQrResponse = {
  token: "guest-rec-tok",
  url: null,
  role: "guest",
  svg: null,
  delivery: {
    ok: false,
    delivery_ready: false,
    url: null,
    scheme: "https",
    is_https: true,
    is_loopback: false,
    reachable: false,
    http_status: 200,
    code: "host_browser_keys_unavailable",
    message:
      "Live E2EE media keys are only available while ShareCut Studio is open in the active hosting browser on this computer.",
    hint: "Open this project in ShareCut Studio on the host computer so the active hosting browser can attach the room's live E2EE keys without exposing private keys.",
    relay_capacity: {
      state: "online",
      limit: null,
      share_count: 1,
      at_capacity: false,
      public_base_url: "https://share.example.com",
      summary: "Online relay is connected (1 live share registered).",
    },
  },
};

describe("RecordLinks QR code dialog", () => {
  it("loads and renders a verified keyed HTTPS QR code for an open guest record link with zero axe violations", async () => {
    const onLoadQr = vi.fn().mockResolvedValue(KEYED_RECORD_QR);
    const onCopy = vi.fn();
    const guestRow = hostShareRow({
      token: "guest-rec-tok",
      url: "https://share.example.com/rec/guest-rec-tok",
      kind: "record",
      record_role: "guest",
      session_id: "rec_live_1",
      usable: true,
      invite_closed: false,
    });

    render(
      <main>
        <h2 id="rec-heading">Record links</h2>
        <RecordLinks
          labelledBy="rec-heading"
          options={shareOptionsFixture({
            rows: [guestRow],
            onLoadQr,
            onCopy,
          })}
          onEndRoom={vi.fn()}
        />
      </main>,
    );

    await userEvent.click(
      screen.getByRole("button", { name: "Show QR code for Guest link" }),
    );

    await waitFor(() => {
      expect(onLoadQr).toHaveBeenCalledWith("guest-rec-tok");
      expect(
        screen.getByRole("img", { name: "QR code for Guest link" }),
      ).toBeInTheDocument();
    });

    expect(screen.getByText(/#e2ee=/)).toBeInTheDocument();
    await expectNoA11yViolations(screen.getByRole("dialog"));

    await userEvent.click(screen.getByRole("button", { name: "Copy link" }));
    expect(onCopy).toHaveBeenCalledWith(
      "link",
      "guest-rec-tok",
      "Guest link",
      KEYED_RECORD_QR.url,
    );
  });

  it("refuses QR and hides Copy link when host browser E2EE keys are unavailable", async () => {
    const onLoadQr = vi.fn().mockResolvedValue(NO_KEYS_RECORD_QR);
    const guestRow = hostShareRow({
      token: "guest-rec-tok",
      url: "https://share.example.com/rec/guest-rec-tok",
      kind: "record",
      record_role: "guest",
      session_id: "rec_live_1",
      usable: true,
      invite_closed: false,
    });

    render(
      <main>
        <h2 id="rec-heading">Record links</h2>
        <RecordLinks
          labelledBy="rec-heading"
          options={shareOptionsFixture({
            rows: [guestRow],
            onLoadQr,
          })}
          onEndRoom={vi.fn()}
        />
      </main>,
    );

    await userEvent.click(
      screen.getByRole("button", { name: "Show QR code for Guest link" }),
    );

    await waitFor(() => {
      expect(
        screen.getByText(/Live E2EE media keys are only available/),
      ).toBeInTheDocument();
    });
    expect(screen.queryByRole("img", { name: /QR code/i })).toBeNull();
    expect(screen.queryByRole("button", { name: "Copy link" })).toBeNull();
    await expectNoA11yViolations(screen.getByRole("dialog"));
  });
});
