import { act, fireEvent, render } from "@testing-library/react";
import { beforeEach, describe, expect, it } from "vitest";
import { clearRegisteredCommands, execute } from "../../commands/execute";
import { registerDawCommands } from "../../commands/register";
import { useDawStore } from "../../state/dawStore";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import { stubMatchMedia } from "../../test/matchMedia";
import { stubViewportShell } from "../../test/viewportShell";
import { StageFrame } from "./StageFrame";

const store = () => useDawStore.getState();

function tap(name: RegExp, form: "tabs" | "bar" = "tabs") {
  const tab = [
    ...document.querySelectorAll<HTMLElement>(
      `.sys-stage-bar--${form} [role=tab]`,
    ),
  ].find((t) =>
    name.test(t.querySelector(".sys-stage-label")?.textContent ?? ""),
  );
  if (!tab) throw new Error(`no ${form} tab ${name}`);
  fireEvent.pointerDown(tab);
  fireEvent.click(tab);
}
const settle = () =>
  act(() => new Promise<void>((done) => setTimeout(done, 100)));
const command = (id: Parameters<typeof execute>[0], args = {}) =>
  act(async () => {
    await execute(id, args, { skipWhen: true });
  });

describe("input that lands while a tapped tab waits to switch", () => {
  beforeEach(() => {
    localStorage.clear();
    stubMatchMedia(false);
    clearRegisteredCommands();
    registerDawCommands();
    store().hydrate(
      "/tmp/tab-input.sharecut",
      minimalProject({ tracks: [sampleTrack()] }),
    );
    useDawStore.setState({
      stage: "edit",
      guestMode: null,
      audioError: null,
      openSheet: null,
    });
    stubViewportShell("phone");
    render(<StageFrame>{() => <p>body</p>}</StageFrame>);
  });

  it("tapping Deliver twice returns to its list", async () => {
    act(() => store().openStage("deliver", { output: "episode" }));
    act(() => store().openStage("edit"));
    expect(store().deliverView.pageOpen).toBe(true);
    tap(/^Deliver/);
    tap(/^Deliver/);
    await settle();
    expect(store().stage).toBe("deliver");
    expect(store().deliverView.pageOpen).toBe(false);
  });

  it("tapping Edit, then pressing Comment, keeps the draft", async () => {
    act(() => store().openStage("review"));
    tap(/^Edit/);
    fireEvent.pointerDown(document.body);
    await command("comment.draftAt", { atTime: 1 });
    await settle();
    expect(store().stage).toBe("review");
    expect(store().commentDraft).not.toBeNull();
  });

  it("stays on the Deliver tapped in the header after a rotate", async () => {
    tap(/^Review/);
    act(() => {
      stubViewportShell("tablet");
      window.dispatchEvent(new Event("resize"));
    });
    tap(/^Deliver/, "bar");
    await settle();
    expect(store().stage).toBe("deliver");
  });

  it("opens History asked for by a key after the tap", async () => {
    tap(/^Review/);
    fireEvent.keyDown(document.body, { key: "x" });
    await command("edit.history");
    await settle();
    expect(store().stage).toBe("edit");
    expect(store().openSheet).toBe("history");
  });
});
