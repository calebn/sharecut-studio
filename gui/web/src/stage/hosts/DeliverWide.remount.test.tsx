import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import {
  resetDeliverView,
  WIDE_PATH,
  wideProps,
} from "../../stages/deliver/deliverWideFixture";
import { READY } from "../../stages/deliver/feedFixture";
import { useDawStore } from "../../state/dawStore";
import { defaultModelsWrapper } from "../../test/renderWithModels";
import { DeliverFeedScope } from "./DeliverFeedScope";

const fetchMock = vi.fn<(url: string) => Promise<Response>>();

beforeEach(() => {
  localStorage.clear();
  resetDeliverView();
  fetchMock.mockReset();
  fetchMock.mockImplementation(
    async () =>
      new Response(JSON.stringify({ view: READY, itemXml: "<item/>" }), {
        status: 200,
        headers: { "Content-Type": "application/json" },
      }),
  );
  vi.stubGlobal("fetch", fetchMock);
});

afterEach(() => {
  vi.unstubAllGlobals();
});

function scope(epoch: number) {
  const { feed: _feed, ...body } = wideProps({
    transcript: undefined,
    dawSession: <p>DAW session body</p>,
  });
  return (
    <DeliverFeedScope
      key={WIDE_PATH}
      {...body}
      projectPath={WIDE_PATH}
      bodyKey={`${WIDE_PATH}|${epoch}`}
      feed={{ onOpenSource: vi.fn() }}
    />
  );
}

const rail = () => screen.getByRole("navigation", { name: "Deliver outputs" });

describe("Deliver wide layout across a body remount", () => {
  it("keeps the open output, the Episode rows and the feed", async () => {
    const view = render(scope(1), { wrapper: defaultModelsWrapper });
    await within(rail()).findByRole("button", {
      name: /^Show notes and feed, (?!Loading)/,
    });
    await userEvent.click(
      screen.getByRole("button", { name: /Editable DAW session/ }),
    );
    await userEvent.click(
      within(rail()).getByRole("button", { name: /^Chapters,/ }),
    );
    view.rerender(scope(2));
    const output = screen.getByRole("region", { name: "Output" });
    expect(
      within(output).getByRole("heading", { level: 2, name: "Chapters" }),
    ).toBeVisible();
    expect(
      within(rail()).getByRole("button", {
        name: /^Show notes and feed, (?!Loading)/,
      }),
    ).toBeTruthy();
    await userEvent.click(
      within(rail()).getByRole("button", { name: /^Episode file,/ }),
    );
    expect(screen.getByText("DAW session body")).toBeVisible();
    expect(useDawStore.getState().deliverView.expanded.daw).toBe(true);
    expect(fetchMock).toHaveBeenCalledOnce();
  });
});
