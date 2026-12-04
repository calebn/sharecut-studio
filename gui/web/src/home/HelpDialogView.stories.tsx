import type { Meta, StoryObj } from "@storybook/react-vite";
import { type ComponentProps, useRef } from "react";
import { expect, fn, userEvent, within } from "storybook/test";
import type { DiagnosticsOutboxEntry } from "../api";
import { isolatedStoryParameters } from "../storybook/storyLayout";
import { DialogLauncher } from "../test/DialogLauncher";
import { openDialogByLauncher, useArgState } from "../test/storyDialog";
import {
  CREATE_LABEL,
  HelpDialogView,
  REPORT_TITLE,
  REPORTS_TITLE,
} from "./HelpDialogView";

const openDialog = (canvasElement: HTMLElement, dialogName = REPORT_TITLE) =>
  openDialogByLauncher(canvasElement, {
    launcherName: "Open help dialog",
    dialogName,
  });

const SUPPORT = "https://github.com/example/sharecut/issues";

const bundle = {
  path: "/Users/mira/Downloads/sharecut-diagnostics-2031-04-02.zip",
  filename: "sharecut-diagnostics-2031-04-02.zip",
  support_url: SUPPORT,
  size_bytes: 48_230,
  files: ["app.log", "environment.json", "pipeline.json"],
  app_version: "0.9.0",
  created_at: "2031-04-02T10:15:00Z",
};

const sampleOutboxEntries: DiagnosticsOutboxEntry[] = [
  {
    id: "outbox-000000000000000000000001",
    state: "saved",
    queued_at: "2031-04-02T10:15:00Z",
    expires_at: "2031-04-09T10:15:00Z",
    updated_at: "2031-04-02T10:15:00Z",
    app_version: "0.9.0",
    bundle_size_bytes: 48_230,
    attempts: 1,
    has_local_payload: true,
    cancelled_in_flight: false,
    can_retry: true,
    can_cancel: true,
    can_discard_local: false,
    can_delete: false,
    last_error_code: "report_relay_unavailable",
    support_reference: null,
    status_url: null,
    report_status: null,
    issue_url: null,
    accepted_at: null,
    receipt_expires_at: null,
  },
  {
    id: "outbox-000000000000000000000002",
    state: "published",
    queued_at: "2031-04-01T08:00:00Z",
    expires_at: "2031-04-08T08:00:00Z",
    updated_at: "2031-04-01T08:05:00Z",
    app_version: "0.9.0",
    bundle_size_bytes: 32_100,
    attempts: 1,
    has_local_payload: false,
    cancelled_in_flight: false,
    can_retry: false,
    can_cancel: false,
    can_discard_local: false,
    can_delete: true,
    last_error_code: null,
    support_reference: "R-7K9M-2P4Q",
    status_url: `${SUPPORT}/reports/r-41`,
    report_status: "published",
    issue_url: `${SUPPORT}/311`,
    accepted_at: "2031-04-01T08:01:00Z",
    receipt_expires_at: "2031-05-01T08:01:00Z",
  },
];

function HelpDialogPreview({
  initiallyOpen,
  ...args
}: ComponentProps<typeof HelpDialogView> & { initiallyOpen: boolean }) {
  const [description, setDescription] = useArgState(args.description);
  const [consent, setConsent] = useArgState(args.consent);
  const [step, setStep] = useArgState(args.step);
  return (
    <DialogLauncher label="Open help dialog" initiallyOpen={initiallyOpen}>
      {(open, close) => (
        <HelpDialogView
          {...args}
          open={open}
          step={step}
          onStepChange={(next) => {
            setStep(next);
            args.onStepChange(next);
          }}
          description={description}
          consent={consent}
          onClose={() => {
            close();
            args.onClose();
          }}
          onDescriptionChange={(next) => {
            setDescription(next);
            args.onDescriptionChange(next);
          }}
          onConsentChange={(next) => {
            setConsent(next);
            args.onConsentChange(next);
          }}
        />
      )}
    </DialogLauncher>
  );
}

function PopoverPreview(
  props: ComponentProps<typeof HelpDialogView> & { initiallyOpen: boolean },
) {
  const anchorRef = useRef<HTMLButtonElement>(null);
  return (
    <div style={{ minHeight: "24rem" }}>
      <button
        ref={anchorRef}
        type="button"
        data-story-anchor
        style={{ marginLeft: "var(--space-8)" }}
      >
        ShareCut app menu
      </button>
      <HelpDialogPreview {...props} anchorRef={anchorRef} />
    </div>
  );
}

