import {
  act,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useRef, useState } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  createDiagnosticsBundle,
  type DiagnosticsBundleResult,
  fetchDiagnosticsMeta,
  fetchDiagnosticsReportStatus,
  submitDiagnosticsReport,
} from "../api";
import { useDawStore } from "../state/dawStore";
import { expectNoA11yViolations } from "../test/a11y";
import { waitForDialogFocus } from "../test/dialogFocus";
import { StatusLiveRegion } from "../ui/StatusLiveRegion";
import { ApiError } from "../utils/apiError";
import { HelpDialog } from "./HelpDialog";
import { CREATE_LABEL, REPORT_TITLE } from "./HelpDialogView";

vi.mock("../api", () => ({
  createDiagnosticsBundle: vi.fn(),
  fetchDiagnosticsMeta: vi.fn(),
  fetchDiagnosticsReportStatus: vi.fn(),
  submitDiagnosticsReport: vi.fn(),
}));

const createMock = vi.mocked(createDiagnosticsBundle);
const submitMock = vi.mocked(submitDiagnosticsReport);
const metaMock = vi.mocked(fetchDiagnosticsMeta);

beforeEach(() => {
  createMock.mockReset();
  metaMock.mockReset();
  submitMock.mockReset();
  vi.mocked(fetchDiagnosticsReportStatus).mockReset();
  vi.mocked(fetchDiagnosticsReportStatus).mockResolvedValue({
    status: "queued",
    issue_url: null,
  });
  submitMock.mockResolvedValue({
    status: "queued",
    status_url: "https://relay.example.test/api/reports/abc",
  });
  metaMock.mockResolvedValue({
    support_url: "https://support.example.test",
    report_available: true,
    privacy_url: "https://privacy.example.test",
    repository_url: "https://code.example.test/sharecut",
    release_manifest_url: "https://downloads.example.test/latest.json",
  });
});

afterEach(() => {
  vi.clearAllMocks();
});

async function renderOpenHelp() {
  const view = render(
    <HelpDialog open initialStep="report" onClose={() => undefined} />,
  );
  await waitForDialogFocus();
  return view;
}

const bundleResult: DiagnosticsBundleResult = {
  path: "/Users/ada/Downloads/sharecut-diagnostics-20260919T120000Z-ab12cd.zip",
  filename: "sharecut-diagnostics-20260919T120000Z-ab12cd.zip",
  support_url: "https://support.example.test",
  size_bytes: 12,
  files: ["report.json"],
  app_version: "1.0",
  created_at: "2026-09-26T00:00:00Z",
};

