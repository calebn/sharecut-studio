import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import { StrictMode } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import preview from "../../../.storybook/preview";
import { fetchHostMcpActivity } from "../../api/hostMcp";
import { openDialogViaLauncher } from "../../storybook/openDialog";
import { expectNoA11yViolations } from "../../test/a11y";
import { at, first } from "../../test/at";
import { ApiError } from "../../utils/apiError";
import { HostMcpDialog } from "./HostMcpDialog";
import * as stories from "./HostMcpDialog.stories";
import {
  ACTIVITY_POLL_MS,
  COPY_FAILED_MESSAGE,
  localHostMcpUrl,
  MCP_SETUP_GUIDE_URL,
  mcpClientSnippet,
  UNAVAILABLE_MESSAGE,
} from "./hostMcp";

vi.mock("../../api/hostMcp", () => ({ fetchHostMcpActivity: vi.fn() }));

const activityMock = vi.mocked(fetchHostMcpActivity);
const NEVER = { mounted: true, last_request_at: null, age_seconds: null };
const READ_FAILED = "Couldn't check when an app last used this address.";

describe("localHostMcpUrl", () => {
  it("uses IPv4 loopback for IPv4, localhost and off-loopback pages", () => {
    expect(
      localHostMcpUrl({
        protocol: "http:",
        hostname: "localhost",
        port: "8765",
      }),
    ).toBe("http://127.0.0.1:8765/mcp");
    expect(
      localHostMcpUrl({
        protocol: "http:",
        hostname: "127.0.0.1",
        port: "5173",
      }),
    ).toBe("http://127.0.0.1:8765/mcp");
    expect(
      localHostMcpUrl({
        protocol: "http:",
        hostname: "192.168.1.9",
        port: "8765",
      }),
    ).toBe("http://127.0.0.1:8765/mcp");
    expect(
      localHostMcpUrl({
        protocol: "http:",
        hostname: "127.0.0.1",
        port: "54321",
      }),
    ).toBe("http://127.0.0.1:54321/mcp");
    expect(
      localHostMcpUrl({
        protocol: "https:",
        hostname: "relay.example.com",
        port: "",
      }),
    ).toBe("http://127.0.0.1:8765/mcp");
    expect(localHostMcpUrl(new URL("http://[2001:db8::1]:54321/"))).toBe(
      "http://127.0.0.1:54321/mcp",
    );
  });

  it("copies the bracketed IPv6 loopback that serves the page", () => {
    expect(localHostMcpUrl(new URL("http://[::1]:54321/"))).toBe(
      "http://[::1]:54321/mcp",
    );
  });

  it("copies the IPv4 backend address from a Vite page on IPv6 loopback", () => {
    expect(localHostMcpUrl(new URL("http://[::1]:5173/"))).toBe(
      "http://127.0.0.1:8765/mcp",
    );
  });
});

