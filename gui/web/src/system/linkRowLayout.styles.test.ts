import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const css = readFileSync(
  join(
    dirname(fileURLToPath(import.meta.url)),
    "../styles/partials/system-link.css",
  ),
  "utf8",
);

function declarations(selector: string): string {
  const out: string[] = [];
  for (const match of css.matchAll(/([^{}]+)\{([^{}]*)\}/g)) {
    const selectors = (match[1] ?? "")
      .replace(/\/\*[\s\S]*?\*\//g, "")
      .split(",")
      .map((s) => s.trim());
    if (selectors.includes(selector)) out.push(match[2] ?? "");
  }
  return out.join("\n");
}

describe("link row layout at large text", () => {
  it("lets the address and chips group wrap onto a second line", () => {
    expect(declarations(".sys-link-main")).toMatch(/flex-wrap:\s*wrap/);
  });

  it("lets the role chips wrap instead of running past the sheet", () => {
    expect(declarations(".sys-role-set")).toMatch(/flex-wrap:\s*wrap/);
  });

  it("gives the address a flex basis so it keeps a readable width", () => {
    expect(declarations(".sys-link-text")).toMatch(/flex:\s*1 1 [\d.]+rem/);
  });

  it("lets the Copy and More group wrap", () => {
    expect(declarations(".sys-link-side")).toMatch(/flex-wrap:\s*wrap/);
  });

  it("lets the card shrink below its content so it never outgrows the sheet", () => {
    expect(declarations(".sys-link")).toMatch(/min-inline-size:\s*0/);
  });

  it("keeps the selected address of a blocked copy at its own width", () => {
    expect(declarations(".sys-link-text[data-selected]")).toMatch(
      /flex:\s*0 1 auto/,
    );
  });

  it("caps the selected address of a blocked copy and lets it scroll and wrap anywhere", () => {
    const selected = declarations(".sys-link-text[data-selected]");
    expect(selected).toMatch(/max-block-size:\s*[\d.]+rem/);
    expect(selected).toMatch(/overflow:\s*auto/);
    expect(selected).toMatch(/overflow-wrap:\s*anywhere/);
  });

  it("keeps the busy Copy button readable on a sunken fill with a progress cursor", () => {
    const busy = declarations('.sys-link-side > .ui-control[aria-busy="true"]');
    expect(busy).toMatch(/opacity:\s*1\b/);
    expect(busy).toMatch(/background:\s*var\(--color-bg-sunken\)/);
    expect(busy).toMatch(/cursor:\s*progress/);
  });

  it("keeps a made address on one line with an ellipsis", () => {
    const address = declarations(".sys-link-text");
    expect(address).toMatch(/white-space:\s*nowrap/);
    expect(address).toMatch(/text-overflow:\s*ellipsis/);
  });

  it("shows the sentence in place of a link whole: on its line when it fits, else on a wrapped line of its own", () => {
    const sentence = declarations(".sys-link-text[data-placeholder]");
    expect(sentence).toMatch(/flex:\s*1 1 auto/);
    expect(sentence).toMatch(/overflow:\s*visible/);
    expect(sentence).toMatch(/overflow-wrap:\s*anywhere/);
    expect(sentence).toMatch(/text-overflow:\s*clip/);
    expect(sentence).toMatch(/white-space:\s*normal/);
  });

  it("lets the selected address of a blocked copy win over the sentence rule", () => {
    const sentence = css.indexOf(".sys-link-text[data-placeholder]");
    expect(sentence).toBeGreaterThan(-1);
    expect(sentence).toBeLessThan(css.indexOf(".sys-link-text[data-selected]"));
  });
});
