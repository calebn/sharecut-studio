import { cleanup, render } from "@testing-library/react";
import { afterEach, expect, it } from "vitest";
import { page } from "vitest/browser";
import { HelpDialogView } from "./HelpDialogView";

afterEach(cleanup);

const noop = () => {};

it("holds 44 px for the consent to upload a report, however short its text", async () => {
  await page.viewport(390, 844);
  expect(matchMedia("(pointer: coarse)").matches).toBe(true);
  render(
    <HelpDialogView
      open
      step="report"
      busy={false}
      error={null}
      bundle={{
        path: "/tmp/diagnostics.zip",
        filename: "diagnostics.zip",
        support_url: "https://example.com/issues",
        size_bytes: 1024,
        files: ["app.log"],
        app_version: "0.9.0",
        created_at: "2031-04-02T10:15:00Z",
      }}
      description="The export stalls."
      consent
      submitted={null}
      reportStatus={null}
      issueUrl={null}
      reportAvailable
      issueHref={null}
      fallbackHref={null}
      onClose={noop}
      onStepChange={noop}
      onOpenShortcuts={noop}
      onOpenGuides={noop}
      onDescriptionChange={noop}
      onConsentChange={noop}
      onCreate={noop}
      onSubmit={noop}
    />,
  );
  await document.fonts.ready;
  const label = document
    .querySelector('.help-report-consent input[type="checkbox"]')
    ?.closest("label");
  const text = label?.querySelector("span");
  if (!label || !text) throw new Error("no consent label");
  text.textContent = "a";
  const box = label.getBoundingClientRect();
  expect(box.height).toBeGreaterThanOrEqual(43.5);
  expect(box.width).toBeGreaterThanOrEqual(43.5);
});
