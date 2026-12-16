import { StatusRow } from "../../system/StatusRow";
import { InlineError } from "../../ui";
import type { AfterExport } from "./deliverFiles";
import type { ExportState } from "./deliverLogic";
import { ExportButton } from "./ExportButton";

type Props = {
  exportState: ExportState;
  blocker?: string;
  after?: AfterExport;
  showShortcut?: boolean;
  onExport: () => void;
  onCancel?: () => void;
};

export function ExportFoot({
  exportState,
  blocker,
  after,
  showShortcut,
  onExport,
  onCancel,
}: Props) {
  const running = exportState.phase === "running" ? exportState : null;
  return (
    <section className="dv-rail-foot" aria-label="Export">
      {running ? (
        <>
          <StatusRow
            state="running"
            title="Exporting"
            detail={running.detail}
            progress={running.progress ?? undefined}
            action={
              onCancel
                ? {
                    label: "Cancel export",
                    name: "Cancel export",
                    onAction: onCancel,
                    disabledReason: running.cancelReason,
                    focusKey: "export:cancel",
                    focusThen: "export:primary export:retry export:run",
                  }
                : undefined
            }
          />
          {running.cancelError ? (
            <InlineError message={`Cancel failed: ${running.cancelError}`} />
          ) : null}
        </>
      ) : null}
      <ExportButton
        exporting={Boolean(running)}
        failed={exportState.phase === "failed"}
        showShortcut={showShortcut}
        blocker={blocker}
        after={after}
        onExport={onExport}
      />
    </section>
  );
}
