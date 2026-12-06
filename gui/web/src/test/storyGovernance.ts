import { posix } from "node:path";
import { parse } from "@babel/parser";

/**
 * Story-support modules: import Storybook but are not `*.stories.*`.
 * Only stories and tests may import them. Keep this list short and reviewed.
 */
export const STORY_SUPPORT_MODULES = new Set([
  "record/recordStoryDecorator.tsx",
  "timeline/timelineLaneStoryDecorator.tsx",
  "stage/frame/frameStoryDecorator.tsx",
  "storybook/docsTheme.ts",
  "storybook/StudioDocsContainer.tsx",
  "storybook/openDialog.ts",
  "storybook/commentStoryMeta.tsx",
  "storybook/storyLayout.tsx",
  "test/hitRouterStub.ts",
  "test/modelsStory.tsx",
  "test/withEpisode.tsx",
]);

export const CATALOG_ONLY_MODULES = new Set([
  "storybook/StyleGuide.tsx",
  "storybook/StudioStoryTheme.tsx",
]);

// Literal specifiers only: non-literal `import(x)`, template/concatenated
// strings and path aliases are not detected (see docs/design-system.md).
const STORYBOOK_PACKAGE_RE = /^(?:storybook(?:\/|$)|@storybook\/)/;
const STORIES_SPECIFIER_RE = /\.stories(?:\.[cm]?[jt]sx?)?(?:\?.*)?$/;
const SOURCE_EXT_RE = /\.[cm]?[jt]sx?$/;
/** Root build configs resolve `./src/x` to `../src/x`; map it back to src-relative `x`. */
const FROM_WEB_ROOT_RE = /^\.\.\/src\//;

const SUPPORT_TARGETS = new Set(
  [...STORY_SUPPORT_MODULES, ...CATALOG_ONLY_MODULES].map((rel) =>
    rel.replace(SOURCE_EXT_RE, ""),
  ),
);

/** Stories, tests and `test/` helpers may touch stories; app code may not. */
export function isStoryOrTestFile(rel: string): boolean {
  return /\.(?:stories|test)\.[jt]sx?$/.test(rel) || rel.startsWith("test/");
}

/** Module references from real syntax, excluding comments and ordinary strings. */
function sourceReferences(text: string): {
  specifiers: string[];
  globs: string[][];
} {
  const specifiers: string[] = [];
  const globs: string[][] = [];
  const ast = parse(text, {
    sourceType: "unambiguous",
    plugins: ["typescript", "jsx"],
  });
  const isNode = (
    value: unknown,
  ): value is { type: string; [key: string]: unknown } =>
    typeof value === "object" &&
    value !== null &&
    "type" in value &&
    typeof value.type === "string";
  const addLiteral = (value: unknown): void => {
    if (
      isNode(value) &&
      value.type === "StringLiteral" &&
      typeof value.value === "string"
    ) {
      specifiers.push(value.value);
    }
  };
  const isGlobCallee = (value: unknown): boolean => {
    if (!isNode(value) || value.type !== "MemberExpression") return false;
    const object = value.object;
    return (
      value.computed === false &&
      isNode(value.property) &&
      value.property.type === "Identifier" &&
      value.property.name === "glob" &&
      isNode(object) &&
      object.type === "MetaProperty" &&
      isNode(object.meta) &&
      object.meta.name === "import" &&
      isNode(object.property) &&
      object.property.name === "meta"
    );
  };
  const addGlob = (value: unknown): void => {
    if (!isNode(value)) return;
    const patterns =
      value.type === "ArrayExpression" ? value.elements : [value];
    if (!Array.isArray(patterns)) return;
    const literalPattern = (pattern: unknown): string | undefined => {
      if (!isNode(pattern)) return undefined;
      if (
        pattern.type === "StringLiteral" &&
        typeof pattern.value === "string"
      ) {
        return pattern.value;
      }
      const quasi = Array.isArray(pattern.quasis)
        ? pattern.quasis[0]
        : undefined;
      if (
        pattern.type === "TemplateLiteral" &&
        Array.isArray(pattern.expressions) &&
        pattern.expressions.length === 0 &&
        isNode(quasi) &&
        typeof quasi.value === "object" &&
        quasi.value !== null &&
        "raw" in quasi.value &&
        typeof quasi.value.raw === "string"
      ) {
        return quasi.value.raw;
      }
      return undefined;
    };
    globs.push(
      patterns
        .map(literalPattern)
        .filter((pattern): pattern is string => pattern !== undefined),
    );
  };
  const visit = (value: unknown): void => {
    if (Array.isArray(value)) {
      value.forEach(visit);
      return;
    }
    if (!isNode(value)) return;
    if (
      value.type === "ImportDeclaration" ||
      value.type === "ExportNamedDeclaration" ||
      value.type === "ExportAllDeclaration"
    ) {
      addLiteral(value.source);
    } else if (
      value.type === "ImportExpression" ||
      value.type === "TSImportType"
    ) {
      addLiteral(value.source);
    } else if (value.type === "TSExternalModuleReference") {
      addLiteral(value.expression);
    } else if (value.type === "CallExpression" && isNode(value.callee)) {
      const firstArgument = Array.isArray(value.arguments)
        ? value.arguments[0]
        : undefined;
      if (
        value.callee.type === "Import" ||
        (value.callee.type === "Identifier" && value.callee.name === "require")
      ) {
        addLiteral(firstArgument);
      } else if (isGlobCallee(value.callee)) {
        addGlob(firstArgument);
      }
    }
    Object.values(value).forEach(visit);
  };
  visit(ast);
  return { specifiers, globs };
}