describe("HostMcpDialog", () => {
  beforeEach(() => {
    activityMock.mockReset();
    activityMock.mockResolvedValue(NEVER);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: vi.fn().mockResolvedValue(undefined) },
    });
  });

  it("shows the URL, snippet, and is axe-clean", async () => {
    const { baseElement: container } = render(
      <HostMcpDialog open onClose={() => undefined} hasProject />,
    );
    expect(
      await screen.findByRole("dialog", { name: "Connect agent" }),
    ).toBeTruthy();
    const url = localHostMcpUrl();
    expect(screen.getByLabelText("Connection address")).toHaveValue(url);
    expect(screen.getByText(/Keep ShareCut Studio running/)).toBeTruthy();
    expect(screen.getByLabelText("JSON configuration")).toHaveValue(
      mcpClientSnippet(url),
    );
    await expectNoA11yViolations(container);
  });

  it("uses a fixed preview URL for both fields when supplied", () => {
    const mcpUrl = "http://127.0.0.1:8765/mcp";
    render(
      <HostMcpDialog
        open
        onClose={() => undefined}
        hasProject
        mcpUrl={mcpUrl}
      />,
    );
    expect(screen.getByLabelText("Connection address")).toHaveValue(mcpUrl);
    expect(screen.getByLabelText("JSON configuration")).toHaveValue(
      mcpClientSnippet(mcpUrl),
    );
  });

  it("shows the address in a read-only textarea, not an input", () => {
    const mcpUrl = "http://127.0.0.1:8765/mcp";
    render(
      <HostMcpDialog
        open
        onClose={() => undefined}
        hasProject
        mcpUrl={mcpUrl}
      />,
    );
    const address = screen.getByLabelText("Connection address");
    expect(address.tagName).toBe("TEXTAREA");
    expect(address).toHaveAttribute("readonly");
    expect(address).toHaveValue(mcpUrl);
    expect(address).toHaveClass("host-mcp-address");
  });

  it("has one Close button, and a press on the scrim still closes", () => {
    const onClose = vi.fn();
    render(<HostMcpDialog open onClose={onClose} hasProject />);
    expect(screen.getAllByRole("button", { name: /close/i })).toHaveLength(1);
    const scrim = document.querySelector(".command-palette-scrim")!;
    expect(scrim).toHaveAttribute("aria-hidden", "true");
    expect(scrim).toHaveAttribute("tabindex", "-1");
    fireEvent.click(scrim);
    expect(onClose).toHaveBeenCalledTimes(1);
  });

  it("copies the MCP URL and announces in the live region", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });
    render(<HostMcpDialog open onClose={() => undefined} hasProject />);
    fireEvent.click(screen.getByRole("button", { name: "Copy address" }));
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith(localHostMcpUrl());
    });
    expect(await screen.findByRole("button", { name: "Copied" })).toBeTruthy();
    expect(screen.getByText("Copied address")).toBeTruthy();
  });

  it("copies the snippet", async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText },
    });
    render(<HostMcpDialog open onClose={() => undefined} hasProject />);
    fireEvent.click(screen.getByRole("button", { name: "Copy JSON" }));
    await waitFor(() => {
      expect(writeText).toHaveBeenCalledWith(
        mcpClientSnippet(localHostMcpUrl()),
      );
    });
    expect(screen.getByText("Copied JSON")).toBeTruthy();
  });

  it.each([
    ["a denied write", () => new DOMException("denied", "NotAllowedError")],
    ["a plain error", () => new Error("Clipboard unavailable")],
    ["a non-Error value", () => "nope"],
  ])("says one plain thing when %s fails", async (_name, failure) => {
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: vi.fn().mockRejectedValue(failure()) },
    });
    render(<HostMcpDialog open onClose={() => undefined} hasProject />);
    fireEvent.click(screen.getByRole("button", { name: "Copy JSON" }));
    expect(await screen.findByText(COPY_FAILED_MESSAGE)).toBeTruthy();
    expect(screen.queryByText(/denied|unavailable|nope/i)).toBeNull();
  });

  it("says the same thing when there is no clipboard at all", async () => {
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: undefined,
    });
    render(<HostMcpDialog open onClose={() => undefined} hasProject />);
    fireEvent.click(screen.getByRole("button", { name: "Copy address" }));
    expect(await screen.findByText(COPY_FAILED_MESSAGE)).toBeTruthy();
    expect(screen.queryByText("Clipboard unavailable")).toBeNull();
  });

  it("puts initial focus on Copy address", async () => {
    render(<HostMcpDialog open onClose={() => undefined} hasProject />);
    const copyUrl = screen.getByRole("button", { name: "Copy address" });
    await waitFor(() => expect(document.activeElement).toBe(copyUrl));
  });

  it.each([
    ["Connection address", () => localHostMcpUrl()],
    ["JSON configuration", () => mcpClientSnippet(localHostMcpUrl())],
  ])("selects the whole %s on focus", (label, value) => {
    render(<HostMcpDialog open onClose={() => undefined} hasProject />);
    const field = screen.getByLabelText(label) as
      | HTMLInputElement
      | HTMLTextAreaElement;
    field.setSelectionRange(0, 0);
    fireEvent.focus(field);
    expect(field.selectionStart).toBe(0);
    expect(field.selectionEnd).toBe(value().length);
  });

  it.each([
    ["Connection address", () => localHostMcpUrl()],
    ["JSON configuration", () => mcpClientSnippet(localHostMcpUrl())],
  ])("selects the whole %s again on click", (label, value) => {
    render(<HostMcpDialog open onClose={() => undefined} hasProject />);
    const field = screen.getByLabelText(label) as
      | HTMLInputElement
      | HTMLTextAreaElement;
    field.setSelectionRange(2, 2);
    fireEvent.click(field);
    expect(field.selectionStart).toBe(0);
    expect(field.selectionEnd).toBe(value().length);
  });

  describe("status timer", () => {
    beforeEach(() => vi.useFakeTimers());
    afterEach(() => vi.useRealTimers());

    async function click(name: string) {
      await act(async () => {
        fireEvent.click(screen.getByRole("button", { name }));
      });
    }

    it.each([
      ["Copy address", "Copied address"],
      ["Copy JSON", "Copied JSON"],
    ])(
      "clears the label and the status together after 2 s (%s)",
      async (name, text) => {
        render(<HostMcpDialog open onClose={() => undefined} hasProject />);
        await click(name);
        expect(screen.getByText(text)).toBeTruthy();
        expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy();
        act(() => {
          vi.advanceTimersByTime(1999);
        });
        expect(screen.getByText(text)).toBeTruthy();
        act(() => {
          vi.advanceTimersByTime(1);
        });
        expect(screen.queryByText(text)).toBeNull();
        expect(screen.queryByRole("button", { name: "Copied" })).toBeNull();
        expect(screen.getByRole("button", { name })).toBeTruthy();
      },
    );

    it("restarts the 2 s window on a second copy", async () => {
      render(<HostMcpDialog open onClose={() => undefined} hasProject />);
      await click("Copy address");
      act(() => {
        vi.advanceTimersByTime(1500);
      });
      await click("Copy JSON");
      expect(screen.getByText("Copied JSON")).toBeTruthy();
      act(() => {
        vi.advanceTimersByTime(1500);
      });
      expect(screen.getByText("Copied JSON")).toBeTruthy();
      act(() => {
        vi.advanceTimersByTime(500);
      });
      expect(screen.queryByText("Copied JSON")).toBeNull();
    });

    it("drops the Copied label and its timer when a later copy fails", async () => {
      const writeText = vi
        .fn()
        .mockResolvedValueOnce(undefined)
        .mockRejectedValueOnce(new Error("denied"));
      Object.defineProperty(navigator, "clipboard", {
        configurable: true,
        value: { writeText },
      });
      render(<HostMcpDialog open onClose={() => undefined} hasProject />);
      await click("Copy address");
      expect(screen.getByRole("button", { name: "Copied" })).toBeTruthy();
      await click("Copy JSON");
      expect(screen.getByText(COPY_FAILED_MESSAGE)).toBeTruthy();
      expect(screen.queryByRole("button", { name: "Copied" })).toBeNull();
      expect(screen.queryByText("Copied address")).toBeNull();
      act(() => {
        vi.advanceTimersByTime(2500);
      });
      expect(screen.getByText(COPY_FAILED_MESSAGE)).toBeTruthy();
    });

    it("keeps a failure message on screen", async () => {
      Object.defineProperty(navigator, "clipboard", {
        configurable: true,
        value: { writeText: vi.fn().mockRejectedValue(new Error("x")) },
      });
      render(<HostMcpDialog open onClose={() => undefined} hasProject />);
      await click("Copy address");
      act(() => {
        vi.advanceTimersByTime(10_000);
      });
      expect(screen.getByText(COPY_FAILED_MESSAGE)).toBeTruthy();
    });
  });

  it("clears copy status when the dialog is closed", async () => {
    const { rerender } = render(
      <HostMcpDialog open onClose={() => undefined} hasProject />,
    );
    fireEvent.click(screen.getByRole("button", { name: "Copy address" }));
    expect(await screen.findByText("Copied address")).toBeTruthy();
    rerender(
      <HostMcpDialog open={false} onClose={() => undefined} hasProject />,
    );
    rerender(<HostMcpDialog open onClose={() => undefined} hasProject />);
    expect(screen.queryByText("Copied address")).toBeNull();
    expect(screen.getByRole("button", { name: "Copy address" })).toBeTruthy();
  });

  it.each([true, false])(
    "ignores a copy settled after close and reopen (success: %s)",
    async (succeeds) => {
      const pending: { resolve: () => void; reject: (error: Error) => void }[] =
        [];
      const writeText = vi
        .fn()
        .mockImplementationOnce(
          () =>
            new Promise<void>((resolve, reject) =>
              pending.push({ resolve, reject }),
            ),
        )
        .mockResolvedValueOnce(undefined);
      Object.defineProperty(navigator, "clipboard", {
        configurable: true,
        value: { writeText },
      });
      const { rerender } = render(
        <HostMcpDialog open onClose={() => undefined} hasProject />,
      );
      fireEvent.click(screen.getByRole("button", { name: "Copy address" }));
      await waitFor(() => expect(pending).toHaveLength(1));
      rerender(
        <HostMcpDialog open={false} onClose={() => undefined} hasProject />,
      );
      rerender(<HostMcpDialog open onClose={() => undefined} hasProject />);
      await act(async () => {
        if (succeeds) pending[0]!.resolve();
        else pending[0]!.reject(new Error("Old copy failed"));
      });
      expect(screen.queryByText("Copied address")).toBeNull();
      expect(screen.queryByText(COPY_FAILED_MESSAGE)).toBeNull();
      expect(screen.queryAllByRole("alert")).toHaveLength(0);
      fireEvent.click(screen.getByRole("button", { name: "Copy address" }));
      expect(await screen.findByText("Copied address")).toBeVisible();
      expect(writeText).toHaveBeenCalledTimes(2);
    },
  );

  describe("announcement structure (roles and DOM only; no screen reader)", () => {
    function statusNode(): HTMLElement {
      const node = document.querySelector<HTMLElement>(".share-dialog-status");
      if (!node) throw new Error("status element is not mounted");
      return node;
    }

    function useClipboard(writeText: () => Promise<void>) {
      Object.defineProperty(navigator, "clipboard", {
        configurable: true,
        value: { writeText: vi.fn(writeText) },
      });
    }

    it("mounts one empty polite status before any click", () => {
      render(<HostMcpDialog open onClose={() => undefined} hasProject />);
      const node = statusNode();
      expect(node.getAttribute("role")).toBe("status");
      expect(node.getAttribute("aria-live")).toBe("polite");
      expect(node.getAttribute("aria-atomic")).toBe("true");
      expect(node.textContent).toBe("");
      expect(screen.queryAllByRole("alert")).toHaveLength(0);
    });

    it("puts the success text in that same node and no alert", async () => {
      render(<HostMcpDialog open onClose={() => undefined} hasProject />);
      const before = statusNode();
      fireEvent.click(screen.getByRole("button", { name: "Copy address" }));
      await screen.findByText("Copied address");
      expect(statusNode()).toBe(before);
      expect(before.textContent).toBe("Copied address");
      expect(screen.queryAllByRole("alert")).toHaveLength(0);
    });

    it("keeps the same status node after the 2 s window", async () => {
      vi.useFakeTimers();
      try {
        render(<HostMcpDialog open onClose={() => undefined} hasProject />);
        const before = statusNode();
        await act(async () => {
          fireEvent.click(screen.getByRole("button", { name: "Copy address" }));
        });
        expect(before.textContent).toBe("Copied address");
        act(() => {
          vi.advanceTimersByTime(2000);
        });
        expect(statusNode()).toBe(before);
        expect(before.textContent).toBe("");
      } finally {
        vi.useRealTimers();
      }
    });

    it("announces a failure as exactly one alert outside any live ancestor", async () => {
      useClipboard(() => Promise.reject(new Error("denied")));
      const { baseElement } = render(
        <HostMcpDialog open onClose={() => undefined} hasProject />,
      );
      const copyUrl = screen.getByRole("button", { name: "Copy address" });
      copyUrl.focus();
      fireEvent.click(copyUrl);
      const alert = await screen.findByRole("alert");
      expect(screen.getAllByRole("alert")).toHaveLength(1);
      expect(alert.textContent).toBe(COPY_FAILED_MESSAGE);
      expect(alert.closest("[aria-live]")).toBeNull();
      expect(alert.closest('[role="status"]')).toBeNull();
      expect(statusNode().textContent).toBe("");
      const live = baseElement.querySelectorAll("[role=alert],[aria-live]");
      expect(live).toHaveLength(3);
      for (const a of live) {
        for (const b of live) {
          if (a !== b) expect(a.contains(b)).toBe(false);
        }
      }
      expect(document.activeElement).toBe(copyUrl);
      await expectNoA11yViolations(baseElement);
    });

    it("keeps focus on the pressed button after a success", async () => {
      render(<HostMcpDialog open onClose={() => undefined} hasProject />);
      const snippet = screen.getByRole("button", { name: "Copy JSON" });
      snippet.focus();
      fireEvent.click(snippet);
      await screen.findByText("Copied JSON");
      expect(document.activeElement).toBe(snippet);
    });

    it("empties the status before a repeat identical success speaks again", async () => {
      render(<HostMcpDialog open onClose={() => undefined} hasProject />);
      const node = statusNode();
      const seen: string[] = [];
      const observer = new MutationObserver(() => {
        seen.push(node.textContent ?? "");
      });
      observer.observe(node, {
        childList: true,
        characterData: true,
        subtree: true,
      });
      const copyUrl = screen.getByRole("button", { name: "Copy address" });
      fireEvent.click(copyUrl);
      await waitFor(() => expect(node.textContent).toBe("Copied address"));
      await act(async () => {
        await Promise.resolve();
      });
      fireEvent.click(copyUrl);
      await waitFor(() => expect(seen).toContain(""));
      await waitFor(() => expect(seen.at(-1)).toBe("Copied address"));
      observer.disconnect();
      expect(seen).toEqual(["Copied address", "", "Copied address"]);
      expect(statusNode()).toBe(node);
    });

    it("drops a stale Copied status when an earlier overlapping copy fails", async () => {
      vi.useFakeTimers();
      try {
        let rejectFirst: (error: Error) => void = () => undefined;
        const writeText = vi
          .fn()
          .mockImplementationOnce(
            () =>
              new Promise<void>((_resolve, reject) => {
                rejectFirst = reject;
              }),
          )
          .mockResolvedValueOnce(undefined);
        Object.defineProperty(navigator, "clipboard", {
          configurable: true,
          value: { writeText },
        });
        render(<HostMcpDialog open onClose={() => undefined} hasProject />);
        await act(async () => {
          fireEvent.click(screen.getByRole("button", { name: "Copy address" }));
        });
        await act(async () => {
          fireEvent.click(screen.getByRole("button", { name: "Copy JSON" }));
        });
        expect(statusNode().textContent).toBe("Copied JSON");
        await act(async () => {
          rejectFirst(new Error("denied"));
        });
        act(() => {
          vi.advanceTimersByTime(10_000);
        });
        expect(screen.getAllByRole("alert")).toHaveLength(1);
        expect(statusNode().textContent).toBe("");
        expect(screen.queryByRole("button", { name: "Copied" })).toBeNull();
      } finally {
        vi.useRealTimers();
      }
    });

    describe("failure lifecycle", () => {
      beforeEach(() => vi.useFakeTimers());
      afterEach(() => vi.useRealTimers());

      async function click(name: string) {
        await act(async () => {
          fireEvent.click(screen.getByRole("button", { name }));
        });
      }

      it("keeps the alert past 2 s, removes it on a later success, and re-inserts it on a repeat failure", async () => {
        const writeText = vi
          .fn()
          .mockRejectedValueOnce(new Error("a"))
          .mockRejectedValueOnce(new Error("b"))
          .mockResolvedValueOnce(undefined);
        Object.defineProperty(navigator, "clipboard", {
          configurable: true,
          value: { writeText },
        });
        render(<HostMcpDialog open onClose={() => undefined} hasProject />);
        await click("Copy address");
        const first = screen.getByRole("alert");
        act(() => {
          vi.advanceTimersByTime(5000);
        });
        expect(screen.getByRole("alert")).toBe(first);
        await click("Copy address");
        const second = screen.getByRole("alert");
        expect(second).not.toBe(first);
        expect(second.isConnected).toBe(true);
        expect(first.isConnected).toBe(false);
        expect(second.textContent).toBe(COPY_FAILED_MESSAGE);
        expect(screen.getAllByRole("alert")).toHaveLength(1);
        await click("Copy address");
        expect(screen.queryAllByRole("alert")).toHaveLength(0);
        expect(statusNode().textContent).toBe("Copied address");
      });

      it("clears the alert and the status when the dialog closes and reopens", async () => {
        Object.defineProperty(navigator, "clipboard", {
          configurable: true,
          value: { writeText: vi.fn().mockRejectedValue(new Error("x")) },
        });
        const { rerender } = render(
          <HostMcpDialog open onClose={() => undefined} hasProject />,
        );
        await click("Copy address");
        expect(screen.getAllByRole("alert")).toHaveLength(1);
        rerender(
          <HostMcpDialog open={false} onClose={() => undefined} hasProject />,
        );
        rerender(<HostMcpDialog open onClose={() => undefined} hasProject />);
        expect(screen.queryAllByRole("alert")).toHaveLength(0);
        expect(statusNode().textContent).toBe("");
      });
    });
  });

  it("warns when no episode is open", async () => {
    const { baseElement: container } = render(
      <HostMcpDialog open onClose={() => undefined} hasProject={false} />,
    );
    expect(
      await screen.findByText(
        "Open an episode first. Your AI app has nothing to work on until you do.",
      ),
    ).toBeTruthy();
    await expectNoA11yViolations(container);
  });
});

