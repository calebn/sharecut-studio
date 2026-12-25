import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { stubPictureWindow } from "../test/pictureWindow";
import { passKeysFrom } from "./listener";

let stub: ReturnType<typeof stubPictureWindow>;
let stop: () => void;

function press(target: EventTarget, init: KeyboardEventInit, type = "keydown") {
  const view = stub.view as Window & typeof globalThis;
  const event = new view.KeyboardEvent(type, {
    bubbles: true,
    cancelable: true,
    ...init,
  });
  target.dispatchEvent(event);
  return event;
}

describe("passKeysFrom", () => {
  beforeEach(() => {
    stub = stubPictureWindow();
    stop = passKeysFrom(stub.view);
  });
  afterEach(() => {
    stop();
    stub.remove();
    document.body.replaceChildren();
    window.onkeydown = null;
    window.onkeyup = null;
  });

  it("passes its keys on to the page, and leaves a button its own", () => {
    const { document: doc } = stub.view;
    const seen: string[] = [];
    const onKey = (event: KeyboardEvent) => {
      seen.push(`${event.type} ${event.altKey ? "Alt+" : ""}${event.code}`);
      if (event.code === "Space") event.preventDefault();
    };
    window.onkeydown = onKey;
    window.onkeyup = onKey;
    const space = press(doc.body, { key: " ", code: "Space" });
    const preview = { key: "1", code: "Digit1", altKey: true };
    expect(space.defaultPrevented).toBe(true);
    expect(press(doc.body, preview).defaultPrevented).toBe(false);
    press(doc.body, preview, "keyup");
    const button = doc.body.appendChild(doc.createElement("button"));
    press(button, { key: "Enter", code: "Enter" });
    press(button, { key: " ", code: "Space" });
    press(doc.body, { key: "Tab", code: "Tab" });
    press(button, { key: "j", code: "KeyJ" });
    expect(seen).toEqual([
      "keydown Space",
      "keydown Alt+Digit1",
      "keyup Alt+Digit1",
      "keydown KeyJ",
    ]);
  });

  it("lets go of a held key when it loses the focus", () => {
    const onBlur = vi.fn();
    window.addEventListener("blur", onBlur, { once: true });
    stub.view.dispatchEvent(new Event("blur"));
    expect(onBlur).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["the stage that has the focus", '<div id="on" tabindex="-1"></div>', "on"],
    [
      "the stage around a focused button",
      '<div id="stage"><button id="on"><span></span></button></div>',
      "stage",
    ],
    [
      "the stage beside the picture's buttons",
      '<div class="edit-picture"><button id="on"></button></div><div id="stage" data-takes-window-keys=""></div>',
      "stage",
    ],
    [
      "no divider",
      '<div id="stage"><div id="on" role="separator" tabindex="0"></div></div>',
      "stage",
    ],
    ["no text field", '<form><input id="on"></form>', ""],
    ["the page", "<p></p>", ""],
  ])("lands on %s", (_name, html, landsOn) => {
    document.body.insertAdjacentHTML("beforeend", html);
    document.getElementById("on")?.focus();
    stub.view.dispatchEvent(new Event("focus"));
    const targets: string[] = [];
    window.onkeydown = ({ target }) => {
      targets.push((target as Element).id);
    };
    press(stub.view.document.body, { key: "Enter", code: "Enter" });
    expect(targets).toEqual([landsOn]);
  });

  it("goes to a field that one of its keys opened, and types nothing as a shortcut", () => {
    const focus = vi.spyOn(window, "focus").mockImplementation(() => undefined);
    const field = document.body.appendChild(document.createElement("textarea"));
    const seen: string[] = [];
    window.onkeydown = ({ key }) => {
      seen.push(key);
      if (key === "c") field.focus();
    };
    const { body } = stub.view.document;
    press(body, { key: "c", code: "KeyC" });
    expect(focus).toHaveBeenCalledTimes(1);
    press(body, { key: "s", code: "KeyS" });
    press(body, { key: "Escape", code: "Escape" });
    expect(seen).toEqual(["c", "Escape"]);
    // Left in the field, the show can still be played from the window.
    stub.view.dispatchEvent(new Event("focus"));
    press(body, { key: " ", code: "Space" });
    expect(seen).toEqual(["c", "Escape", " "]);
    focus.mockRestore();
  });
});