/** Module specifiers from static/dynamic imports, re-exports and `require()`. */
export function importSpecifiers(text: string): string[] {
  return sourceReferences(text).specifiers;
}

/** String patterns of each `import.meta.glob(...)` call in `text`. */
export function globPatterns(text: string): string[][] {
  return sourceReferences(text).globs;
}

/** Extensions Storybook loads stories from (see `.storybook/main.ts`). */
const STORY_EXTS = ["ts", "tsx"];
/** A negation that excludes stories in every directory: `!**` + `/*.stories.<ext>`. */
const GLOBAL_STORY_NEGATION_RE = /^!\*\*\/\*\.stories\.(.+)$/;

/** Extensions named by a negation's `<ext>`: `*`, `tsx`, `{ts,tsx}`, `@(ts|tsx)`. */
function negatedExts(ext: string): string[] {
  if (ext === "*") {
    return STORY_EXTS;
  }
  const alt = /^(?:\{([^{}]*)\}|@\(([^()]*)\))$/.exec(ext);
  if (!alt) {
    return [ext];
  }
  const group = alt[1] ?? alt[2];
  if (group === undefined) {
    throw new Error(`Expected extension group in ${ext}`);
  }
  return group.split(/[,|]/);
}

/** Story extensions that a glob's negations exclude in every directory. */
function excludedStoryExts(patterns: string[]): Set<string> {
  const excluded = new Set<string>();
  for (const p of patterns) {
    const ext = GLOBAL_STORY_NEGATION_RE.exec(p)?.[1];
    if (ext !== undefined) {
      for (const e of negatedExts(ext)) {
        excluded.add(e);
      }
    }
  }
  return excluded;
}

/** Glob syntax in an extension segment (`?`, `*`, classes, braces, extglobs). */
const GLOB_SYNTAX_RE = /[?*[\](){}|!+@]/;

/**
 * Story extensions that a positive pattern's file segment can match. A glob
 * in the extension (`ts?(x)`, `[jt]s?(x)`, `{ts,tsx}`, `*`) or no extension
 * at all fails closed as every story extension; a literal extension matches
 * only itself.
 */
function matchedStoryExts(base: string): string[] {
  if (!base.includes("*")) {
    return [];
  }
  const dot = base.lastIndexOf(".");
  const ext = dot === -1 ? "" : base.slice(dot + 1);
  if (dot === -1 || GLOB_SYNTAX_RE.test(ext)) {
    return STORY_EXTS;
  }
  return STORY_EXTS.includes(ext) ? [ext] : [];
}

/**
 * True when a glob could pick up a `*.stories.ts(x)` module. A negation clears
 * a positive pattern only when it excludes stories of every extension that
 * the pattern can match, in every directory.
 */
export function globCanMatchStories(patterns: string[]): boolean {
  const excluded = excludedStoryExts(patterns);
  return patterns
    .filter((p) => !p.startsWith("!"))
    .some((p) => {
      if (p.includes(".stories")) {
        return true;
      }
      const base = p.split("/").pop() ?? "";
      return matchedStoryExts(base).some((e) => !excluded.has(e));
    });
}

/**
 * Ways `rel` could pull stories, Storybook, or test-only modules into the
 * bundle. `rel` is src-relative for app files, or `../<name>` for a root
 * build config (gui/web/*.config.*).
 */
