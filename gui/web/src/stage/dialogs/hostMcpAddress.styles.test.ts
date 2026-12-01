import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const css = readFileSync(
  join(
    dirname(fileURLToPath(import.meta.url)),
    "../../styles/partials/command-palette.css",
  ),
  "utf8",
);

describe("Connect agent address styles", () => {
  const start = css.indexOf("@supports not (field-sizing: content)");
  const open = css.indexOf("{", start);
  let depth = 0;
  let end = open;
  for (let i = open; i < css.length; i += 1) {
    if (css[i] === "{") depth += 1;
    if (css[i] === "}") depth -= 1;
    if (depth === 0) {
      end = i;
      break;
    }
  }
  const fallback = css.slice(open + 1, end);

  it("keeps a three-line floor inside @supports not field-sizing", () => {
    expect(start).toBeGreaterThan(-1);
    expect(fallback).toMatch(/\.share-dialog-select\.host-mcp-address\s*\{/);
  });

  it("outranks the later .share-dialog-select min-block-size rule", () => {
    const plain = [
      ...css.matchAll(
        /\.share-dialog-body \.ui-control,\s*\.share-dialog-select\s*\{[^}]*min-block-size/g,
      ),
    ];
    expect(plain.length).toBeGreaterThan(0);
    const specificity = (selector: string) =>
      (selector.match(/\.[\w-]+/g) ?? []).length;
    expect(
      specificity(".share-dialog-select.host-mcp-address"),
    ).toBeGreaterThan(specificity(".share-dialog-select"));
  });

  it("counts the padding and border in the floor", () => {
    expect(fallback).toMatch(
      /min-block-size:\s*calc\(3lh \+ 2 \* var\(--space-3\) \+ 0\.125rem\)/,
    );
  });
});
