import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { at, first } from "../test/at";

const partials = join(dirname(fileURLToPath(import.meta.url)), "partials");
const read = (name: string) => readFileSync(join(partials, name), "utf8");
const css = read("review-stage.css");
const system = read("system-action-bar.css");

function blockAt(source: string, open: number): string {
  let depth = 0;
  for (let i = source.indexOf("{", open); i < source.length; i++) {
    if (source[i] === "{") depth++;
    if (source[i] === "}" && --depth === 0) return source.slice(open, i + 1);
  }
  return "";
}

function atRules(source: string, header: RegExp): string[] {
  const out: string[] = [];
  const re = new RegExp(header.source, "g");
  for (let m = re.exec(source); m; m = re.exec(source)) {
    out.push(blockAt(source, m.index));
  }
  return out;
}

function rulesFor(source: string, selector: RegExp): string[] {
  const out: string[] = [];
  const re = /([^{}]+)\{([^{}]*)\}/g;
  for (let m = re.exec(source); m; m = re.exec(source)) {
    if (selector.test(at(m, 1).trim())) out.push(at(m, 2));
  }
  return out;
}

const containerQueries = atRules(css, /@container[^{]*/);
const split = containerQueries.filter((q) =>
  /^@container\s*\(\s*width\s*>\s*48rem\s*\)/.test(q),
);
const stacked = containerQueries.filter((q) =>
  /^@container\s*\(\s*max-width:\s*48rem\s*\)/.test(q),
);
const stackedLaptop = stacked.join("\n");
const strippedComments = css.replace(/\/\*[\s\S]*?\*\//g, "");

describe("Review stage at 150 to 300% text (#4999)", () => {
  it("adds no viewport media query", () => {
    expect(strippedComments).not.toMatch(/@media(?![^{]*\bpointer\b)/);
  });

  it("splits on the container width alone, in rem, with no height clause", () => {
    expect(split).toHaveLength(1);
    const splitBlock = first(split);
    const header = splitBlock.slice(0, splitBlock.indexOf("{"));
    expect(header).not.toMatch(/height/);
    expect(header).not.toMatch(/\d\s*px/);
    expect(strippedComments).not.toMatch(/@container[^{]*\d\s*px/);
    expect(strippedComments).not.toMatch(/@container[^{]*\bheight\s*>\s*24rem/);
  });

  it("never reorders with order", () => {
    expect(strippedComments).not.toMatch(/(^|[;{\s])order\s*:/);
  });

  it("makes the queue strip and the card scrollers below the split", () => {
    expect(stackedLaptop).toMatch(/\.rv-queue[^{}]*\{[^}]*overflow-y:\s*auto/);
    expect(stackedLaptop).toMatch(/\.rv-card[^{}]*\{[^}]*overflow-y:\s*auto/);
    expect(stackedLaptop).toMatch(
      /\.rv-queue[^{}]*\{[^}]*max-block-size:\s*max\(30cqb,\s*4rem\)/,
    );
    expect(stackedLaptop).toMatch(
      /\.rv-main[^{}]*\{[^}]*grid-template-rows:\s*auto minmax\(0,\s*1fr\)/,
    );
    expect(stackedLaptop).toMatch(/\.rv-main[^{}]*\{[^}]*overflow-y:\s*hidden/);
  });

  it("hides the context strip only at short non-phone stages", () => {
    const short = atRules(css, /@container\s*\(\s*height\s*<=\s*24rem\s*\)/);
    expect(short).toHaveLength(1);
    expect(short[0]).toMatch(/\.rv-foot[^{}]*\{[^}]*display:\s*none/);
    expect(short[0]).toMatch(/:not\(\[data-layout="phone"\]\)/);
  });

  it("clips the decision card instead of hiding its overflow", () => {
    const rules = rulesFor(strippedComments, /^\.rv-stage \.sys-decision$/);
    expect(rules.length).toBeGreaterThan(0);
    expect(rules.join("\n")).toMatch(/overflow:\s*clip/);
  });

  it("sticks the laptop verb row to the card scroller bottom", () => {
    const rules = rulesFor(strippedComments, /\.sys-actions--inline$/).filter(
      (r) => /position:\s*sticky/.test(r),
    );
    expect(rules.length).toBeGreaterThan(0);
    expect(rules.join("\n")).toMatch(/inset-block-end:\s*0/);
  });

  it("sticks the phone dock to the host panel bottom", () => {
    const dock = rulesFor(strippedComments, /\.sys-actions--dock$/).filter(
      (r) => /position:\s*sticky/.test(r),
    );
    expect(dock.length).toBeGreaterThan(0);
    expect(dock.join("\n")).toMatch(/inset-block-end:\s*0/);
  });

  it("sets no overflow hidden on the phone .rv-main", () => {
    const phoneMain = rulesFor(
      strippedComments,
      /^\.rv-stage\[data-layout="phone"\][^,]*\.rv-main$/,
    );
    for (const body of phoneMain) {
      expect(body).not.toMatch(/overflow(-y)?:\s*hidden/);
    }
    expect(strippedComments).not.toMatch(
      /\.rv-stage\[data-layout="phone"\]:has\(\.rv-compose\[data-docked\]\)\s*\.rv-main/,
    );
  });

  it("lets the Review phone dock primary grow to its label", () => {
    const rules = rulesFor(
      strippedComments,
      /^\.rv-stage\[data-layout="phone"\] \.sys-actions--dock \.sys-actions-primary--dock$/,
    );
    expect(rules.length).toBeGreaterThan(0);
    const body = rules.join("\n");
    expect(body).toMatch(/flex:\s*0 0 auto/);
    expect(body).not.toMatch(/--target-dock-button/);
  });

  it("keeps the Edit dock primary at the dock button target", () => {
    const rules = rulesFor(
      system,
      /^\.sys-actions--dock \.sys-actions-primary--dock$/,
    );
    expect(rules.length).toBeGreaterThan(0);
    expect(rules.join("\n")).toMatch(/flex:\s*0 0 var\(--target-dock-button\)/);
  });
});