describe("HostMcpDialog last-used line", () => {
  const FAKE = [
    "setTimeout",
    "clearTimeout",
    "setInterval",
    "clearInterval",
    "performance",
    "Date",
  ] as const;

  beforeEach(() => {
    vi.useFakeTimers({ toFake: [...FAKE] });
    activityMock.mockReset();
    activityMock.mockResolvedValue(NEVER);
    Object.defineProperty(navigator, "clipboard", {
      configurable: true,
      value: { writeText: vi.fn().mockResolvedValue(undefined) },
    });
  });
  afterEach(() => vi.useRealTimers());

  const used = (age_seconds: number) => ({
    mounted: true,
    last_request_at: "2026-01-01T00:00:00Z",
    age_seconds,
  });
  const NEVER_ANSWERS = () => new Promise<never>(() => undefined);

  async function openDialog(
    extra: Partial<Parameters<typeof HostMcpDialog>[0]> = {},
  ) {
    const view = render(
      <HostMcpDialog open onClose={() => undefined} hasProject {...extra} />,
    );
    await act(async () => {});
    return view;
  }
  async function advance(ms: number) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(ms);
    });
  }
  const line = () =>
    document.querySelector<HTMLElement>(".host-mcp-activity")!.textContent;
  const live = () =>
    document.querySelector<HTMLElement>(".host-mcp-activity-live")!;

  it("says nothing while the first answer is pending", async () => {
    activityMock.mockImplementation(NEVER_ANSWERS);
    await openDialog();
    expect(line()).toBe("");
    expect(live().textContent).toBe("");
  });

  it("says no app has used the address yet", async () => {
    await openDialog();
    expect(line()).toBe(
      "No app has used this address since ShareCut Studio started.",
    );
  });

  it.each([
    [0, "An app used this address just now."],
    [59, "An app used this address just now."],
    [60, "An app used this address 1 minute ago."],
    [125, "An app used this address 2 minutes ago."],
    [600, "An app used this address 10 minutes ago."],
    [601, "Last used 10 minutes ago."],
    [3599, "Last used 59 minutes ago."],
    [3600, "Last used 1 hour ago."],
    [7300, "Last used 2 hours ago."],
    [86_400, "Last used 1 day ago."],
    [3 * 86_400, "Last used 3 days ago."],
  ])("reads %i s as %s", async (age, expected) => {
    activityMock.mockResolvedValue(used(age));
    await openDialog();
    expect(line()).toBe(expected);
  });

  it("counts up and turns neutral past 10 minutes with no new answer", async () => {
    activityMock.mockResolvedValueOnce(used(590));
    activityMock.mockImplementation(NEVER_ANSWERS);
    await openDialog();
    expect(line()).toBe("An app used this address 9 minutes ago.");
    expect(live().textContent).toBe("");
    await advance(15_000);
    expect(line()).toBe("Last used 10 minutes ago.");
    expect(live().textContent).toBe("Last used 10 minutes ago.");
    await advance(2000);
    expect(live().textContent).toBe("");
  });

  it("does not announce the first answer or a minute ticking over", async () => {
    activityMock.mockResolvedValueOnce(used(50));
    activityMock.mockImplementation(NEVER_ANSWERS);
    await openDialog();
    expect(live().textContent).toBe("");
    const seen: string[] = [];
    const observer = new MutationObserver(() =>
      seen.push(live().textContent ?? ""),
    );
    observer.observe(live(), {
      childList: true,
      characterData: true,
      subtree: true,
    });
    await advance(30_000);
    observer.disconnect();
    expect(line()).toBe("An app used this address 1 minute ago.");
    expect(seen).toEqual([]);
  });

  it("announces when the kind changes, once, and leaves the copy status alone", async () => {
    activityMock.mockResolvedValueOnce(NEVER);
    activityMock.mockResolvedValue(used(1));
    await openDialog();
    await act(async () => {
      fireEvent.click(screen.getByRole("button", { name: "Copy address" }));
    });
    expect(document.querySelector(".share-dialog-status")!.textContent).toBe(
      "Copied address",
    );
    await advance(3000);
    expect(live().textContent).toBe("An app used this address just now.");
    expect(document.querySelector(".share-dialog-status")!.textContent).toBe(
      "",
    );
    await advance(2000);
    expect(live().textContent).toBe("");
  });

  it("says it could not check when a read fails, once, and keeps checking", async () => {
    activityMock.mockResolvedValueOnce(used(5));
    activityMock.mockRejectedValue(new ApiError("down", "network_error"));
    await openDialog();
    expect(line()).toBe("An app used this address just now.");
    await advance(ACTIVITY_POLL_MS);
    expect(line()).toBe(READ_FAILED);
    expect(live()).toHaveTextContent(READ_FAILED);
    await advance(2500);
    expect(live().textContent).toBe("");
    await advance(ACTIVITY_POLL_MS * 2);
    expect(line()).toBe(READ_FAILED);
    expect(live().textContent).toBe("");
    expect(activityMock.mock.calls.length).toBeGreaterThan(3);
  });

  it("replaces the could-not-check line with the next good read", async () => {
    activityMock.mockResolvedValueOnce(used(5));
    activityMock.mockRejectedValueOnce(new ApiError("down", "network_error"));
    activityMock.mockResolvedValue(used(5));
    await openDialog();
    await advance(ACTIVITY_POLL_MS);
    expect(line()).toBe(READ_FAILED);
    await advance(ACTIVITY_POLL_MS);
    expect(line()).toBe("An app used this address just now.");
  });

  it("treats a timed-out read as a failed check: it says so and keeps checking", async () => {
    activityMock.mockResolvedValueOnce(used(5));
    activityMock.mockRejectedValueOnce(
      new DOMException("The host didn't answer.", "TimeoutError"),
    );
    activityMock.mockResolvedValue(used(65));
    await openDialog();
    await advance(3000);
    expect(line()).toBe(READ_FAILED);
    await advance(3000);
    expect(line()).toBe("An app used this address 1 minute ago.");
  });

  it("says it could not check when the first read fails", async () => {
    activityMock.mockRejectedValue(new Error("bad shape"));
    await openDialog();
    expect(line()).toBe(READ_FAILED);
    expect(live()).toHaveTextContent(READ_FAILED);
  });

  it.each([401, 403, 404])("stops asking after a %i", async (status) => {
    activityMock.mockRejectedValue(new ApiError("no", null, status));
    await openDialog();
    const calls = activityMock.mock.calls.length;
    await advance(12_000);
    expect(activityMock.mock.calls.length).toBe(calls);
    expect(line()).toBe("");
  });

  it.each([401, 403, 404])(
    "clears the old activity reading and stops asking after a %i",
    async (status) => {
      activityMock.mockResolvedValueOnce(used(5));
      activityMock.mockRejectedValueOnce(new ApiError("no", null, status));
      await openDialog();
      expect(line()).toBe("An app used this address just now.");
      await advance(ACTIVITY_POLL_MS);
      expect(line()).toBe("");
      expect(live().textContent).toBe("");
      const calls = activityMock.mock.calls.length;
      await advance(120_000);
      expect(activityMock.mock.calls.length).toBe(calls);
      expect(line()).toBe("");
    },
  );

  describe("when the host cannot accept connections", () => {
    beforeEach(() => {
      activityMock.mockResolvedValue({
        mounted: false,
        last_request_at: null,
        age_seconds: null,
      });
    });

    it("explains, drops the steps, fields and footer, and keeps the link", async () => {
      await openDialog();
      expect(screen.getByText(UNAVAILABLE_MESSAGE)).toBeTruthy();
      expect(document.querySelector(".host-mcp-steps")).toBeNull();
      expect(screen.queryByLabelText("Connection address")).toBeNull();
      expect(screen.queryByText("Use a configuration file")).toBeNull();
      expect(screen.queryByRole("button", { name: /Copy/ })).toBeNull();
      expect(screen.getByRole("link", { name: /Setup guide/ })).toBeTruthy();
      expect(line()).toBe("");
    });

    it("moves focus to the explanation instead of losing it, and stops asking", async () => {
      let answer: (v: unknown) => void = () => undefined;
      activityMock.mockImplementationOnce(
        () => new Promise((resolve) => (answer = resolve)) as never,
      );
      render(<HostMcpDialog open onClose={() => undefined} hasProject />);
      const copy = screen.getByRole("button", { name: "Copy address" });
      act(() => copy.focus());
      expect(document.activeElement).toBe(copy);
      await act(async () =>
        answer({ mounted: false, last_request_at: null, age_seconds: null }),
      );
      expect(document.activeElement).toBe(
        screen.getByText(UNAVAILABLE_MESSAGE),
      );
      expect(live().textContent).toBe("");
      const calls = activityMock.mock.calls.length;
      await advance(12_000);
      expect(activityMock.mock.calls.length).toBe(calls);
    });

    it("does not announce itself as the first answer", async () => {
      await openDialog();
      expect(live().textContent).toBe("");
    });

    it("is axe-clean", async () => {
      vi.useRealTimers();
      const { baseElement } = await openDialog();
      await expectNoA11yViolations(baseElement);
    });
  });

  it.each(["Close", "Setup guide"])(
    "announces a move to unavailable without moving focus from %s",
    async (name) => {
      activityMock.mockResolvedValueOnce(NEVER);
      activityMock.mockResolvedValue({
        mounted: false,
        last_request_at: null,
        age_seconds: null,
      });
      await openDialog();
      const control =
        name === "Close"
          ? screen.getByRole("button", { name })
          : screen.getByRole("link", { name: /Setup guide/ });
      act(() => control.focus());
      await advance(ACTIVITY_POLL_MS);
      expect(control).toHaveFocus();
      expect(live()).toHaveTextContent(UNAVAILABLE_MESSAGE);
    },
  );

  it("asks nothing while closed, and starts blank when reopened", async () => {
    const { rerender } = render(
      <HostMcpDialog open={false} onClose={() => undefined} hasProject />,
    );
    await advance(10_000);
    expect(activityMock).not.toHaveBeenCalled();
    activityMock.mockResolvedValueOnce(used(5));
    rerender(<HostMcpDialog open onClose={() => undefined} hasProject />);
    await act(async () => {});
    expect(line()).toBe("An app used this address just now.");
    rerender(
      <HostMcpDialog open={false} onClose={() => undefined} hasProject />,
    );
    activityMock.mockImplementation(NEVER_ANSWERS);
    rerender(<HostMcpDialog open onClose={() => undefined} hasProject />);
    await act(async () => {});
    expect(line()).toBe("");
  });

  it("drops the discarded StrictMode read and keeps one polling cadence", async () => {
    let finishDiscarded: (answer: ReturnType<typeof used>) => void = () =>
      undefined;
    activityMock
      .mockImplementationOnce(
        () => new Promise((resolve) => (finishDiscarded = resolve)),
      )
      .mockResolvedValue(NEVER);
    render(
      <StrictMode>
        <HostMcpDialog open onClose={() => undefined} hasProject />
      </StrictMode>,
    );
    await act(async () => {});
    expect(activityMock).toHaveBeenCalledTimes(2);
    expect(first(first(activityMock.mock.calls))?.aborted).toBe(true);
    expect(first(at(activityMock.mock.calls, 1))?.aborted).toBe(false);

    await act(async () => finishDiscarded(used(0)));
    expect(line()).toBe(
      "No app has used this address since ShareCut Studio started.",
    );
    await advance(ACTIVITY_POLL_MS);
    expect(activityMock).toHaveBeenCalledTimes(3);
  });

  it("drops an answer that lands after the dialog closed", async () => {
    let finish: (v: ReturnType<typeof used>) => void = () => undefined;
    activityMock.mockImplementationOnce(
      () => new Promise((resolve) => (finish = resolve)),
    );
    const { rerender } = await openDialog();
    rerender(
      <HostMcpDialog open={false} onClose={() => undefined} hasProject />,
    );
    activityMock.mockImplementation(NEVER_ANSWERS);
    rerender(<HostMcpDialog open onClose={() => undefined} hasProject />);
    await act(async () => finish(used(5)));
    expect(line()).toBe("");
  });

  it("does not ask when given a fixed address or a fixed answer", async () => {
    const first = await openDialog({ mcpUrl: "http://127.0.0.1:8765/mcp" });
    await advance(10_000);
    expect(activityMock).not.toHaveBeenCalled();
    first.unmount();
    await openDialog({ activityPreview: used(125) });
    await advance(10_000);
    expect(activityMock).not.toHaveBeenCalled();
    expect(line()).toBe("An app used this address 2 minutes ago.");
  });

  it("keeps the config behind a closed disclosure that closes again on reopen", async () => {
    const { rerender } = await openDialog();
    const details = () =>
      document.querySelector<HTMLDetailsElement>(".host-mcp-config")!;
    expect(details().open).toBe(false);
    expect(details().querySelector("summary")!.textContent).toBe(
      "Use a configuration file",
    );
    act(() => {
      details().open = true;
    });
    expect(details().open).toBe(true);
    rerender(
      <HostMcpDialog open={false} onClose={() => undefined} hasProject />,
    );
    rerender(<HostMcpDialog open onClose={() => undefined} hasProject />);
    await act(async () => {});
    expect(details().open).toBe(false);
  });

  it("has one setup link that opens in a new tab and says so", async () => {
    await openDialog();
    const link = screen.getByRole("link", { name: /Setup guide/ });
    expect(screen.getAllByRole("link")).toHaveLength(1);
    expect(link.getAttribute("href")).toBe(MCP_SETUP_GUIDE_URL);
    expect(link.getAttribute("target")).toBe("_blank");
    expect(link.getAttribute("rel")).toBe("noopener noreferrer");
    expect(link.textContent).toContain("opens in a new tab");
    expect(MCP_SETUP_GUIDE_URL).toBe(
      "https://docs.sharecut.studio/#/mcp-setup",
    );
  });

  it("names no app and never says connected, in any state", async () => {
    const forbidden =
      /cursor|claude|figma|chatgpt|codex|windsurf|vs ?code|copilot|gemini|connected|online|live\b/i;
    for (const answer of [
      NEVER,
      used(5),
      used(900),
      { mounted: false, last_request_at: null, age_seconds: null },
    ]) {
      activityMock.mockResolvedValue(answer);
      const { baseElement, unmount } = await openDialog();
      const copy = (baseElement.textContent ?? "").replace(/"sharecut"/g, "");
      expect(copy).not.toMatch(forbidden);
      unmount();
    }
  });

  it("is axe-clean with the disclosure closed and open", async () => {
    vi.useRealTimers();
    const { baseElement } = await openDialog();
    await expectNoA11yViolations(baseElement);
    act(() => {
      document.querySelector<HTMLDetailsElement>(".host-mcp-config")!.open =
        true;
    });
    await expectNoA11yViolations(baseElement);
  });
});

