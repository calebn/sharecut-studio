import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../../test/a11y";
import type { TunnelState, TunnelStatus } from "../../types/tunnel";
import { TunnelStatusLine } from "./TunnelStatusLine";

const NOW_MS = 1_000_000;

function status(
  state: TunnelState,
  overrides: Partial<TunnelStatus> = {},
): TunnelStatus {
  return {
    schema: 1,
    state,
    reason: null,
    reason_kind: null,
    relay_host: "relay.example.test",
    public_base_url: "https://share.example.test",
    share_count: 2,
    retry_at: null,
    ...overrides,
  };
}

function mockReducedMotion(reduce: boolean) {
  vi.stubGlobal(
    "matchMedia",
    vi.fn((query: string) => ({
      matches: reduce && query.includes("reduce"),
      media: query,
      addEventListener: vi.fn(),
      removeEventListener: vi.fn(),
    })),
  );
}

describe("TunnelStatusLine", () => {
  beforeEach(() => {
    vi.useFakeTimers({
      toFake: [
        "setTimeout",
        "clearTimeout",
        "setInterval",
        "clearInterval",
        "Date",
      ],
    });
    vi.setSystemTime(NOW_MS);
    mockReducedMotion(false);
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.unstubAllGlobals();
  });

  it("counts down to the next reconnect try outside the live region", () => {
    render(
      <TunnelStatusLine
        status={status("reconnecting", { retry_at: NOW_MS / 1000 + 5 })}
      />,
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Reconnecting… guests may see a brief interruption",
    );
    expect(screen.getByText("Trying again in 5 s")).toBeInTheDocument();
    expect(screen.getByRole("status")).not.toHaveTextContent("Trying");

    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(screen.getByText("Trying again in 2 s")).toBeInTheDocument();
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(screen.getByText("Trying again now")).toBeInTheDocument();
  });

  it("shows a still clock time instead of a ticking countdown under reduced motion", () => {
    mockReducedMotion(true);
    render(
      <TunnelStatusLine
        status={status("reconnecting", { retry_at: NOW_MS / 1000 + 5 })}
      />,
    );
    const before = screen.getByText(/^Next try at /).textContent;
    act(() => {
      vi.advanceTimersByTime(3000);
    });
    expect(screen.getByText(/^Next try at /).textContent).toBe(before);
    expect(screen.queryByText(/Trying again in/)).not.toBeInTheDocument();
  });

  it("keeps the fix behind a How to fix popover with a guide link; axe-clean", async () => {
    vi.useRealTimers();
    const { container } = render(
      <TunnelStatusLine status={status("offline", { reason_kind: "auth" })} />,
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Not reachable online: guests can't open links until you're back online",
    );
    expect(
      screen.queryByText(/refused this computer's access key/),
    ).not.toBeInTheDocument();
    const trigger = screen.getByRole("button", { name: "How to fix" });
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(trigger);
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(
      screen.getByText(/refused this computer's access key/),
    ).toBeVisible();
    expect(
      screen.getByRole("link", {
        name: "Online sharing guide (opens in a new tab)",
      }),
    ).toHaveAttribute(
      "href",
      "https://github.com/calebn/sharecut-studio/blob/main/docs/host-online-relay.md#tunnel-status",
    );
    await expectNoA11yViolations(container);
    await userEvent.keyboard("{Escape}");
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    expect(trigger).toHaveFocus();
    expect(
      screen.queryByText(/refused this computer's access key/),
    ).not.toBeInTheDocument();
  });

  it("is neutral when online sharing is off and absent for a local-only host", async () => {
    vi.useRealTimers();
    const { rerender } = render(<TunnelStatusLine status={status("off")} />);
    expect(screen.getByRole("status")).toHaveTextContent(
      "Online sharing is off",
    );
    const trigger = screen.getByRole("button", {
      name: "Turn on online sharing",
    });
    expect(trigger).toHaveAttribute("aria-expanded", "false");
    await userEvent.click(trigger);
    expect(trigger).toHaveAttribute("aria-expanded", "true");
    expect(
      screen.getByText(
        "Start online sharing on this computer and keep it running while guests use your links.",
      ),
    ).toBeVisible();

    rerender(<TunnelStatusLine status={status("not_set_up")} />);
    expect(screen.queryByRole("status")).not.toBeInTheDocument();
  });

  it("shows no countdown when online", () => {
    render(<TunnelStatusLine status={status("online")} />);
    expect(screen.getByRole("status")).toHaveTextContent(
      "Guests can open your links",
    );
    expect(screen.queryByText(/Trying again|Next try/)).not.toBeInTheDocument();
    expect(screen.queryByText("How to fix")).not.toBeInTheDocument();
  });

  it("says online sharing is unavailable and links to support", () => {
    render(
      <TunnelStatusLine
        status={status("offline", {
          reason_kind: "unavailable",
          support_url: "https://support.example.test/help",
        })}
      />,
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Online sharing is unavailable right now.",
    );
    expect(
      screen.getByRole("link", {
        name: "Contact support or report this (opens in a new tab)",
      }),
    ).toHaveAttribute("href", "https://support.example.test/help");
    expect(screen.queryByText("How to fix")).not.toBeInTheDocument();
  });

  it("draws a limited state as a caution, not a problem", () => {
    const { container } = render(
      <TunnelStatusLine status={status("limited", { limit: "shares" })} />,
    );
    expect(container.querySelector(".share-tunnel")).toHaveAttribute(
      "data-tone",
      "caution",
    );
  });

  it("explains a limited state without retrying", () => {
    render(
      <TunnelStatusLine status={status("limited", { limit: "bandwidth" })} />,
    );
    expect(screen.getByRole("status")).toHaveTextContent(
      "Online sharing is limited: some links may not open for guests",
    );
    expect(screen.queryByText(/Trying again|Next try/)).not.toBeInTheDocument();
  });
});