const meta: Meta<typeof HelpDialogView> = {
  title: "Templates/HelpDialog",
  component: HelpDialogView,
  tags: ["autodocs"],
  parameters: { ...isolatedStoryParameters, layout: "padded" },
  args: {
    open: false,
    onClose: fn(),
    step: "report",
    onStepChange: fn(),
    onOpenShortcuts: fn(),
    onOpenGuides: fn(),
    busy: false,
    error: null,
    bundle: null,
    description: "",
    onDescriptionChange: fn(),
    consent: false,
    onConsentChange: fn(),
    submitted: null,
    reportStatus: null,
    supportReference: null,
    issueUrl: null,
    reportAvailable: true,
    issueHref: SUPPORT,
    fallbackHref: `${SUPPORT}/new?template=bug_report.yml`,
    onCreate: fn(),
    onSubmit: fn(),
    offlineOffer: false,
    queueing: false,
    onQueueOffline: fn(),
    onDiscardOfflineOffer: fn(),
    pendingReportsCount: 0,
    outboxEntries: [],
    outboxLoading: false,
    outboxError: null,
    outboxActionId: null,
    statusNotice: null,
    onRetryOutbox: fn(),
    onCancelOutbox: fn(),
    onDiscardLocalOutbox: fn(),
    onDeleteOutbox: fn(),
  },
  argTypes: { open: { control: false } },
  render: (args, context) => (
    <HelpDialogPreview {...args} initiallyOpen={context.viewMode === "story"} />
  ),
};

export default meta;
type Story = StoryObj<typeof HelpDialogView>;

export const Menu: Story = {
  args: { step: "menu" },
  play: async ({ args, canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement, "Help");
    await userEvent.click(
      within(dialog).getByRole("button", { name: /Report a problem/ }),
    );
    await expect(args.onStepChange).toHaveBeenCalledWith("report");
    const create = await within(dialog).findByRole("button", {
      name: CREATE_LABEL,
    });
    await expect(create).toHaveFocus();
    await userEvent.click(within(dialog).getByRole("button", { name: "Back" }));
    await expect(
      within(dialog).getByRole("button", { name: /Report a problem/ }),
    ).toHaveFocus();
    await userEvent.click(
      within(dialog).getByRole("button", { name: /Guides/ }),
    );
    await expect(args.onOpenGuides).toHaveBeenCalledOnce();
  },
};

export const Popover: Story = {
  args: { step: "menu" },
  render: (args, context) => (
    <PopoverPreview {...args} initiallyOpen={context.viewMode === "story"} />
  ),
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement, "Help");
    await expect(dialog).toHaveAttribute("aria-modal", "false");
    const panel = dialog.closest(".help-sheet-panel");
    const anchor = canvasElement.querySelector("[data-story-anchor]");
    if (!panel || !anchor) throw new Error("Popover panel or anchor missing");
    const rootPx = Number.parseFloat(
      getComputedStyle(document.documentElement).fontSize,
    );
    // Mirror visualViewportBox; innerWidth would also count a scrollbar.
    const vv = window.visualViewport;
    const minLeft = (vv?.offsetLeft ?? 0) + 0.5 * rootPx;
    const maxRight = minLeft + (vv?.width ?? window.innerWidth) - rootPx;
    const anchorLeft = anchor.getBoundingClientRect().left;
    const rect = panel.getBoundingClientRect();
    // The jsdom run has no layout; the browser sweep measures the placement.
    if (rect.width === 0) return;
    await expect(rect.left).toBeGreaterThanOrEqual(minLeft - 0.5);
    await expect(rect.right).toBeLessThanOrEqual(maxRight + 0.5);
    if (anchorLeft + rect.width <= maxRight) {
      await expect(rect.left).toBeCloseTo(anchorLeft, 0);
    } else {
      await expect(rect.right).toBeCloseTo(maxRight, 0);
    }
  },
};

export const Phone: Story = {
  args: { step: "menu" },
  globals: { viewport: { value: "mobile360", isRotated: false } },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement, "Help");
    await expect(
      within(dialog).getByRole("button", { name: /Shortcuts and gestures/ }),
    ).toBeVisible();
  },
};

export const Idle: Story = {
  play: async ({ args, canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement);
    await userEvent.click(
      within(dialog).getByRole("button", { name: CREATE_LABEL }),
    );
    await expect(args.onCreate).toHaveBeenCalledOnce();
    await expect(
      within(dialog).getByRole("link", { name: "Open support" }),
    ).toBeVisible();
  },
};

export const Creating: Story = {
  args: { busy: true },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement);
    await expect(
      within(dialog).getByRole("button", { name: "Exporting…" }),
    ).toBeDisabled();
  },
};

export const CreateFailed: Story = {
  args: { error: "Could not write the diagnostics zip: the disk is full." },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement);
    await expect(within(dialog).getByText(/the disk is full/)).toBeVisible();
  },
};

export const BundleReady: Story = {
  args: { bundle },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement);
    await expect(
      within(dialog).getByText(/Bundle size: 47.1 KiB/),
    ).toBeVisible();
    await expect(
      within(dialog).getByRole("button", { name: "Submit report" }),
    ).toBeDisabled();
  },
};

