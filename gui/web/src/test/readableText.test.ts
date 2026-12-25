import { expect, it } from "vitest";
import { describedBy } from "../ui/tipStore";
import { readableText } from "./readableText";

it("reads drawn tips and the text a control is described by", () => {
  const root = document.createElement("div");
  const control = document.createElement("button");
  control.setAttribute("data-tip", "Drawn line");
  control.setAttribute("data-tip-detail", "Drawn detail");
  const said = describedBy("Stored words")["aria-describedby"];
  control.setAttribute("aria-describedby", `${said} beside`);
  const beside = document.createElement("span");
  beside.id = "beside";
  beside.textContent = "Visible note";
  root.append(control, beside);
  document.body.append(root);
  expect(readableText(root)).toEqual(
    expect.arrayContaining([
      "Drawn line",
      "Drawn detail",
      "Stored words",
      "Visible note",
    ]),
  );
  root.remove();
});