describe("HelpDialog", () => {
  it("creates a bundle, shows the path, and links to support", async () => {
    const user = userEvent.setup();
    createMock.mockResolvedValue({
      path: "/Users/ada/Downloads/sharecut-diagnostics-20260919T120000Z-ab12cd.zip",
      filename: "sharecut-diagnostics-20260919T120000Z-ab12cd.zip",
      support_url: "https://support.example.test",
      size_bytes: 12,
      files: ["report.json", "README.txt"],
      app_version: "1.0",
      created_at: "2026-09-26T00:00:00Z",
    });
    const { baseElement: container } = await renderOpenHelp();
    await waitFor(() => {
      expect(metaMock).toHaveBeenCalled();
    });
    expect(screen.getByRole("link", { name: "Open support" })).toHaveAttribute(
      "href",
      "https://support.example.test",
    );
    await expectNoA11yViolations(container);
    const create = screen.getByRole("button", {
      name: CREATE_LABEL,
    });
    expect(create).not.toHaveAttribute("aria-busy");
    await user.click(create);
    expect(await screen.findByText(/Saved to/)).toHaveTextContent(
      "sharecut-diagnostics-20260919T120000Z-ab12cd.zip",
    );
    expect(
      screen.getByText(/Saved to/).closest('[role="status"]'),
    ).toHaveAttribute("aria-live", "polite");
    expect(screen.getByText(/reveal the zip/i)).toBeInTheDocument();
    expect(screen.getByText("Preview what's included")).toBeInTheDocument();
    expect(screen.getByText("report.json")).toBeInTheDocument();
    expect(screen.getByText("README.txt")).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Submit report" }),
    ).toBeDisabled();
    await user.type(
      screen.getByLabelText("Describe the problem"),
      "Opening an episode fails",
    );
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Submit report" }));
    expect(submitMock).toHaveBeenCalledWith(
      expect.objectContaining({ consent: true }),
    );
    expect(
      await screen.findByRole("link", { name: "Check publication status" }),
    ).toHaveAttribute("href", "https://relay.example.test/api/reports/abc");
    expect(createMock).toHaveBeenCalled();
    await expectNoA11yViolations(container);
  });

  it("sets aria-busy on the create button while the bundle is in flight", async () => {
    const user = userEvent.setup();
    let finish: (value: DiagnosticsBundleResult) => void = () => undefined;
    createMock.mockImplementation(
      () =>
        new Promise((resolve) => {
          finish = resolve;
        }),
    );
    await renderOpenHelp();
    const create = screen.getByRole("button", {
      name: CREATE_LABEL,
    });
    await user.click(create);
    expect(screen.getByRole("button", { name: "Exporting…" })).toHaveAttribute(
      "aria-busy",
      "true",
    );
    finish({
      path: "/tmp/sharecut-diagnostics-20260919T120000Z-ab12cd.zip",
      filename: "sharecut-diagnostics-20260919T120000Z-ab12cd.zip",
      support_url: "https://support.example.test",
      size_bytes: 12,
      files: ["report.json", "README.txt"],
      app_version: "1.0",
      created_at: "2026-09-26T00:00:00Z",
    });
    expect(await screen.findByText(/Saved to/)).toBeInTheDocument();
  });

  it.each([
    [
      "a failed write",
      () =>
        new ApiError("disk full at /secret/path", "bundle_write_failed", 400),
      "ShareCut couldn't save the diagnostics. Check that this computer has free space, then try again.",
    ],
    [
      "a failed build",
      () => new ApiError("Traceback /secret/path", "bundle_build_failed", 500),
      "ShareCut couldn't export the diagnostics. Try again.",
    ],
    [
      "a refusal",
      () => new ApiError("Project not found: /secret/path", null, 403),
      "ShareCut couldn't export the diagnostics. Try again.",
    ],
    [
      "a thrown error",
      () => new Error("disk full at /secret/path"),
      "ShareCut couldn't export the diagnostics. Try again.",
    ],
    [
      "no answer",
      () => new ApiError("The server didn't answer.", "network_error", null),
      "ShareCut isn't answering. Check that it is still running on this computer.",
    ],
  ])(
    "says one fixed sentence when the export fails: %s",
    async (_name, failure, sentence) => {
      const user = userEvent.setup();
      metaMock.mockRejectedValue(new Error("offline"));
      createMock.mockRejectedValue(failure());
      await renderOpenHelp();
      await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
      expect(await screen.findByText(sentence)).toBeInTheDocument();
      expect(document.body.textContent).not.toContain("/secret/path");
      expect(document.body.textContent).not.toContain("disk full");
    },
  );

  const COPIED = "Issue link copied.";
  const COPY_FAILED =
    "Couldn't copy the issue link. Open the published issue to copy its address.";

  function AnchoredReport() {
    const anchorRef = useRef<HTMLButtonElement>(null);
    const message = useDawStore((state) => state.statusAnnouncement);
    const seq = useDawStore((state) => state.statusAnnouncementSeq);
    return (
      <>
        <button ref={anchorRef} type="button">
          Open help
        </button>
        <HelpDialog
          open
          anchorRef={anchorRef}
          initialStep="report"
          onClose={() => undefined}
        />
        <StatusLiveRegion message={message} seq={seq} />
      </>
    );
  }

  function copyAnnouncements(message: string) {
    return screen
      .getAllByRole("status")
      .filter((node) => node.textContent === message);
  }

  async function publishReport(
    user: ReturnType<typeof userEvent.setup>,
    anchored = false,
  ) {
    const issueUrl = "https://github.com/example/sharecut-support/issues/311";
    createMock.mockResolvedValue(bundleResult);
    vi.mocked(fetchDiagnosticsReportStatus).mockResolvedValue({
      status: "published",
      issue_url: issueUrl,
    });
    if (anchored) {
      render(<AnchoredReport />);
      await waitForDialogFocus();
    } else {
      await renderOpenHelp();
    }
    await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
    await user.type(
      await screen.findByLabelText("Describe the problem"),
      "Opening an episode fails",
    );
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Submit report" }));
    await screen.findByRole("link", { name: "Open published issue" });
    return issueUrl;
  }

  it("copies the published issue link without copying the relay status URL", async () => {
    const user = userEvent.setup();
    const issueUrl = await publishReport(user);
    await user.click(screen.getByRole("button", { name: "Copy issue link" }));
    expect(
      await screen.findByText(COPIED, { selector: "p.share-dialog-status" }),
    ).toBeVisible();
    expect(await navigator.clipboard.readText()).toBe(issueUrl);
    expect(copyAnnouncements(COPIED)).toHaveLength(1);
    expect(screen.getByRole("dialog")).toContainElement(
      copyAnnouncements(COPIED)[0],
    );
  });

  it("speaks the anchored copy result through the shell alone", async () => {
    const user = userEvent.setup();
    await publishReport(user, true);
    act(() => useDawStore.getState().announceStatus("Unrelated feedback"));
    const standing = useDawStore.getState().feedbackToast;
    expect(standing?.message).toBe("Unrelated feedback");
    await user.click(screen.getByRole("button", { name: "Copy issue link" }));
    expect(
      await screen.findByText(COPIED, { selector: "p.share-dialog-status" }),
    ).toBeVisible();
    expect(copyAnnouncements(COPIED)).toHaveLength(1);
    expect(screen.getByRole("dialog")).not.toContainElement(
      copyAnnouncements(COPIED)[0],
    );
    expect(useDawStore.getState().feedbackToast).toBe(standing);
    act(() => {
      if (standing) useDawStore.getState().dismissFeedbackToast(standing.id);
    });
  });

  it("leaves the issue link available when clipboard access fails", async () => {
    const user = userEvent.setup();
    const issueUrl = await publishReport(user);
    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValueOnce(
      new Error("Clipboard permission was denied"),
    );
    await user.click(screen.getByRole("button", { name: "Copy issue link" }));
    expect(
      await screen.findByText(COPY_FAILED, { selector: "p.inline-error" }),
    ).toBeVisible();
    expect(copyAnnouncements(COPY_FAILED)).toHaveLength(1);
    expect(
      screen.getByRole("link", { name: "Open published issue" }),
    ).toHaveAttribute("href", issueUrl);
  });

  it("drops a pending copy result when Help publishes a different issue", async () => {
    const user = userEvent.setup();
    const first = await publishReport(user);
    let finish = () => {};
    const write = vi
      .spyOn(navigator.clipboard, "writeText")
      .mockReturnValueOnce(
        new Promise<void>((resolve) => {
          finish = resolve;
        }),
      );
    await user.click(screen.getByRole("button", { name: "Copy issue link" }));
    expect(write).toHaveBeenCalledWith(first);

    const second = "https://github.com/example/sharecut-support/issues/312";
    vi.mocked(fetchDiagnosticsReportStatus).mockResolvedValue({
      status: "published",
      issue_url: second,
    });
    await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
    expect(
      screen.queryByRole("button", { name: "Copy issue link" }),
    ).toBeNull();
    await user.click(screen.getByRole("button", { name: "Submit report" }));
    expect(
      await screen.findByRole("link", { name: "Open published issue" }),
    ).toHaveAttribute("href", second);

    await act(async () => finish());
    expect(screen.queryByText(COPIED)).toBeNull();
    expect(copyAnnouncements(COPIED)).toHaveLength(0);
    await user.click(screen.getByRole("button", { name: "Copy issue link" }));
    expect(
      await screen.findByText(COPIED, { selector: "p.share-dialog-status" }),
    ).toBeVisible();
    expect(await navigator.clipboard.readText()).toBe(second);
  });

  it("submits one bundle once and resets publication for a new bundle", async () => {
    const user = userEvent.setup();
    const result = (name: string): DiagnosticsBundleResult => ({
      path: `/tmp/${name}`,
      filename: name,
      support_url: "https://support.example.test",
      size_bytes: 12,
      files: ["report.json", "README.txt"],
      app_version: "1.0",
      created_at: "2026-09-26T00:00:00Z",
    });
    createMock
      .mockResolvedValueOnce(result("report-a.zip"))
      .mockResolvedValueOnce(result("report-b.zip"));
    submitMock
      .mockResolvedValueOnce({
        status: "queued",
        status_url: "https://relay.test/api/reports/a",
      })
      .mockResolvedValueOnce({
        status: "queued",
        status_url: "https://relay.test/api/reports/b",
      });
    vi.mocked(fetchDiagnosticsReportStatus).mockImplementation(async (url) =>
      url.endsWith("/a")
        ? {
            status: "published",
            issue_url: "https://github.com/example/issues/1",
          }
        : { status: "queued", issue_url: null },
    );
    await renderOpenHelp();
    await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
    await screen.findByText(/report-a.zip/);
    await user.type(
      screen.getByLabelText("Describe the problem"),
      "Episode cannot open",
    );
    await user.click(screen.getByRole("checkbox"));
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Submit report" }),
      ).toBeEnabled(),
    );
    await user.click(screen.getByRole("button", { name: "Submit report" }));
    expect(
      await screen.findByRole("link", { name: "Open published issue" }),
    ).toHaveAttribute("href", "https://github.com/example/issues/1");
    expect(screen.getByText(/Report published/)).toBeInTheDocument();
    expect(
      screen.queryByText(/Report queued for publication/),
    ).not.toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: "Submit report" }),
    ).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Submit report" }));
    expect(submitMock).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
    await screen.findByText(/report-b.zip/);
    expect(
      screen.queryByRole("link", { name: "Open published issue" }),
    ).not.toBeInTheDocument();
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: "Submit report" }),
      ).toBeEnabled(),
    );
    await user.click(screen.getByRole("button", { name: "Submit report" }));
    await waitFor(() => expect(submitMock).toHaveBeenCalledTimes(2));
    expect(
      screen.getByRole("link", { name: "Check publication status" }),
    ).toHaveAttribute("href", "https://relay.test/api/reports/b");
    expect(vi.mocked(fetchDiagnosticsReportStatus)).toHaveBeenCalledWith(
      "https://relay.test/api/reports/b",
    );
    expect(
      screen.queryByRole("link", { name: "Open published issue" }),
    ).not.toBeInTheDocument();
  });

  it("ignores a submit completing after close and a new bundle", async () => {
    const user = userEvent.setup();
    const result = (name: string): DiagnosticsBundleResult => ({
      path: `/tmp/${name}`,
      filename: name,
      support_url: "https://support.example.test",
      size_bytes: 12,
      files: ["report.json", "README.txt"],
      app_version: "1.0",
      created_at: "2026-09-26T00:00:00Z",
    });
    createMock
      .mockResolvedValueOnce(result("report-a.zip"))
      .mockResolvedValueOnce(result("report-b.zip"));
    let finishA: (value: { status: string; status_url: string }) => void = () =>
      undefined;
    submitMock
      .mockImplementationOnce(
        () =>
          new Promise((resolve) => {
            finishA = resolve;
          }),
      )
      .mockResolvedValueOnce({
        status: "queued",
        status_url: "https://relay.test/api/reports/b",
      });
    const { rerender } = await renderOpenHelp();
    await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
    await screen.findByText(/report-a.zip/);
    await user.type(
      screen.getByLabelText("Describe the problem"),
      "Episode cannot open",
    );
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Submit report" }));
    expect(submitMock).toHaveBeenCalledTimes(1);
    rerender(<HelpDialog open={false} onClose={() => undefined} />);
    rerender(
      <HelpDialog open initialStep="report" onClose={() => undefined} />,
    );
    await waitForDialogFocus();
    await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
    await screen.findByText(/report-b.zip/);
    await user.type(
      screen.getByLabelText("Describe the problem"),
      "New bundle cannot open",
    );
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Submit report" }));
    expect(
      await screen.findByRole("link", { name: "Check publication status" }),
    ).toHaveAttribute("href", "https://relay.test/api/reports/b");
    finishA({
      status: "queued",
      status_url: "https://relay.test/api/reports/a",
    });
    await waitFor(() =>
      expect(
        screen.getByRole("link", { name: "Check publication status" }),
      ).toHaveAttribute("href", "https://relay.test/api/reports/b"),
    );
    expect(submitMock).toHaveBeenCalledTimes(2);
  });
});