export const ReportPreview: Story = {
  args: { bundle },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement);
    await userEvent.click(within(dialog).getByText("Preview what's included"));
    await expect(within(dialog).getByText("app.log")).toBeVisible();
  },
};

export const ReadyToSubmit: Story = {
  args: {
    bundle,
    description: "The export stalls at 80% on the second render.",
    consent: true,
  },
  play: async ({ args, canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement);
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Submit report" }),
    );
    await expect(args.onSubmit).toHaveBeenCalledOnce();
  },
};

export const BundleOnly: Story = {
  args: { bundle, reportAvailable: false },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement);
    await expect(
      within(dialog).queryByRole("button", { name: "Submit report" }),
    ).toBeNull();
  },
};

export const ReportReceived: Story = {
  args: {
    bundle,
    description: "The export stalls at 80% on the second render.",
    consent: true,
    submitted: `${SUPPORT}/reports/r-41`,
    reportStatus: "queued",
    supportReference: "R-7K9M-2P4Q",
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement);
    await expect(
      within(dialog).getByText(/Report received\. Waiting to publish\./),
    ).toBeVisible();
    await expect(within(dialog).getByText("R-7K9M-2P4Q")).toBeVisible();
    await expect(
      within(dialog).getByRole("button", { name: "Copy reference" }),
    ).toBeVisible();
  },
};

export const Published: Story = {
  args: {
    bundle,
    description: "The export stalls at 80% on the second render.",
    consent: true,
    submitted: `${SUPPORT}/reports/r-41`,
    reportStatus: "published",
    supportReference: "R-7K9M-2P4Q",
    issueUrl: `${SUPPORT}/311`,
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement);
    await expect(within(dialog).getByText("R-7K9M-2P4Q")).toBeVisible();
    await expect(
      within(dialog).getByRole("button", { name: "Copy reference" }),
    ).toBeVisible();
    await expect(
      within(dialog).getByRole("link", { name: "Open published issue" }),
    ).toBeVisible();
    await expect(
      within(dialog).getByRole("button", { name: "Copy issue link" }),
    ).toBeVisible();
  },
};

export const PublishedLegacy: Story = {
  args: {
    bundle,
    description: "The export stalls at 80% on the second render.",
    consent: true,
    submitted: `${SUPPORT}/reports/r-41`,
    reportStatus: "published",
    supportReference: null,
    issueUrl: `${SUPPORT}/311`,
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement);
    await expect(
      within(dialog).queryByRole("button", { name: "Copy reference" }),
    ).toBeNull();
    await expect(
      within(dialog).getByRole("link", { name: "Open published issue" }),
    ).toBeVisible();
  },
};

export const PublishUncertain: Story = {
  args: {
    bundle,
    description: "The export stalls at 80% on the second render.",
    consent: true,
    submitted: `${SUPPORT}/reports/r-41`,
    reportStatus: "publish_uncertain",
    supportReference: "R-7K9M-2P4Q",
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement);
    await expect(
      within(dialog).getByText(/Publication could not be confirmed/),
    ).toBeVisible();
    await expect(
      within(dialog).getByRole("button", { name: "Copy reference" }),
    ).toBeVisible();
  },
};

export const PublicationFailed: Story = {
  args: {
    bundle,
    description: "The export stalls at 80% on the second render.",
    consent: true,
    submitted: `${SUPPORT}/reports/r-41`,
    reportStatus: "failed",
    supportReference: "R-7K9M-2P4Q",
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement);
    await expect(
      within(dialog).getByText(/Report publication failed/),
    ).toBeVisible();
    await expect(
      within(dialog).getByRole("button", { name: "Copy reference" }),
    ).toBeVisible();
  },
};

export const OfflineOffer: Story = {
  args: {
    bundle,
    description: "The export stalls at 80% on the second render.",
    consent: true,
    offlineOffer: true,
    error:
      "Report submission isn't available right now. Try again, or save the ZIP and contact support.",
  },
  play: async ({ args, canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement);
    await expect(
      within(dialog).getByText(/Send this report when ShareCut Studio/),
    ).toBeVisible();
    await userEvent.click(
      within(dialog).getByRole("button", { name: "Send when online" }),
    );
    await expect(args.onQueueOffline).toHaveBeenCalledOnce();
  },
};

export const ReportsList: Story = {
  args: {
    step: "reports",
    pendingReportsCount: 1,
    outboxEntries: sampleOutboxEntries,
  },
  play: async ({ canvasElement, viewMode }) => {
    if (viewMode === "docs") return;
    const dialog = await openDialog(canvasElement, REPORTS_TITLE);
    await expect(
      within(dialog).getByText("Saved on this computer"),
    ).toBeVisible();
    await expect(within(dialog).getByText("Published")).toBeVisible();
    await expect(within(dialog).getByText("R-7K9M-2P4Q")).toBeVisible();
  },
};
