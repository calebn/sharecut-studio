import { useState } from "react";
import { loadCorrectionReport } from "../api";
import { Button, InlineError } from "../ui";
import { selfWait } from "../ui/disabledReason";

type ReportView =
  | { kind: "closed" }
  | { kind: "loading" }
  | { kind: "unavailable" }
  | { kind: "available"; report: Record<string, unknown> };

/** Mounted only for the selected, committed correction history step. */
export function CorrectionReport({
  projectPath,
  commandId,
}: {
  projectPath: string;
  commandId: string;
}) {
  const [view, setView] = useState<ReportView>({ kind: "closed" });
  async function load() {
    setView({ kind: "loading" });
    try {
      const result = await loadCorrectionReport(projectPath, commandId);
      setView(
        result.report_status === "available"
          ? { kind: "available", report: result.report }
          : { kind: "unavailable" },
      );
    } catch {
      setView({ kind: "unavailable" });
    }
  }
  return (
    <div>
      <Button
        disabledReason={
          view.kind === "loading"
            ? selfWait("Loading correction report.")
            : undefined
        }
        onClick={() =>
          view.kind === "available" ? setView({ kind: "closed" }) : void load()
        }
      >
        {view.kind === "unavailable"
          ? "Retry correction report"
          : view.kind === "available"
            ? "Hide correction report"
            : "Show correction report"}
      </Button>
      {view.kind === "unavailable" && (
        <InlineError message="The correction report is unavailable. The edit is saved." />
      )}
      {view.kind === "available" && (
        <pre className="history-raw">
          {JSON.stringify(view.report, null, 2)}
        </pre>
      )}
    </div>
  );
}