export function storyLeaks(rel: string, text: string): string[] {
  const leaks: string[] = [];
  const { specifiers, globs } = sourceReferences(text);
  for (const spec of specifiers) {
    if (STORIES_SPECIFIER_RE.test(spec) || STORYBOOK_PACKAGE_RE.test(spec)) {
      leaks.push(`${rel}: imports ${spec}`);
      continue;
    }
    if (spec.startsWith(".")) {
      const target = posix
        .normalize(posix.join(posix.dirname(rel), spec))
        .replace(FROM_WEB_ROOT_RE, "")
        .replace(SOURCE_EXT_RE, "");
      if (SUPPORT_TARGETS.has(target)) {
        leaks.push(`${rel}: imports story support ${spec}`);
      } else if (target === "test" || isStoryOrTestFile(`${target}.ts`)) {
        leaks.push(`${rel}: imports test-only module ${spec}`);
      }
    }
  }
  for (const patterns of globs) {
    if (globCanMatchStories(patterns)) {
      leaks.push(
        `${rel}: import.meta.glob(${patterns.join(", ")}) can match stories`,
      );
    }
  }
  return leaks;
}

/** True when `text` imports a Storybook package. */
export function importsStorybook(text: string): boolean {
  return importSpecifiers(text).some((s) => STORYBOOK_PACKAGE_RE.test(s));
}

/** Stage list: docs/design/stages/design-system.md line 92 ("where Stage is Frame, Home, Record, ..."). */
const STORY_TITLE_RE =
  /^(?:(?:Atoms|Molecules|Organisms|Templates|System)|Stages\/(?:Home|Record|Prepare|Edit|Review|Deliver|Guest|Frame|Settings))\/[^/\s][^/]*$/;