setProjectAnnotations(preview);

const previewUrl = "http://127.0.0.1:8765/mcp";

function stubClipboard(writeText: () => Promise<void>): () => void {
  const original = Object.getOwnPropertyDescriptor(navigator, "clipboard");
  Object.defineProperty(navigator, "clipboard", {
    configurable: true,
    value: { writeText },
  });
  return () => {
    if (original) Object.defineProperty(navigator, "clipboard", original);
    else Reflect.deleteProperty(navigator, "clipboard");
  };
}

async function openDialog(canvasElement: HTMLElement) {
  const dialog = await openDialogViaLauncher(
    canvasElement,
    "Open agent connection",
    "Connect agent",
  );
  await waitFor(() => expect(dialog).toBeVisible());
  return dialog;
}

async function show(
  story: (typeof stories)[Exclude<keyof typeof stories, "default">],
) {
  const Story = composeStory({ ...story, play: undefined }, stories.default);
  const canvasElement = document.body.appendChild(
    document.createElement("div"),
  );
  await Story.run({ canvasElement });
  return {
    canvasElement,
    args: Story.args as NonNullable<typeof stories.default.args> &
      Record<string, unknown>,
  };
}

describe("HostMcpDialog stories", () => {
  it("ready story", async () => {
    const { args, canvasElement } = await show(stories.Ready);
    const dialog = await openDialogViaLauncher(
      canvasElement,
      "Open agent connection",
      "Connect agent",
    );
    expect(within(dialog).getByLabelText("Connection address")).toHaveValue(
      previewUrl,
    );
    expect(within(dialog).getByLabelText("JSON configuration")).toHaveValue(
      mcpClientSnippet(previewUrl),
    );
    expect(args.onClose).not.toHaveBeenCalled();
  });

  it("copy failed story", async () => {
    const { canvasElement } = await show(stories.CopyFailed);
    const restore = stubClipboard(() =>
      Promise.reject(new DOMException("denied", "NotAllowedError")),
    );
    try {
      const dialog = await openDialogViaLauncher(
        canvasElement,
        "Open agent connection",
        "Connect agent",
      );
      await waitFor(() => expect(dialog).toBeVisible());
      fireEvent.click(
        within(dialog).getByRole("button", { name: "Copy JSON" }),
      );
      await waitFor(() =>
        expect(within(dialog).getByText(COPY_FAILED_MESSAGE)).toBeVisible(),
      );
      expect(within(dialog).queryByText(/denied/)).toBeNull();
    } finally {
      restore();
    }
  });

  it("no episode story", async () => {
    const { canvasElement } = await show(stories.NoEpisode);
    const dialog = await openDialogViaLauncher(
      canvasElement,
      "Open agent connection",
      "Connect agent",
    );
    await waitFor(() =>
      expect(within(dialog).getByText(/Open an episode first/)).toBeVisible(),
    );
  });

  it("phone story", async () => {
    const { canvasElement } = await show(stories.Phone);
    const dialog = await openDialogViaLauncher(
      canvasElement,
      "Open agent connection",
      "Connect agent",
    );
    await waitFor(() => expect(dialog).toBeVisible());
  });

  it("never used story", async () => {
    const { canvasElement } = await show(stories.NeverUsed);
    const dialog = await openDialog(canvasElement);
    await waitFor(() =>
      expect(
        within(dialog).getByText(
          "No app has used this address since ShareCut Studio started.",
        ),
      ).toBeVisible(),
    );
  });

  it("used just now story", async () => {
    const { canvasElement } = await show(stories.UsedJustNow);
    const dialog = await openDialog(canvasElement);
    await waitFor(() =>
      expect(
        within(dialog).getByText("An app used this address just now."),
      ).toBeVisible(),
    );
  });

  it("used minutes ago story", async () => {
    const { canvasElement } = await show(stories.UsedMinutesAgo);
    const dialog = await openDialog(canvasElement);
    await waitFor(() =>
      expect(
        within(dialog).getByText("An app used this address 3 minutes ago."),
      ).toBeVisible(),
    );
  });

  it("last used hours ago story", async () => {
    const { canvasElement } = await show(stories.LastUsedHoursAgo);
    const dialog = await openDialog(canvasElement);
    await waitFor(() =>
      expect(within(dialog).getByText("Last used 3 hours ago.")).toBeVisible(),
    );
  });

  it("unavailable story", async () => {
    const { canvasElement } = await show(stories.Unavailable);
    const dialog = await openDialog(canvasElement);
    await waitFor(() =>
      expect(within(dialog).getByText(UNAVAILABLE_MESSAGE)).toBeVisible(),
    );
    expect(
      within(dialog).queryByRole("button", { name: "Copy address" }),
    ).toBeNull();
    expect(
      within(dialog).getByRole("link", { name: /Setup guide/ }),
    ).toBeVisible();
  });

  it("address large text story", async () => {
    const { canvasElement } = await show(stories.AddressLargeText);
    try {
      const dialog = await openDialog(canvasElement);
      const address = within(dialog).getByLabelText("Connection address");
      expect(address.tagName).toBe("TEXTAREA");
      expect(address).toHaveValue(previewUrl);
    } finally {
      document.documentElement.style.fontSize = "";
    }
  });

  it("config open story", async () => {
    const { canvasElement } = await show(stories.ConfigOpen);
    const dialog = await openDialog(canvasElement);
    const summary = within(dialog).getByText("Use a configuration file");
    expect(
      within(dialog).getByLabelText("JSON configuration"),
    ).not.toBeVisible();
    fireEvent.click(summary);
    await waitFor(() =>
      expect(within(dialog).getByLabelText("JSON configuration")).toBeVisible(),
    );
  });

  it("phone config open story", async () => {
    const { canvasElement } = await show(stories.PhoneConfigOpen);
    const dialog = await openDialog(canvasElement);
    fireEvent.click(within(dialog).getByText("Use a configuration file"));
    await waitFor(() =>
      expect(within(dialog).getByLabelText("JSON configuration")).toBeVisible(),
    );
  });
});
