import { createRoot, type Root } from "react-dom/client";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import { ExportedFiles } from "./ExportedFiles";

let root: Root | undefined;
let stage: HTMLElement | undefined;
afterEach(() => {
  root?.unmount();
  stage?.remove();
});

it.each([1280, 390])(
  "shows a long export name in full at %ipx",
  async (width) => {
    await page.viewport(width, 800);
    stage = document.body.appendChild(document.createElement("div"));
    stage.className = "dv-stage";
    root = createRoot(stage);
    root.render(
      <ExportedFiles
        access="download"
        files={[
          {
            id: "long",
            name: `${"Episode-142-the-very-long-conversation-".repeat(5)}stem-03.wav`,
            kind: "audio",
            label: "Lossless master",
            bytes: 1,
            current: true,
            href: "#long",
          },
        ]}
      />,
    );
    await expect.element(page.getByText(/stem-03\.wav$/)).toBeVisible();
    const name = stage.querySelector(".dv-file-name") as HTMLElement;
    expect(name.scrollWidth).toBeLessThanOrEqual(name.clientWidth + 1);
  },
);
