import ts from "typescript";

/** A later `aria-describedby` overwrites the tip's own id; `tip()` and `gateProps()` take it as `own`. */
function writesDescription(attribute: ts.JsxAttributeLike): boolean {
  if (ts.isJsxAttribute(attribute)) {
    return attribute.name.getText() === "aria-describedby";
  }
  const spread = attribute.expression.getText();
  return (
    !/^(tip|tipUnless|gateProps)\(/.test(spread) &&
    /aria-describedby|[dD]escribedBy/.test(spread)
  );
}

/** `{ title }` in a spread, also behind `? :`, `&&`, `||` or `??`. */
function spreadsTitle(node: ts.Expression): boolean {
  if (ts.isParenthesizedExpression(node)) return spreadsTitle(node.expression);
  if (ts.isConditionalExpression(node)) {
    return spreadsTitle(node.whenTrue) || spreadsTitle(node.whenFalse);
  }
  if (ts.isBinaryExpression(node)) return spreadsTitle(node.right);
  return (
    ts.isObjectLiteralExpression(node) &&
    node.properties.some(
      (p) =>
        p.name &&
        (ts.isIdentifier(p.name) || ts.isStringLiteral(p.name)) &&
        p.name.text === "title",
    )
  );
}

/** `gateProps(reason, props)` without the description: its tip's id and the element's describedby overwrite each other. */
function dropsDescription(attribute: ts.JsxAttributeLike): boolean {
  if (!ts.isJsxSpreadAttribute(attribute)) return false;
  const spread = attribute.expression;
  return (
    ts.isCallExpression(spread) &&
    spread.expression.getText() === "gateProps" &&
    !/aria-describedby|[dD]escribedBy/.test(spread.getText())
  );
}

/**
 * The ways a native browser tooltip, or a tip the engine cannot keep, can get back into source. Each message is one
 * rule; `ui/tip.ts` is the only writer of `data-tip`.
 */
export function tipViolations(rel: string, text: string): string[] {
  const file = ts.createSourceFile(
    rel,
    text,
    ts.ScriptTarget.Latest,
    true,
    rel.endsWith("x") ? ts.ScriptKind.TSX : ts.ScriptKind.TS,
  );
  const owner = rel === "ui/tip.ts";
  const found: string[] = [];
  const report = (node: ts.Node, rule: string) => {
    const { line } = file.getLineAndCharacterOfPosition(node.getStart());
    found.push(`${rel}:${line + 1} ${rule}`);
  };
  const keyOf = (name: ts.PropertyName) =>
    ts.isIdentifier(name) || ts.isStringLiteral(name) ? name.text : "";

  const element = (node: ts.JsxOpeningElement | ts.JsxSelfClosingElement) => {
    const tag = node.tagName.getText();
    if (tag === "title") report(node, "no <title> element");
    const host = /^[a-z]/.test(tag);
    let tipped = false;
    const described = node.attributes.properties.some(
      (a) => ts.isJsxAttribute(a) && a.name.getText() === "aria-describedby",
    );
    for (const attribute of node.attributes.properties) {
      if (tipped && writesDescription(attribute)) {
        report(attribute, "tip() goes after any describedby");
      }
      if (described && dropsDescription(attribute)) {
        report(attribute, "gateProps() takes the describedby as own");
      }
      if (ts.isJsxSpreadAttribute(attribute)) {
        if (
          /^(tip|tipUnless|gateProps)\(/.test(attribute.expression.getText())
        ) {
          tipped = true;
        }
        if (host && tag !== "iframe" && spreadsTitle(attribute.expression)) {
          report(attribute, "no title on a host element");
        }
        continue;
      }
      const name = attribute.name.getText();
      if (name === "title" && host && tag !== "iframe") {
        report(attribute, "no title on a host element");
      }
      if (name === "data-tip" && !owner) {
        report(attribute, "data-tip is written only by tip()");
      }
      if (name === "aria-description") report(attribute, "no aria-description");
    }
  };

  const visit = (node: ts.Node) => {
    if (ts.isJsxOpeningElement(node) || ts.isJsxSelfClosingElement(node)) {
      element(node);
    } else if (ts.isPropertyAssignment(node)) {
      const key = keyOf(node.name);
      if (key === "data-tip" && !owner) {
        report(node, "data-tip is written only by tip()");
      }
      if (key === "aria-description") report(node, "no aria-description");
    } else if (
      ts.isBinaryExpression(node) &&
      node.operatorToken.kind === ts.SyntaxKind.EqualsToken &&
      ts.isPropertyAccessExpression(node.left) &&
      node.left.name.text === "title" &&
      node.left.expression.getText() !== "document" &&
      /element|node|el\b|button|input|current|target/i.test(
        node.left.expression.getText(),
      )
    ) {
      report(node, "no .title assignment");
    } else if (
      ts.isCallExpression(node) &&
      ts.isPropertyAccessExpression(node.expression) &&
      node.expression.name.text === "setAttribute"
    ) {
      const [first] = node.arguments;
      const attribute = first && ts.isStringLiteral(first) ? first.text : "";
      if (attribute === "title") report(node, 'no setAttribute("title")');
      if (attribute === "aria-description") {
        report(node, "no aria-description");
      }
      if (attribute === "data-tip" && !owner) {
        report(node, "data-tip is written only by tip()");
      }
    }
    ts.forEachChild(node, visit);
  };
  visit(file);
  return found;
}
