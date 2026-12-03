import type { ShareLinkWarning } from "../../../stages/deliver/shareLogic";

/** A link just made works with a caveat: the sentence, then the guide on its own 44 px line. No role: it sits in a polite region. */
export function ShareWarningNote({ warning }: { warning: ShareLinkWarning }) {
  return (
    <p className="share-warning" data-warning={warning.code}>
      {warning.text}{" "}
      <a
        className="share-warning-guide"
        href={warning.guide.href}
        target="_blank"
        rel="noreferrer"
      >
        {warning.guide.label}{" "}
        <span className="sr-only">(opens in a new tab)</span>
      </a>
    </p>
  );
}