describe("HelpDialog fallback", () => {
  it("prefills a GitHub issue and hides relay submission when unconfigured", async () => {
    const user = userEvent.setup();
    metaMock.mockResolvedValue({
      support_url: "https://github.com/calebn/sharecut-studio/issues",
      report_available: false,
      privacy_url: "https://example.test/privacy",
      repository_url: "https://github.com/calebn/sharecut-studio",
      release_manifest_url: null,
    });
    createMock.mockResolvedValue({
      path: "/tmp/sharecut-diagnostics-20260919T120000Z-ab12cd.zip",
      filename: "sharecut-diagnostics-20260919T120000Z-ab12cd.zip",
      support_url: "https://github.com/calebn/sharecut-studio/issues",
      size_bytes: 12,
      files: ["report.json", "README.txt"],
      app_version: "1.0",
      created_at: "2026-09-26T00:00:00Z",
    });
    await renderOpenHelp();
    await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
    fireEvent.change(screen.getByLabelText("Describe the problem"), {
      target: { value: "Episode cannot open" },
    });
    expect(
      screen.queryByRole("button", { name: "Submit report" }),
    ).not.toBeInTheDocument();
    const link = screen.getByRole("link", { name: "Open support" });
    await waitFor(() =>
      expect(link.getAttribute("href")).toContain(
        "what-happened=Episode%20cannot%20open",
      ),
    );
    expect(link.getAttribute("href")).toContain("version=1.0");
  });

  it("opens on the three-row menu and steps into the report and back", async () => {
    const user = userEvent.setup();
    const onShortcuts = vi.fn();
    const onGuides = vi.fn();
    render(
      <HelpDialog
        open
        onClose={() => undefined}
        onOpenShortcuts={onShortcuts}
        onOpenGuides={onGuides}
      />,
    );
    await waitForDialogFocus();
    const rows = within(screen.getByRole("list", { name: "Help" }))
      .getAllByRole("button")
      .map((button) => button.textContent);
    expect(rows).toEqual([
      "Shortcuts and gestures",
      "Report a problem",
      "Guides",
    ]);
    expect(screen.queryByRole("button", { name: CREATE_LABEL })).toBeNull();
    await user.click(
      screen.getByRole("button", { name: /Shortcuts and gestures/ }),
    );
    expect(onShortcuts).toHaveBeenCalledOnce();
    await user.click(screen.getByRole("button", { name: /Guides/ }));
    expect(onGuides).toHaveBeenCalledOnce();
    await user.click(screen.getByRole("button", { name: /Report a problem/ }));
    expect(
      screen.getByRole("dialog", { name: REPORT_TITLE }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: CREATE_LABEL }),
    ).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Back" }));
    expect(screen.getByRole("dialog", { name: "Help" })).toBeInTheDocument();
  });

  it("puts Back beside the report step's title and announces each step change", async () => {
    const user = userEvent.setup();
    render(<HelpDialog open onClose={() => undefined} />);
    await waitForDialogFocus();
    const announced = () =>
      screen
        .getAllByRole("status")
        .map((region) => region.textContent)
        .join("");
    expect(announced()).toBe("");
    expect(screen.queryByRole("button", { name: "Back" })).toBeNull();
    await user.click(screen.getByRole("button", { name: /Report a problem/ }));
    const title = screen.getByRole("heading", { name: REPORT_TITLE });
    const back = screen.getByRole("button", { name: "Back" });
    expect(back.parentElement).toBe(title.parentElement);
    expect(back.compareDocumentPosition(title)).toBe(
      Node.DOCUMENT_POSITION_FOLLOWING,
    );
    expect(announced()).toBe(REPORT_TITLE);
    await user.click(back);
    expect(screen.getByRole("dialog", { name: "Help" })).toBeInTheDocument();
    expect(announced()).toBe("Help");
  });

  it("reopens on the menu with no stale report step on the first commit", async () => {
    const user = userEvent.setup();
    const { rerender } = render(
      <HelpDialog open initialStep="menu" onClose={() => undefined} />,
    );
    await waitForDialogFocus();
    await user.click(screen.getByRole("button", { name: /Report a problem/ }));
    expect(
      screen.getByRole("button", { name: CREATE_LABEL }),
    ).toBeInTheDocument();
    rerender(
      <HelpDialog open={false} initialStep="menu" onClose={() => undefined} />,
    );
    rerender(<HelpDialog open initialStep="menu" onClose={() => undefined} />);
    expect(screen.queryByRole("button", { name: CREATE_LABEL })).toBeNull();
    expect(screen.getByRole("dialog", { name: "Help" })).toBeInTheDocument();
    await waitForDialogFocus();
    expect(
      screen
        .getByRole("dialog", { name: "Help" })
        .contains(document.activeElement),
    ).toBe(true);
    expect(document.activeElement).not.toHaveAccessibleName(CREATE_LABEL);
  });

  it("keeps the step and description when initialStep changes while open", async () => {
    const user = userEvent.setup();
    createMock.mockResolvedValue({
      path: "/tmp/a.zip",
      filename: "a.zip",
      support_url: "https://support.example.test",
      size_bytes: 12,
      files: ["report.json"],
      app_version: "1.0",
      created_at: "2026-09-26T00:00:00Z",
    });
    const { rerender } = render(
      <HelpDialog open initialStep="report" onClose={() => undefined} />,
    );
    await waitForDialogFocus();
    await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
    await user.type(
      await screen.findByLabelText("Describe the problem"),
      "Keeps this text",
    );
    rerender(<HelpDialog open initialStep="menu" onClose={() => undefined} />);
    expect(screen.getByLabelText("Describe the problem")).toHaveValue(
      "Keeps this text",
    );
    expect(metaMock).toHaveBeenCalledTimes(1);
  });

  it("moves focus to Create on the report step and back to the row on Back", async () => {
    const user = userEvent.setup();
    render(<HelpDialog open initialStep="menu" onClose={() => undefined} />);
    await waitForDialogFocus();
    await user.click(screen.getByRole("button", { name: /Report a problem/ }));
    await waitFor(() =>
      expect(screen.getByRole("button", { name: CREATE_LABEL })).toHaveFocus(),
    );
    await user.click(screen.getByRole("button", { name: "Back" }));
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: /Report a problem/ }),
      ).toHaveFocus(),
    );
  });

  it("closes the whole sheet on Escape from the report step", async () => {
    const user = userEvent.setup();
    const onClose = vi.fn();
    render(<HelpDialog open initialStep="report" onClose={onClose} />);
    await waitForDialogFocus();
    await user.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalledOnce();
  });

  describe.each([
    ["Escape", false, () => userEvent.keyboard("{Escape}")],
    [
      "Escape on an anchored popover",
      true,
      () => userEvent.keyboard("{Escape}"),
    ],
    [
      "an outside press on an anchored popover",
      true,
      () => userEvent.click(document.body),
    ],
  ])("dismissing with %s", (_name, anchored, dismiss) => {
    it("keeps a typed description across closing and reopening", async () => {
      createMock.mockResolvedValue(bundleResult);
      const user = userEvent.setup();
      function Harness() {
        const [open, setOpen] = useState(true);
        const anchor = useRef<HTMLButtonElement>(null);
        return (
          <>
            <button type="button" ref={anchor} onClick={() => setOpen(true)}>
              Open help
            </button>
            <HelpDialog
              open={open}
              anchorRef={anchored ? anchor : undefined}
              initialStep="menu"
              onClose={() => setOpen(false)}
            />
          </>
        );
      }
      render(<Harness />);
      await waitForDialogFocus();
      const toReport = async () => {
        await user.click(
          await screen.findByRole("button", { name: /Report a problem/ }),
        );
        await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
      };
      await toReport();
      await user.type(
        await screen.findByLabelText("Describe the problem"),
        "Opening an episode fails",
      );
      await dismiss();
      await waitFor(() =>
        expect(screen.queryByRole("dialog", { name: REPORT_TITLE })).toBeNull(),
      );
      await user.click(screen.getByRole("button", { name: "Open help" }));
      await toReport();
      expect(await screen.findByLabelText("Describe the problem")).toHaveValue(
        "Opening an episode fails",
      );
    });
  });

  it("clears the draft when the dialog closes while the accepted report is still in flight", async () => {
    const user = userEvent.setup();
    createMock.mockResolvedValue(bundleResult);
    let accept: (value: { status: string; status_url: string }) => void = () =>
      undefined;
    submitMock.mockReturnValue(
      new Promise((resolve) => {
        accept = resolve;
      }),
    );
    const { rerender } = render(
      <HelpDialog open initialStep="report" onClose={() => undefined} />,
    );
    await waitForDialogFocus();
    await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
    await user.type(
      await screen.findByLabelText("Describe the problem"),
      "Opening an episode fails",
    );
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Submit report" }));
    await waitFor(() => expect(submitMock).toHaveBeenCalledOnce());
    rerender(
      <HelpDialog
        open={false}
        initialStep="report"
        onClose={() => undefined}
      />,
    );
    await act(async () => {
      accept({ status: "queued", status_url: "https://relay.example.test/r" });
    });
    rerender(
      <HelpDialog open initialStep="report" onClose={() => undefined} />,
    );
    await user.click(await screen.findByRole("button", { name: CREATE_LABEL }));
    expect(await screen.findByLabelText("Describe the problem")).toHaveValue(
      "",
    );
  });

  it("keeps a new draft typed after a reopen when the old submit resolves late", async () => {
    const user = userEvent.setup();
    createMock.mockResolvedValue(bundleResult);
    let accept: (value: { status: string; status_url: string }) => void = () =>
      undefined;
    submitMock.mockReturnValue(
      new Promise((resolve) => {
        accept = resolve;
      }),
    );
    const { rerender } = render(
      <HelpDialog open initialStep="report" onClose={() => undefined} />,
    );
    await waitForDialogFocus();
    await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
    await user.type(
      await screen.findByLabelText("Describe the problem"),
      "Opening an episode fails",
    );
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Submit report" }));
    await waitFor(() => expect(submitMock).toHaveBeenCalledOnce());
    rerender(
      <HelpDialog
        open={false}
        initialStep="report"
        onClose={() => undefined}
      />,
    );
    rerender(
      <HelpDialog open initialStep="report" onClose={() => undefined} />,
    );
    const field = await (async () => {
      await user.click(
        await screen.findByRole("button", { name: CREATE_LABEL }),
      );
      return screen.findByLabelText("Describe the problem");
    })();
    await user.clear(field);
    await user.type(field, "A different problem");
    await act(async () => {
      accept({ status: "queued", status_url: "https://relay.example.test/r" });
    });
    expect(screen.getByLabelText("Describe the problem")).toHaveValue(
      "A different problem",
    );
  });

  it("focuses Export diagnostics when it opens straight on the report step", async () => {
    render(<HelpDialog open initialStep="report" onClose={() => undefined} />);
    await waitFor(() =>
      expect(screen.getByRole("button", { name: CREATE_LABEL })).toHaveFocus(),
    );
  });

  it("clears the description after a successful submit once the dialog is reopened", async () => {
    const user = userEvent.setup();
    createMock.mockResolvedValue(bundleResult);
    const { rerender } = render(
      <HelpDialog open initialStep="report" onClose={() => undefined} />,
    );
    await waitForDialogFocus();
    await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
    await user.type(
      await screen.findByLabelText("Describe the problem"),
      "Opening an episode fails",
    );
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Submit report" }));
    await waitFor(() => expect(submitMock).toHaveBeenCalledOnce());
    rerender(
      <HelpDialog
        open={false}
        initialStep="report"
        onClose={() => undefined}
      />,
    );
    rerender(
      <HelpDialog open initialStep="report" onClose={() => undefined} />,
    );
    await user.click(await screen.findByRole("button", { name: CREATE_LABEL }));
    expect(await screen.findByLabelText("Describe the problem")).toHaveValue(
      "",
    );
  });

  it("puts focus on the first row when it opens on the menu step", async () => {
    render(<HelpDialog open initialStep="menu" onClose={() => undefined} />);
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: /Shortcuts and gestures/ }),
      ).toHaveFocus(),
    );
  });
});

