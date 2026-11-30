import { render } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import { rememberFrozenReview } from "../frozenReview";
import { minimalProject } from "../test/fixtures";
import { useDawStore } from "./dawStore";
import { DawProvider } from "./store";

const TOKEN = "providerFrozen";

function provider(guestMode: string, capabilities: string[]) {
  return (
    <DawProvider
      projectPath={`share:${TOKEN}`}
      initialProject={minimalProject()}
      guestMode={guestMode}
      shareCapabilities={capabilities}
    >
      <p>child</p>
    </DawProvider>
  );
}

afterEach(() => rememberFrozenReview(TOKEN, false));

describe("DawProvider same-path access refresh", () => {
  it("writes frozenReview from the remembered link status (#4848)", () => {
    const view = render(provider("view", ["view"]));
    expect(useDawStore.getState().frozenReview).toBe(false);
    rememberFrozenReview(TOKEN, true);
    view.rerender(provider("comment", ["view", "comment"]));
    expect(useDawStore.getState().guestMode).toBe("comment");
    expect(useDawStore.getState().frozenReview).toBe(true);
  });
});
