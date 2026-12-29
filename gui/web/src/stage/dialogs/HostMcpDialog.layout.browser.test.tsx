import { composeStories, setProjectAnnotations } from "@storybook/react-vite";
import { within } from "@testing-library/react";
import { afterEach, describe, expect, it } from "vitest";
import preview from "../../../.storybook/preview";
import * as stories from "./HostMcpDialog.stories";

setProjectAnnotations(preview);
const { AddressLargeText } = composeStories(stories);

let host: HTMLElement | undefined;

afterEach(() => {
  host?.remove();
  host = undefined;
});

async function show(Story: {
  run: (options: { canvasElement: HTMLElement }) => Promise<void>;
}) {
  host = document.body.appendChild(document.createElement("div"));
  await Story.run({ canvasElement: host });
  return host;
}

describe("HostMcpDialog address", () => {
  it("shows the whole address at large text", async () => {
    await show(AddressLargeText);
    const address = within(document.body).getByLabelText("Connection address");
    document.documentElement.style.fontSize = "32px";
    try {
      expect(address.scrollHeight).toBeLessThanOrEqual(address.clientHeight);
      expect(address.scrollWidth).toBeLessThanOrEqual(address.clientWidth);
    } finally {
      document.documentElement.style.fontSize = "";
    }
  });
});