describe("HelpDialog support receipts and errors", () => {
  const REF_COPIED = "Reference copied.";
  const REF_COPY_FAILED =
    "Couldn't copy the reference. Select the reference above to copy it.";

  function copyAnnouncements(message: string) {
    return screen
      .getAllByRole("status")
      .filter((node) => node.textContent === message);
  }

  function AnchoredReceiptReport() {
    const anchorRef = useRef<HTMLButtonElement>(null);
    const message = useDawStore((state) => state.statusAnnouncement);
    const seq = useDawStore((state) => state.statusAnnouncementSeq);
    return (
      <>
        <button ref={anchorRef} type="button">
          Open help
        </button>
        <HelpDialog
          open
          anchorRef={anchorRef}
          initialStep="report"
          onClose={() => undefined}
        />
        <StatusLiveRegion message={message} seq={seq} />
      </>
    );
  }

  it("shows Report received, Waiting to publish, and Copy reference with a receipt", async () => {
    const user = userEvent.setup();
    createMock.mockResolvedValue(bundleResult);
    submitMock.mockResolvedValue({
      status: "queued",
      status_url: "https://relay.example.test/api/reports/opaque-1",
      support_reference: "R-7K9M-2P4Q",
      issue_url: null,
    });
    vi.mocked(fetchDiagnosticsReportStatus).mockResolvedValue({
      status: "queued",
      issue_url: null,
      support_reference: "R-7K9M-2P4Q",
    });

    const { baseElement: container } = await renderOpenHelp();
    await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
    await user.type(
      await screen.findByLabelText("Describe the problem"),
      "Export hangs on track two",
    );
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Submit report" }));

    expect(
      await screen.findByText(/Report received\. Waiting to publish\./),
    ).toBeVisible();
    expect(screen.getByText("R-7K9M-2P4Q")).toBeVisible();

    const copyBtn = screen.getByRole("button", { name: "Copy reference" });
    await user.click(copyBtn);
    expect(
      await screen.findByText(REF_COPIED, {
        selector: "p.share-dialog-status",
      }),
    ).toBeVisible();
    expect(await navigator.clipboard.readText()).toBe("R-7K9M-2P4Q");
    expect(copyAnnouncements(REF_COPIED)).toHaveLength(1);
    expect(screen.getByRole("dialog")).toContainElement(
      copyAnnouncements(REF_COPIED)[0],
    );
    await expectNoA11yViolations(container);
  });

  it("retains Copy reference alongside Open and Copy issue link when published", async () => {
    const user = userEvent.setup();
    const issueUrl = "https://github.com/example/sharecut-support/issues/411";
    createMock.mockResolvedValue(bundleResult);
    submitMock.mockResolvedValue({
      status: "queued",
      status_url: "https://relay.example.test/api/reports/opaque-2",
      support_reference: "R-2345-6789",
      issue_url: null,
    });
    vi.mocked(fetchDiagnosticsReportStatus).mockResolvedValue({
      status: "published",
      issue_url: issueUrl,
      support_reference: "R-2345-6789",
    });

    const { baseElement: container } = await renderOpenHelp();
    await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
    await user.type(
      await screen.findByLabelText("Describe the problem"),
      "Episode fails to open",
    );
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Submit report" }));

    expect(await screen.findByText(/Report published\./)).toBeVisible();
    expect(screen.getByText("R-2345-6789")).toBeVisible();
    expect(
      screen.getByRole("button", { name: "Copy reference" }),
    ).toBeVisible();
    expect(
      screen.getByRole("link", { name: "Open published issue" }),
    ).toHaveAttribute("href", issueUrl);
    expect(
      screen.getByRole("button", { name: "Copy issue link" }),
    ).toBeVisible();
    await expectNoA11yViolations(container);
  });

  it.each([
    [
      "publish_uncertain",
      /Publication could not be confirmed\. Check publication status later, or save the ZIP and contact support\./,
    ],
    [
      "failed",
      /Report publication failed\. Download the ZIP and contact support\./,
    ],
  ])(
    "shows actionable copy and keeps Copy reference on %s",
    async (status, pattern) => {
      const user = userEvent.setup();
      createMock.mockResolvedValue(bundleResult);
      submitMock.mockResolvedValue({
        status: "queued",
        status_url: "https://relay.example.test/api/reports/opaque-3",
        support_reference: "R-9988-7766",
        issue_url: null,
      });
      vi.mocked(fetchDiagnosticsReportStatus).mockResolvedValue({
        status,
        issue_url: null,
        support_reference: "R-9988-7766",
      });

      const { baseElement: container } = await renderOpenHelp();
      await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
      await user.type(
        await screen.findByLabelText("Describe the problem"),
        "Diagnostic upload ambiguity",
      );
      await user.click(screen.getByRole("checkbox"));
      await user.click(screen.getByRole("button", { name: "Submit report" }));

      expect(await screen.findByText(pattern)).toBeVisible();
      expect(screen.getByText("R-9988-7766")).toBeVisible();
      expect(
        screen.getByRole("button", { name: "Copy reference" }),
      ).toBeVisible();
      await expectNoA11yViolations(container);
    },
  );

  it("omits receipt and Copy reference for local-only and legacy-relay reports", async () => {
    const user = userEvent.setup();
    metaMock.mockResolvedValue({
      support_url: "https://support.example.test",
      report_available: false,
      privacy_url: "https://privacy.example.test",
      repository_url: "https://code.example.test/sharecut",
      release_manifest_url: null,
    });
    createMock.mockResolvedValue(bundleResult);
    const localView = await renderOpenHelp();
    await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
    await screen.findByText(/Saved to/);
    expect(screen.queryByText(/Report received/)).toBeNull();
    expect(screen.queryByText(/Reference:/)).toBeNull();
    expect(screen.queryByRole("button", { name: "Copy reference" })).toBeNull();
    localView.unmount();

    // Legacy relay (report_available=true, no support_reference returned).
    metaMock.mockResolvedValue({
      support_url: "https://support.example.test",
      report_available: true,
      privacy_url: "https://privacy.example.test",
      repository_url: "https://code.example.test/sharecut",
      release_manifest_url: null,
    });
    submitMock.mockResolvedValue({
      status: "queued",
      status_url: "https://relay.example.test/api/reports/legacy-1",
    });
    vi.mocked(fetchDiagnosticsReportStatus).mockResolvedValue({
      status: "queued",
      issue_url: null,
    });
    const { unmount } = await renderOpenHelp();
    const legacyDialog = screen.getByRole("dialog");
    await user.click(
      within(legacyDialog).getByRole("button", { name: CREATE_LABEL }),
    );
    await user.type(
      await within(legacyDialog).findByLabelText("Describe the problem"),
      "Legacy relay submission test",
    );
    await user.click(within(legacyDialog).getByRole("checkbox"));
    await user.click(
      within(legacyDialog).getByRole("button", { name: "Submit report" }),
    );
    expect(
      await within(legacyDialog).findByText(/Report queued for publication\./),
    ).toBeVisible();
    expect(within(legacyDialog).queryByText(/Report received/)).toBeNull();
    expect(within(legacyDialog).queryByText(/Reference:/)).toBeNull();
    expect(
      within(legacyDialog).queryByRole("button", { name: "Copy reference" }),
    ).toBeNull();
    unmount();
  });

  it("handles clipboard refusal and single anchored announcement for Copy reference", async () => {
    const user = userEvent.setup();
    createMock.mockResolvedValue(bundleResult);
    submitMock.mockResolvedValue({
      status: "queued",
      status_url: "https://relay.example.test/api/reports/opaque-4",
      support_reference: "R-4455-6677",
      issue_url: null,
    });
    vi.mocked(fetchDiagnosticsReportStatus).mockResolvedValue({
      status: "queued",
      issue_url: null,
      support_reference: "R-4455-6677",
    });

    render(<AnchoredReceiptReport />);
    await waitForDialogFocus();
    await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
    await user.type(
      await screen.findByLabelText("Describe the problem"),
      "Anchored copy test description",
    );
    await user.click(screen.getByRole("checkbox"));
    await user.click(screen.getByRole("button", { name: "Submit report" }));
    await screen.findByRole("button", { name: "Copy reference" });

    vi.spyOn(navigator.clipboard, "writeText").mockRejectedValueOnce(
      new Error("Clipboard permission denied"),
    );
    await user.click(screen.getByRole("button", { name: "Copy reference" }));
    expect(
      await screen.findByText(REF_COPY_FAILED, { selector: "p.inline-error" }),
    ).toBeVisible();
    expect(screen.getByText("R-4455-6677")).toBeVisible();
    expect(copyAnnouncements(REF_COPY_FAILED)).toHaveLength(1);
    expect(screen.getByRole("dialog")).not.toContainElement(
      copyAnnouncements(REF_COPY_FAILED)[0],
    );
  });

  it("shows plain-language errors without fabricating a receipt and keeps Submit enabled for retry", async () => {
    const user = userEvent.setup();
    createMock.mockResolvedValue(bundleResult);
    submitMock
      .mockRejectedValueOnce(
        new ApiError(
          "submission outcome could not be confirmed",
          "report_submission_ambiguous",
          504,
        ),
      )
      .mockResolvedValueOnce({
        status: "queued",
        status_url: "https://relay.example.test/api/reports/opaque-5",
        support_reference: "R-3322-4455",
        issue_url: null,
      });

    await renderOpenHelp();
    await user.click(screen.getByRole("button", { name: CREATE_LABEL }));
    await user.type(
      await screen.findByLabelText("Describe the problem"),
      "Retry after ambiguous response",
    );
    await user.click(screen.getByRole("checkbox"));

    const submitBtn = screen.getByRole("button", { name: "Submit report" });
    await user.click(submitBtn);
    expect(
      await screen.findByText(
        /Submission couldn't be confirmed\. Try submitting again to check for a receipt/,
      ),
    ).toBeVisible();
    expect(screen.queryByText(/Reference:/)).toBeNull();
    expect(submitBtn).toBeEnabled();

    await user.click(submitBtn);
    expect(await screen.findByText("R-3322-4455")).toBeVisible();
  });
});