/** Return a reason when the default-exported story metadata lacks a tier title. */
export function storyTitleViolation(text: string): string | null {
  const ast = parse(text, {
    sourceType: "module",
    plugins: ["typescript", "jsx"],
  });
  const declarations = new Map<string, unknown>();
  const isNode = (
    value: unknown,
  ): value is { type: string; [key: string]: unknown } =>
    typeof value === "object" &&
    value !== null &&
    "type" in value &&
    typeof value.type === "string";
  for (const statement of ast.program.body) {
    if (statement.type !== "VariableDeclaration" || statement.kind !== "const")
      continue;
    for (const declaration of statement.declarations) {
      if (declaration.id.type === "Identifier") {
        declarations.set(declaration.id.name, declaration.init);
      }
    }
  }
  const exported = ast.program.body.find(
    (statement) => statement.type === "ExportDefaultDeclaration",
  );
  if (!exported || exported.type !== "ExportDefaultDeclaration") {
    return "missing default-exported metadata";
  }
  let metadata: unknown = exported.declaration;
  let metadataName: string | undefined;
  let resolvedIdentifier = false;
  while (isNode(metadata)) {
    if (metadata.type === "Identifier") {
      if (resolvedIdentifier) break;
      resolvedIdentifier = true;
      metadataName = metadata.name as string;
      metadata = declarations.get(metadataName);
    } else if (
      metadata.type === "TSAsExpression" ||
      metadata.type === "TSSatisfiesExpression" ||
      metadata.type === "TSTypeAssertion"
    ) {
      metadata = metadata.expression;
    } else {
      break;
    }
  }
  if (!isNode(metadata) || metadata.type !== "ObjectExpression") {
    return "default export must be a local metadata object";
  }
  if (metadataName) {
    const unwrap = (value: unknown): unknown => {
      let current = value;
      while (
        isNode(current) &&
        (current.type === "TSAsExpression" ||
          current.type === "TSSatisfiesExpression" ||
          current.type === "TSTypeAssertion" ||
          current.type === "TSNonNullExpression" ||
          current.type === "ParenthesizedExpression")
      ) {
        current = current.expression;
      }
      return current;
    };
    const namesMetadata = (value: unknown): boolean => {
      const target = unwrap(value);
      return (
        isNode(target) &&
        target.type === "Identifier" &&
        target.name === metadataName
      );
    };
    const bindsMetadata = (value: unknown): boolean => {
      if (namesMetadata(value)) return true;
      if (!isNode(value)) return false;
      if (value.type === "RestElement" || value.type === "AssignmentPattern") {
        return bindsMetadata(value.argument ?? value.left);
      }
      if (value.type === "ObjectPattern" && Array.isArray(value.properties)) {
        return value.properties.some((property: unknown) =>
          isNode(property) && property.type === "ObjectProperty"
            ? bindsMetadata(property.value)
            : bindsMetadata(property),
        );
      }
      return (
        value.type === "ArrayPattern" &&
        Array.isArray(value.elements) &&
        value.elements.some(bindsMetadata)
      );
    };
    const targetsMetadata = (value: unknown): boolean => {
      let target = unwrap(value);
      while (
        isNode(target) &&
        (target.type === "MemberExpression" ||
          target.type === "OptionalMemberExpression")
      ) {
        target = unwrap(target.object);
      }
      return namesMetadata(target);
    };
    const shadowsMetadata = (value: {
      type: string;
      [key: string]: unknown;
    }): boolean => {
      if (
        (value.type === "FunctionDeclaration" ||
          value.type === "FunctionExpression" ||
          value.type === "ArrowFunctionExpression" ||
          value.type === "ObjectMethod") &&
        Array.isArray(value.params) &&
        value.params.some(bindsMetadata)
      )
        return true;
      return (
        value.type === "BlockStatement" &&
        Array.isArray(value.body) &&
        value.body.some(
          (statement: unknown) =>
            isNode(statement) &&
            statement.type === "VariableDeclaration" &&
            Array.isArray(statement.declarations) &&
            statement.declarations.some(
              (declaration: unknown) =>
                isNode(declaration) && bindsMetadata(declaration.id),
            ),
        )
      );
    };
    const mutatesMetadata = (value: unknown): boolean => {
      if (Array.isArray(value))
        return value.some((entry) => mutatesMetadata(entry));
      if (!isNode(value)) return false;
      if (value.type === "CatchClause" && bindsMetadata(value.param))
        return false;
      if (
        (value.type === "ForOfStatement" || value.type === "ForInStatement") &&
        isNode(value.left) &&
        value.left.type === "VariableDeclaration" &&
        Array.isArray(value.left.declarations) &&
        value.left.declarations.some(
          (declaration: unknown) =>
            isNode(declaration) && bindsMetadata(declaration.id),
        )
      ) {
        return mutatesMetadata(value.right);
      }
      if (shadowsMetadata(value)) {
        // A computed method key runs before its parameter names shadow meta.
        return (
          value.type === "ObjectMethod" &&
          value.computed === true &&
          mutatesMetadata(value.key)
        );
      }
      if (
        (value.type === "VariableDeclarator" && namesMetadata(value.init)) ||
        (value.type === "AssignmentExpression" &&
          (targetsMetadata(value.left) || namesMetadata(value.right))) ||
        (value.type === "UpdateExpression" &&
          targetsMetadata(value.argument)) ||
        (value.type === "UnaryExpression" &&
          value.operator === "delete" &&
          targetsMetadata(value.argument)) ||
        (value.type === "CallExpression" &&
          (targetsMetadata(value.callee) ||
            (Array.isArray(value.arguments) &&
              value.arguments.some(namesMetadata))))
      ) {
        return true;
      }
      return Object.values(value).some((entry) => mutatesMetadata(entry));
    };
    if (mutatesMetadata(ast.program.body)) {
      return "default-exported metadata must not be mutated or aliased";
    }
  }
  const isTitle = (property: unknown): boolean => {
    if (
      !isNode(property) ||
      (property.type !== "ObjectProperty" && property.type !== "ObjectMethod")
    )
      return false;
    const key = property.key;
    return (
      !property.computed &&
      isNode(key) &&
      ((key.type === "Identifier" && key.name === "title") ||
        (key.type === "StringLiteral" && key.value === "title"))
    );
  };
  const properties = metadata.properties as unknown[];
  const titleIndex = properties.findIndex(isTitle);
  const title = properties[titleIndex];
  if (
    !isNode(title) ||
    !isNode(title.value) ||
    title.value.type !== "StringLiteral"
  ) {
    return "metadata title must be a string literal";
  }
  if (
    properties
      .slice(titleIndex + 1)
      .some(
        (property) =>
          !isNode(property) ||
          property.type === "SpreadElement" ||
          (property.computed === true &&
            (!isNode(property.key) ||
              property.key.type !== "StringLiteral" ||
              property.key.value === "title")) ||
          isTitle(property),
      )
  ) {
    return "metadata title may be overridden by a later property";
  }
  const value = title.value.value;
  if (
    typeof value !== "string" ||
    !STORY_TITLE_RE.test(value) ||
    value.trim() !== value
  ) {
    return "title must be Atoms|Molecules|Organisms|Templates/<Name>, System/<Element> or Stages/<Stage>/<Surface>";
  }
  return null;
}
