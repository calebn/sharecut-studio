import { composeStory, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { userEvent as storyUser } from "storybook/test";
import { describe, expect, it } from "vitest";
import preview from "../../.storybook/preview";
import { openDialogByLauncher } from "../test/storyDialog";
import { CREATE_LABEL, REPORT_TITLE, REPORTS_TITLE } from "./HelpDialogView";
import * as stories from "./HelpDialogView.stories";

setProjectAnnotations(preview);

const openDialog = (canvasElement: HTMLElement, dialogName = REPORT_TITLE) =>
  openDialogByLauncher(canvasElement, {
    launcherName: "Open help dialog",
    dialogName,
  });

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

describe("HelpDialogView stories", () => {
  it("menu story", async () => {
    const { args, canvasElement } = await show(stories.Menu);
    const dialog = await openDialog(canvasElement, "Help");
    await storyUser.click(
      within(dialog).getByRole("button", { name: /Report a problem/ }),
    );
    expect(args.onStepChange).toHaveBeenCalledWith("report");
    const create = await within(dialog).findByRole("button", {
      name: CREATE_LABEL,
    });
    expect(create).toHaveFocus();
    await storyUser.click(within(dialog).getByRole("button", { name: "Back" }));
    expect(
      within(dialog).getByRole("button", { name: /Report a problem/ }),
    ).toHaveFocus();
    await storyUser.click(
      within(dialog).getByRole("button", { name: /Guides/ }),
    );
    expect(args.onOpenGuides).toHaveBeenCalledOnce();
  });

  it("popover story", async () => {
    const { canvasElement } = await show(stories.Popover);
    const dialog = await openDialog(canvasElement, "Help");
    expect(dialog).toHaveAttribute("aria-modal", "false");
  });

  it("phone story", async () => {
    const { canvasElement } = await show(stories.Phone);
    const dialog = await openDialog(canvasElement, "Help");
    expect(
      within(dialog).getByRole("button", { name: "Commands and shortcuts" }),
    ).toBeVisible();
  });

  it("idle story", async () => {
    const { args, canvasElement } = await show(stories.Idle);
    const dialog = await openDialog(canvasElement);
    await storyUser.click(
      within(dialog).getByRole("button", { name: CREATE_LABEL }),
    );
    expect(args.onCreate).toHaveBeenCalledOnce();
    expect(
      within(dialog).getByRole("link", { name: "Open support" }),
    ).toBeVisible();
  });

  it("creating story", async () => {
    const { canvasElement } = await show(stories.Creating);
    const dialog = await openDialog(canvasElement);
    expect(
      within(dialog).getByRole("button", { name: "Exporting…" }),
    ).toBeGated();
  });

  it("create failed story", async () => {
    const { canvasElement } = await show(stories.CreateFailed);
    const dialog = await openDialog(canvasElement);
    expect(within(dialog).getByText(/the disk is full/)).toBeVisible();
  });

  it("bundle ready story", async () => {
    const { canvasElement } = await show(stories.BundleReady);
    const dialog = await openDialog(canvasElement);
    expect(within(dialog).getByText(/Bundle size: 47.1 KiB/)).toBeVisible();
    expect(
      within(dialog).getByRole("button", { name: "Submit report" }),
    ).toBeGated();
  });

  it("report preview story", async () => {
    const { canvasElement } = await show(stories.ReportPreview);
    const dialog = await openDialog(canvasElement);
    await storyUser.click(within(dialog).getByText("Preview what's included"));
    expect(within(dialog).getByText("app.log")).toBeVisible();
  });

  it("ready to submit story", async () => {
    const { args, canvasElement } = await show(stories.ReadyToSubmit);
    const dialog = await openDialog(canvasElement);
    await storyUser.click(
      within(dialog).getByRole("button", { name: "Submit report" }),
    );
    expect(args.onSubmit).toHaveBeenCalledOnce();
  });

  it("bundle only story", async () => {
    const { canvasElement } = await show(stories.BundleOnly);
    const dialog = await openDialog(canvasElement);
    expect(
      within(dialog).queryByRole("button", { name: "Submit report" }),
    ).toBeNull();
  });

  it("report received story", async () => {
    const { canvasElement } = await show(stories.ReportReceived);
    const dialog = await openDialog(canvasElement);
    expect(
      within(dialog).getByText(/Report received\. Waiting to publish\./),
    ).toBeVisible();
    expect(within(dialog).getByText("R-7K9M-2P4Q")).toBeVisible();
    expect(
      within(dialog).getByRole("button", { name: "Copy reference" }),
    ).toBeVisible();
  });

  it("published story", async () => {
    const { canvasElement } = await show(stories.Published);
    const dialog = await openDialog(canvasElement);
    expect(within(dialog).getByText("R-7K9M-2P4Q")).toBeVisible();
    expect(
      within(dialog).getByRole("button", { name: "Copy reference" }),
    ).toBeVisible();
    expect(
      within(dialog).getByRole("link", { name: "Open published issue" }),
    ).toBeVisible();
    expect(
      within(dialog).getByRole("button", { name: "Copy issue link" }),
    ).toBeVisible();
  });

  it("published legacy story", async () => {
    const { canvasElement } = await show(stories.PublishedLegacy);
    const dialog = await openDialog(canvasElement);
    expect(
      within(dialog).queryByRole("button", { name: "Copy reference" }),
    ).toBeNull();
    expect(
      within(dialog).getByRole("link", { name: "Open published issue" }),
    ).toBeVisible();
  });

  it("publish uncertain story", async () => {
    const { canvasElement } = await show(stories.PublishUncertain);
    const dialog = await openDialog(canvasElement);
    expect(
      within(dialog).getByText(/Publication could not be confirmed/),
    ).toBeVisible();
    expect(
      within(dialog).getByRole("button", { name: "Copy reference" }),
    ).toBeVisible();
  });

  it("publication failed story", async () => {
    const { canvasElement } = await show(stories.PublicationFailed);
    const dialog = await openDialog(canvasElement);
    expect(within(dialog).getByText(/Report publication failed/)).toBeVisible();
    expect(
      within(dialog).getByRole("button", { name: "Copy reference" }),
    ).toBeVisible();
  });

  it("offline offer story", async () => {
    const { args, canvasElement } = await show(stories.OfflineOffer);
    const dialog = await openDialog(canvasElement);
    expect(
      within(dialog).getByText(/Send this report when ShareCut Studio/),
    ).toBeVisible();
    await storyUser.click(
      within(dialog).getByRole("button", { name: "Send when online" }),
    );
    expect(args.onQueueOffline).toHaveBeenCalledOnce();
  });

  it("reports list story", async () => {
    const { canvasElement } = await show(stories.ReportsList);
    const dialog = await openDialog(canvasElement, REPORTS_TITLE);
    expect(within(dialog).getByText("Saved on this computer")).toBeVisible();
    expect(within(dialog).getByText("Published")).toBeVisible();
    expect(within(dialog).getByText("R-7K9M-2P4Q")).toBeVisible();
  });
});
