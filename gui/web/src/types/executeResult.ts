export type ExecuteResult =
  | { status: "ok" }
  | {
      status: "disabled";
      reason: string;
      /** The command dealt with this outcome itself (it announced the failure in its own words, or the project changed under it); callers must not announce the reason again. */
      told?: true;
      hint?: true;
      outcome?: "busy" | "cancelled" | "failed";
    }
  | { status: "unknown" };
