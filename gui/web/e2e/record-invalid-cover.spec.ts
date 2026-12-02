import { expect, test } from "@playwright/test";

const UNKNOWN_INVITE = "unused-synthetic-record-invite";
const devices = [
  {
    name: "phone",
    viewport: { width: 360, height: 740 },
    hasTouch: true,
    isMobile: true,
  },
  {
    name: "laptop",
    viewport: { width: 1280, height: 800 },
  },
] as const;

for (const { name, ...options } of devices) {
  test.describe(`invalid Record invite on ${name}`, () => {
    for (const colorScheme of ["light", "dark"] as const) {
      test.describe(colorScheme, () => {
        test.use({ ...options, colorScheme });

        test("shows recovery guidance after the room bootstrap returns not found", async ({
          page,
        }, info) => {
          const bootstrap = page.waitForResponse(
            (response) =>
              new URL(response.url()).pathname ===
              `/api/rec/${UNKNOWN_INVITE}/bootstrap`,
          );
          const shell = await page.goto(`/rec/${UNKNOWN_INVITE}`);
          expect(shell?.status()).toBe(200);
          expect(shell?.headers()["content-type"]).toContain("text/html");
          expect((await bootstrap).status()).toBe(404);

          await expect(
            page.getByRole("heading", {
              level: 1,
              name: "This link doesn't open a room",
            }),
          ).toBeVisible();
          await expect(
            page.getByText("Ask the person who invited you for a new link."),
          ).toBeVisible();
          await expect(
            page.getByRole("button", { name: "Try again", exact: true }),
          ).toHaveCount(0);
          await page.screenshot({ path: info.outputPath("invalid-cover.png") });
        });
      });
    }
  });
}
