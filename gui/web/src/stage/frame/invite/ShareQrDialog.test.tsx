import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { shareOptionsFixture } from "../../../stages/deliver/shareFixture";
import { expectNoA11yViolations } from "../../../test/a11y";
import { hostShareRow } from "../../../test/fixtures";
import type { HostShareQrResponse } from "../../../types/shares";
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
