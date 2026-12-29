import { describe, expect, it } from "vitest";
import { downloadName } from "./downloadName";

const named = (header?: string) =>
  downloadName(
    new Response(
      "",
      header ? { headers: { "content-disposition": header } } : {},
    ),
    "usual.zip",
  );

describe("downloadName", () => {
  it("takes the name in the show's language, else the plain one", () => {
    expect(named('attachment; filename="show-1.zip"')).toBe("show-1.zip");
    expect(
      named(
        `attachment; filename="__-1.zip"; filename*=utf-8''${encodeURIComponent("播客-हिन्दी-1.zip")}`,
      ),
    ).toBe("播客-हिन्दी-1.zip");
  });

  it.each([
    undefined,
    "attachment",
    'attachment; filename="a b.zip"',
    "attachment; filename*=utf-8''..%2Fa.zip",
    "attachment; filename*=utf-8''a%00.zip",
  ])("keeps the usual name for %s", (header) =>
    expect(named(header)).toBe("usual.zip"),
  );

  it("takes the plain name when the other can't be read", () => {
    expect(named(`attachment; filename="a.zip"; filename*=utf-8''%E6%92`)).toBe(
      "a.zip",
    );
  });
});
