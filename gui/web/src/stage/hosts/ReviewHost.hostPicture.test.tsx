import { render, screen } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../../state/dawStore";
import { minimalProject } from "../../test/fixtures";
import { stubViewportShell } from "../../test/viewportShell";
import { ReviewHost } from "./ReviewHost";

vi.mock("../../panels/HostReviewPicture", () => ({
  HostReviewPicture: () => <p>The host's picture</p>,
}));

function show(shell: "desktop" | "tablet" | "phone", path: string) {
  stubViewportShell(shell);
  useDawStore
    .getState()
    .hydrate(path, minimalProject(), path.startsWith("share:") ? "view" : null);
  useDawStore.setState({ stage: "review", handheldLandscape: false });
  render(<ReviewHost guestShare={path.startsWith("share:")} />);
  return screen.queryByText("The host's picture");
}

describe("the host's picture in Review", () => {
  afterEach(() => {
    useDawStore.setState({ handheldLandscape: false });
  });

  it.each(["desktop", "tablet"] as const)(
    "is above the Queue on a %s",
    (shell) => {
      const picture = show(shell, "/episodes/ep/episode.sharecut");
      expect(picture).not.toBeNull();
      expect(
        picture?.compareDocumentPosition(
          screen.getByRole("region", { name: "Queue" }),
        ),
      ).toBe(Node.DOCUMENT_POSITION_FOLLOWING);
    },
  );

  it("is not on a phone, nor on a guest's link", () => {
    expect(show("phone", "/episodes/ep/episode.sharecut")).toBeNull();
    expect(show("desktop", "share:tok-1")).toBeNull();
  });
});
