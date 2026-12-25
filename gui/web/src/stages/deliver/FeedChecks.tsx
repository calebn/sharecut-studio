import type { SystemIconName } from "../../system/icons";
import { SystemIcon } from "../../system/SystemIcon";
import type { Finding, Fix, Severity } from "../../types/feedView";
import { Button, Pill } from "../../ui";
import { tip } from "../../ui/tip";
import {
  findingSourceArgs,
  fixLabel,
  type OpenSource,
  openFindingSource,
  sortFindings,
} from "./feedLogic";

const GLYPH: Record<Severity, { icon: SystemIconName; word: string }> = {
  blocker: { icon: "octagon-alert", word: "Blocks the feed" },
  warn: { icon: "triangle-alert", word: "Worth fixing" },
  info: { icon: "circle-help", word: "Optional" },
};

type Props = {
  findings: readonly Finding[];
  summary: string;
  onFix: (fix: Fix) => void;
  /** Why a fix is not this link's to run, or null. Without it every fix runs. */
  blockOf?: (fix: Fix) => string | null;
  /** A link that can only read shows the findings without buttons. */
  readOnly?: boolean;
  inPlace?: (fix: Fix) => boolean;
  onOpenSource?: OpenSource;
  defaultOpen?: boolean;
  onToggle?: (open: boolean) => void;
};

/** Every finding, closed by default: the readiness strip already leads with the first one. */
export function FeedChecks({
  findings,
  summary,
  onFix,
  blockOf,
  readOnly = false,
  inPlace,
  onOpenSource,
  defaultOpen = false,
  onToggle,
}: Props) {
  if (findings.length === 0) return null;
  return (
    <details
      className="fd-checks"
      open={defaultOpen || undefined}
      onToggle={(event) => onToggle?.(event.currentTarget.open)}
    >
      <summary>
        <SystemIcon name="chevron-down" size={14} />
        <span>Checks</span>
        <span className="fd-checks-count">{summary}</span>
      </summary>
      <ul className="fd-findings">
        {sortFindings(findings).map((finding, at) => {
          const glyph = GLYPH[finding.severity];
          const fix =
            readOnly || (finding.fix && inPlace?.(finding.fix))
              ? null
              : finding.fix;
          const source =
            !readOnly && finding.fix === null && onOpenSource
              ? findingSourceArgs(finding)
              : null;
          return (
            <li
              key={`${finding.key}-${at}`}
              className="fd-finding"
              data-severity={finding.severity}
            >
              <SystemIcon
                name={glyph.icon}
                size={16}
                label={glyph.word}
                {...tip({ text: glyph.word, drawnOnly: true })}
              />
              <span className="fd-finding-text">{finding.message}</span>
              {finding.platform ? (
                <Pill tip={`Matters for ${finding.platform}`}>
                  {finding.platform}
                </Pill>
              ) : null}
              {fix ? (
                <Button
                  className="fd-finding-fix"
                  disabledReason={blockOf?.(fix) ?? undefined}
                  onClick={() => onFix(fix)}
                  aria-label={`${fixLabel(fix)}: ${finding.message}`}
                >
                  {fixLabel(fix)}
                </Button>
              ) : null}
              {source && onOpenSource ? (
                <Button
                  className="fd-finding-fix"
                  onClick={() => openFindingSource(onOpenSource, source)}
                  aria-label={`Edit chapters: ${finding.message}`}
                >
                  Edit chapters
                </Button>
              ) : null}
            </li>
          );
        })}
      </ul>
    </details>
  );
}
