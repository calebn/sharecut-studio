import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { expectNoA11yViolations } from "../test/a11y";
import { inboxRow, uploadingReceipt } from "../test/inbox/rows";
import { GuestInboxPanel, type GuestInboxPanelProps } from "./GuestInboxPanel";
import { disclosureText, HINT_SEND_AGAIN } from "./inbox/receipt";

const consent = {
  linkKey: "link-1",
  keysChanged: false,
  disclosure: disclosureText("the host"),
};

function panel(over: Partial<GuestInboxPanelProps> = {}) {
  const props: GuestInboxPanelProps = {
    consent: null,
    rows: [],
    onAccept: vi.fn(async () => {}),
    onSendAgain: vi.fn(async () => {}),
    ...over,
  };
  return { props, ...render(<GuestInboxPanel {...props} />) };
}

const SEND = { name: "Send to temporary storage" };

describe("GuestInboxPanel", () => {
  it("renders nothing without a card or a row", () => {
    expect(panel().container).toBeEmptyDOMElement();
  });

  it("leaves out the heading once no row is left to list", () => {
    const { props, rerender } = panel({ rows: [inboxRow()] });
    rerender(<GuestInboxPanel {...props} rows={[]} />);
    expect(screen.queryByRole("heading")).toBeNull();
  });

  it("shows the whole disclosure and accepts the link it was shown for", async () => {
    const { props, container } = panel({ consent });
    expect(screen.getByText(consent.disclosure)).toBeVisible();
    expect(screen.getByRole("button", SEND)).toHaveAccessibleDescription(
      consent.disclosure,
    );
    expect(document.body).toHaveFocus();
    await expectNoA11yViolations(container);
    await userEvent.click(screen.getByRole("button", SEND));
    expect(props.onAccept).toHaveBeenCalledWith("link-1");
  });

  it("says when the choice could not be saved", async () => {
    panel({
      consent,
      onAccept: () => Promise.reject(new Error("full")),
    });
    await userEvent.click(screen.getByRole("button", SEND));
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Couldn't save your choice. Try again.",
    );
  });

  it("shows each receipt as written, with bytes and a named Send again", async () => {
    const rows = [
      inboxRow({ receipt: uploadingReceipt }),
      inboxRow({
        takeIndex: 1,
        attemptId: "attempt-2",
        receipt: {
          phase: "damaged",
          text: "This upload did not arrive intact",
          bytesStaged: 0,
          offersLocalSave: true,
          offersRetry: true,
          hint: HINT_SEND_AGAIN,
        },
      }),
    ];
    const { props, container } = panel({ rows });
    expect(screen.getByText("Uploading")).toBeVisible();
    expect(screen.getByText("1.9 of 4.8 MB")).toBeVisible();
    expect(screen.getByRole("progressbar")).toHaveAccessibleName(
      "Take 1 upload progress",
    );
    expect(screen.getByText(HINT_SEND_AGAIN)).toBeVisible();
    await userEvent.click(
      screen.getByRole("button", { name: "Send again, Take 2" }),
    );
    expect(props.onSendAgain).toHaveBeenCalledWith("attempt-2");
    await expectNoA11yViolations(container);
  });
});
