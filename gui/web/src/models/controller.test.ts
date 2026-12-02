import { describe, expect, it } from "vitest";
import type {
  BootstrapJobSnapshot,
  BootstrapStatus,
  ModelStatus,
} from "../api";
import { DESKTOP_HOST } from "../test/renderWithModels";
import {
  UNSUPPORTED_SENTENCE,
  UNSUPPORTED_STATUS,
} from "../test/unsupportedStatus";
import {
  downloadRows,
  initialState,
  jobFailures,
  overlay,
  reduce,
  toolsOf,
} from "./controller";
import type { ModelFailure, ModelFailures } from "./types";

function row(over: Partial<ModelStatus> & { id: string }): ModelStatus {
  return {
    label: over.id,
    purpose: "purpose",
    tier: "recommended",
    model: over.id,
    size: "~1 MB",
    size_bytes: 1_000_000,
    state: "missing",
    ...over,
  };
}

const ROWS: ModelStatus[] = [
  row({
    id: "whisper",
    label: "Whisper speech model",
    tier: "required",
    model: "large-v3-turbo",
  }),
  row({ id: "rnnoise", label: "Noise reduction (RNNoise)" }),
  row({
    id: "word-aligner",
    label: "wav2vec2 base (ONNX, English)",
    model: "onnx-base",
    state: "update_needed",
  }),
  row({
    id: "speaker-ecapa",
    label: "Speaker recognition (ECAPA, ONNX)",
    state: "installed",
  }),
];

function status(over: Partial<BootstrapStatus> = {}): BootstrapStatus {
  return {
    ready: false,
    cdn_base: false,
    whisper_model: "large-v3-turbo",
    whisper_models: [],
    host: DESKTOP_HOST,
    tools: {
      ffmpeg: {
        state: "installed",
        source: "bundled",
        hint: null,
        version_problem: null,
      },
    },
    models: ROWS,
    ...over,
  };
}

function job(over: Partial<BootstrapJobSnapshot> = {}): BootstrapJobSnapshot {
  return {
    id: "j1",
    kind: "bootstrap",
    failed_components: [],
    components: ["whisper", "rnnoise"],
    whisper_model: "large-v3-turbo",
    status: "running",
    ...over,
  };
}

const kinds = (views: { state: { kind: string } }[]) =>
  views.map((v) => v.state.kind);

describe("statusLoaded for another size", () => {
  it("does not clear a Whisper failure with the installed row of a different size", () => {
    const failure: ModelFailure = { kind: null, plain: "Lost." };
    const chosen = reduce(
      { ...initialState, failures: { "whisper/large-v3": failure } },
      { type: "variantChosen", variant: "large-v3" },
    );
    const failed = reduce(chosen, {
      type: "failed",
      failures: { "whisper/large-v3": failure },
    });
    const small = status({
      whisper_model: "small.en",
      models: [row({ id: "whisper", model: "small.en", state: "installed" })],
    });
    expect(
      reduce(failed, { type: "statusLoaded", status: small }).failures,
    ).toEqual({ "whisper/large-v3": failure });
  });
});

describe("overlay", () => {
  it("keeps server order and reads the install state", () => {
    const views = overlay(status(), null, {});
    expect(views.map((v) => v.id)).toEqual([
      "whisper",
      "rnnoise",
      "word-aligner",
      "speaker-ecapa",
    ]);
    expect(kinds(views)).toEqual([
      "missing",
      "missing",
      "update_needed",
      "installed",
    ]);
    expect(views[0]).toMatchObject({
      tier: "required",
      size: "~1 MB",
      sizeBytes: 1_000_000,
      variant: "large-v3-turbo",
    });
    expect(views[1]!.variant).toBeNull();
  });

  it("reports an unsupported row with the server's sentence, even while a job lists it", () => {
    const views = overlay(
      UNSUPPORTED_STATUS,
      job({ components: ["whisper"] }),
      {},
      undefined,
      ["rnnoise"],
    );
    expect(views.map((v) => v.state)).toEqual(
      UNSUPPORTED_STATUS.models.map(() => ({
        kind: "unsupported",
        hint: UNSUPPORTED_SENTENCE,
      })),
    );
  });

  it("shows the downloading component with bytes and total and queues the others", () => {
    const views = overlay(
      status(),
      job({ download: { component: "whisper", bytes: 420, total: 1600 } }),
      {},
    );
    expect(views[0]!.state).toEqual({
      kind: "downloading",
      bytes: 420,
      total: 1600,
    });
    expect(views[1]!.state).toEqual({ kind: "queued" });
    expect(views[2]!.state).toEqual({ kind: "update_needed" });
  });

  it("keeps a null total so the bar is indeterminate", () => {
    const views = overlay(
      status(),
      job({ download: { component: "rnnoise", bytes: 5, total: null } }),
      {},
    );
    expect(views[1]!.state).toEqual({
      kind: "downloading",
      bytes: 5,
      total: null,
    });
    expect(views[0]!.state).toEqual({ kind: "queued" });
  });

  it("queues every component of a running job before the first byte", () => {
    const views = overlay(status(), job(), {});
    expect(kinds(views)).toEqual([
      "queued",
      "queued",
      "update_needed",
      "installed",
    ]);
  });

  it("attributes queued and downloading Whisper work to its size", () => {
    const fast = job({ whisper_model: "tiny.en" });
    expect(overlay(status(), fast, {})[0]!.state).toEqual({ kind: "missing" });
    expect(overlay(status(), fast, {}, "tiny.en")[0]!.state).toEqual({
      kind: "queued",
    });
    const downloading = job({
      whisper_model: "tiny.en",
      download: { component: "whisper", bytes: 5, total: 10 },
    });
    expect(overlay(status(), downloading, {})[0]!.state).toEqual({
      kind: "missing",
    });
    expect(overlay(status(), downloading, {}, "tiny.en")[0]!.state).toEqual({
      kind: "downloading",
      bytes: 5,
      total: 10,
    });
    expect(overlay(status(), downloading, {})[1]!.state).toEqual({
      kind: "queued",
    });
  });

  it("shows the rows Get was pressed on as queued before the server answers", () => {
    const views = overlay(status(), null, {}, undefined, ["rnnoise"]);
    expect(views.find((v) => v.id === "rnnoise")!.state).toEqual({
      kind: "queued",
    });
    expect(views.find((v) => v.id === "whisper")!.state).not.toEqual({
      kind: "queued",
    });
  });

  it("shows a failure on its row and not once the row is installed", () => {
    const failure: ModelFailure = { kind: "http", plain: "Not found." };
    expect(overlay(status(), null, { "rnnoise/": failure })[1]!.state).toEqual({
      kind: "failed",
      failure,
    });
    const installed = status({
      models: [row({ id: "rnnoise", state: "installed" })],
    });
    expect(overlay(installed, null, { "rnnoise/": failure })[0]!.state).toEqual(
      {
        kind: "installed",
      },
    );
  });

  it("shows a Whisper failure for the size asked for while the status describes another", () => {
    const failure: ModelFailure = { kind: null, plain: "Lost." };
    const small = status({
      whisper_model: "small.en",
      models: [row({ id: "whisper", model: "small.en", state: "installed" })],
    });
    expect(
      overlay(small, null, { "whisper/large-v3": failure }, "large-v3")[0]!
        .state,
    ).toEqual({
      kind: "failed",
      failure,
    });
    expect(
      overlay(small, null, { "whisper/large-v3": failure }, "small.en")[0]!
        .state,
    ).toEqual({
      kind: "installed",
    });
  });

  it("does not let a failure hide a live download of the same row", () => {
    const failure: ModelFailure = { kind: null, plain: "Old." };
    const views = overlay(
      status(),
      job({ download: { component: "rnnoise", bytes: 1, total: 2 } }),
      { "rnnoise/": failure },
    );
    expect(views[1]!.state.kind).toBe("downloading");
  });
});

describe("downloadRows", () => {
  it("marks the failed job variant and keeps the next component active", () => {
    const best = status();
    const fast = {
      ...job({
        components: ["whisper", "word-aligner"],
        whisper_model: "tiny.en",
        download: {
          component: "word-aligner",
          bytes: 10_000_000,
          total: 360_000_000,
        },
      }),
      failed_components: ["whisper"],
    };
    const selected = overlay(best, fast, {});
    expect(selected[0]).toMatchObject({
      id: "whisper",
      variant: "large-v3-turbo",
      state: { kind: "missing" },
    });
    expect(downloadRows(best, fast, {}, selected)).toMatchObject([
      {
        id: "whisper",
        variant: "tiny.en",
        state: { kind: "failed" },
      },
      {
        id: "word-aligner",
        state: { kind: "downloading", bytes: 10_000_000, total: 360_000_000 },
      },
    ]);
  });
});

describe("toolsOf", () => {
  it("reads ffmpeg from the tools block", () => {
    expect(
      toolsOf(
        status({
          tools: {
            ffmpeg: {
              state: "missing",
              source: "x",
              hint: "Reinstall.",
              version_problem: {
                kind: "mismatch",
                found: { ffmpeg: "9.0.2", ffprobe: "9.1.0" },
                needed: "9.0.2",
              },
            },
          },
        }),
      ),
    ).toEqual({
      ffmpeg: "missing",
      hint: "Reinstall.",
      versionProblem: {
        kind: "mismatch",
        found: { ffmpeg: "9.0.2", ffprobe: "9.1.0" },
        needed: "9.0.2",
      },
    });
    expect(toolsOf(null)).toEqual({
      ffmpeg: "missing",
      hint: null,
      versionProblem: null,
    });
  });

  it("treats a missing, unknown or empty version problem as none", () => {
    const tools = (version_problem: unknown) =>
      toolsOf(
        status({
          tools: {
            ffmpeg: {
              state: "missing",
              source: "x",
              hint: null,
              ...(version_problem === undefined ? {} : { version_problem }),
            } as never,
          },
        }),
      ).versionProblem;
    expect(tools(undefined)).toBeNull();
    expect(tools(null)).toBeNull();
    expect(
      tools({ kind: "other", found: { ffmpeg: "8.0.1" }, needed: "9.0.2" }),
    ).toBeNull();
    expect(
      tools({
        kind: "unsupported",
        found: { ffmpeg: null, ffprobe: null },
        needed: "9.0.2",
      }),
    ).toBeNull();
  });
});

describe("jobFailures", () => {
  const typed = {
    kind: "http",
    status: 404,
    plain: "The server has no RNNoise.",
  };
  const missingModels = ROWS.map((model) => ({
    ...model,
    state: "missing" as const,
  }));

  function displayedFailure(
    failures: ModelFailures,
    id: string,
    models: ModelStatus[] = missingModels,
  ): ModelFailure | undefined {
    const state = overlay(status({ models }), null, failures).find(
      (model) => model.id === id,
    )?.state;
    return state?.kind === "failed" ? state.failure : undefined;
  }

  it("reads a typed failure from the per-component result", () => {
    const failures = jobFailures(
      job({
        status: "error",
        result: {
          results: {
            whisper: { ok: true },
            rnnoise: { ok: false, error: typed.plain, failure: typed },
          },
        },
      }),
      ["whisper", "rnnoise"],
    );
    expect(failures).toEqual({
      "rnnoise/": { kind: "http", plain: typed.plain },
    });
  });

  it.each(["component", "job"])(
    "keeps the terminal command out of a %s pin failure",
    (source) => {
      const failure = {
        kind: "pin_mismatch",
        status: null,
        plain:
          "Unexpected model version. Run: podcast bootstrap --component whisper --upgrade",
      } as const;
      const failures = jobFailures(
        job({
          status: "error",
          failure,
          result:
            source === "component"
              ? { results: { whisper: { ok: false, failure } } }
              : null,
        }),
        ["whisper"],
      );
      expect(displayedFailure(failures, "whisper")).toEqual({
        kind: "pin_mismatch",
        plain: "The downloaded model is not the expected version.",
      });
    },
  );

  it.each(["component", "job"])(
    "names the speaker row by its sheet label in a %s failure",
    (source) => {
      const failure = {
        kind: "http",
        status: 404,
        plain:
          "Speaker recognition (ECAPA, ONNX) could not be downloaded: not found.",
      } as const;
      const failures = jobFailures(
        job({
          status: "error",
          failure,
          result:
            source === "component"
              ? { results: { "speaker-ecapa": { ok: false, failure } } }
              : null,
        }),
        ["speaker-ecapa"],
      );
      const plain = displayedFailure(failures, "speaker-ecapa")?.plain ?? "";
      expect(plain).toContain("Speaker split");
      expect(plain).not.toContain("ECAPA");
      expect(plain).not.toContain("ONNX");
    },
  );

  it("names the speaker row by its sheet label in a plain component error", () => {
    const failures = jobFailures(
      job({
        status: "error",
        result: {
          results: {
            "speaker-ecapa": {
              ok: false,
              error: "Speaker recognition (ECAPA, ONNX) is not installed.",
            },
          },
        },
      }),
      ["speaker-ecapa"],
    );
    expect(displayedFailure(failures, "speaker-ecapa")?.plain).toBe(
      "Speaker split is not installed.",
    );
  });

  it("falls back to the plain error text when no failure is typed", () => {
    const failures = jobFailures(
      job({
        status: "error",
        result: {
          results: {
            whisper: { ok: false, error: "Whisper could not be installed." },
          },
        },
      }),
      ["whisper"],
    );
    expect(failures).toEqual({
      "whisper/large-v3-turbo": {
        kind: null,
        plain: "Whisper could not be installed.",
      },
    });
  });

  it("charges every still-missing requested row with the job failure when there is no result", () => {
    const failures = jobFailures(
      job({
        status: "error",
        failure: { kind: "network", status: null, plain: "No connection." },
        result: null,
      }),
      ["whisper", "rnnoise"],
    );
    expect(displayedFailure(failures, "whisper")).toEqual({
      kind: "network",
      plain: "No connection.",
    });
    expect(displayedFailure(failures, "rnnoise")).toEqual({
      kind: "network",
      plain: "No connection.",
    });
  });

  it("uses the job error text when there is neither a result nor a typed failure", () => {
    const failures = jobFailures(
      job({ status: "error", error: "The download could not be completed." }),
      ["whisper"],
    );
    expect(displayedFailure(failures, "whisper")).toEqual({
      kind: null,
      plain: "The download could not be completed.",
    });
  });

  it.each([
    ["whisper", "Transcription"],
    ["word-aligner", "Word timing"],
    ["rnnoise", "Noise reduction"],
  ])("names %s by the sheet label in a component failure", (id, name) => {
    const model = ROWS.find((model) => model.id === id)!;
    const plain = `The download server couldn't provide ${model.label}.`;
    const failures = jobFailures(
      job({
        status: "error",
        result: {
          results: {
            [id]: { ok: false, failure: { kind: "http", plain } },
          },
        },
      }),
      [id],
    );
    expect(displayedFailure(failures, id)).toEqual({
      kind: "http",
      plain: `The download server couldn't provide ${name}.`,
    });
  });

  it.each(["typed", "plain"])(
    "keeps a known model's %s job failure off unrelated rows",
    (source) => {
      const text =
        "The download server refused access to Speaker recognition (ECAPA, ONNX).";
      const kind = source === "typed" ? "http" : null;
      const failures = jobFailures(
        job({
          status: "error",
          error: text,
          failure:
            source === "typed"
              ? { kind: "http", status: 403, plain: text }
              : null,
          result: null,
        }),
        ["speaker-ecapa", "whisper", "future-model"],
      );
      const models = [
        ...missingModels,
        row({ id: "future-model", label: "Future speech engine" }),
      ];
      expect(displayedFailure(failures, "speaker-ecapa", models)).toEqual({
        kind,
        plain: "The download server refused access to Speaker split.",
      });
      expect(displayedFailure(failures, "whisper", models)).toEqual({
        kind,
        plain: "The download failed.",
      });
      expect(displayedFailure(failures, "future-model", models)).toEqual({
        kind,
        plain: "The download failed.",
      });
    },
  );

  it("preserves an unknown component's own text", () => {
    const label = "Future $$ speech engine";
    const text = `${label} could not be installed.`;
    const failures = jobFailures(
      job({
        status: "error",
        result: { results: { "future-model": { ok: false, error: text } } },
      }),
      ["future-model"],
    );
    expect(
      displayedFailure(failures, "future-model", [
        ...missingModels,
        row({ id: "future-model", label }),
      ]),
    ).toEqual({ kind: null, plain: text });
  });

  it("labels a retained failure after the first status read succeeds", () => {
    const error =
      "The download server couldn't provide Noise reduction (RNNoise).";
    const failures = jobFailures(
      job({
        status: "error",
        result: { results: { rnnoise: { ok: false, error } } },
      }),
      ["rnnoise"],
    );
    const waiting = reduce(initialState, { type: "failed", failures });
    expect(waiting.status).toBeNull();
    const recovered = reduce(waiting, {
      type: "statusLoaded",
      status: status({ models: missingModels }),
    });
    expect(displayedFailure(recovered.failures, "rnnoise")).toEqual({
      kind: null,
      plain: "The download server couldn't provide Noise reduction.",
    });
  });

  it("reports nothing for an ok or cancelled job", () => {
    expect(
      jobFailures(job({ status: "ok", result: { results: {} } }), ["a"]),
    ).toEqual({});
    expect(jobFailures(job({ status: "cancelled" }), ["a"])).toEqual({});
  });
});

describe("reduce", () => {
  const failure: ModelFailure = { kind: null, plain: "Broke." };

  it("clears a failure when a new download of that row starts", () => {
    const state = reduce(
      {
        ...initialState,
        failures: { "whisper/large-v3-turbo": failure, "rnnoise/": failure },
      },
      { type: "downloadStarted", ids: ["rnnoise"], variant: "large-v3-turbo" },
    );
    expect(state.failures).toEqual({ "whisper/large-v3-turbo": failure });
  });

  it("clears a failure when refetched status says installed", () => {
    const state = reduce(
      {
        ...initialState,
        failures: {
          "speaker-ecapa/": failure,
          "whisper/large-v3-turbo": failure,
        },
      },
      {
        type: "statusLoaded",
        status: status({
          models: [
            row({ id: "whisper", state: "installed" }),
            row({ id: "rnnoise" }),
          ],
        }),
      },
    );
    expect(state.failures).toEqual({ "speaker-ecapa/": failure });
    expect(state.status?.models).toHaveLength(2);
  });

  it("keeps a live job and drops a terminal one", () => {
    const live = reduce(initialState, { type: "jobSeen", job: job() });
    expect(live.job?.id).toBe("j1");
    const done = reduce(live, {
      type: "jobSeen",
      job: job({ status: "ok" }),
    });
    expect(done.job).toBeNull();
  });

  it("adds terminal failures", () => {
    const state = reduce(initialState, {
      type: "failed",
      failures: { "whisper/large-v3-turbo": failure },
    });
    expect(state.failures).toEqual({ "whisper/large-v3-turbo": failure });
  });

  it("records a load error and clears it on the next status", () => {
    const errored = reduce(initialState, {
      type: "loadFailed",
      message: "Offline.",
    });
    expect(errored.loadError).toBe("Offline.");
    expect(
      reduce(errored, { type: "statusLoaded", status: status() }).loadError,
    ).toBeNull();
  });

  it("follows the chosen whisper variant, starting from the server's", () => {
    const loaded = reduce(initialState, {
      type: "statusLoaded",
      status: status(),
    });
    expect(loaded.variant).toBe("large-v3-turbo");
    const chosen = reduce(loaded, {
      type: "variantChosen",
      variant: "small.en",
    });
    expect(chosen.variant).toBe("small.en");
    const reloaded = reduce(chosen, {
      type: "statusLoaded",
      status: status({ whisper_model: "small.en" }),
    });
    expect(reloaded.variant).toBe("small.en");
  });
});

describe("failure ownership", () => {
  it("keeps both variants and clears only the variant observed installed", () => {
    const fast = { kind: null, plain: "Fast failed." };
    const best = { kind: null, plain: "Best failed." };
    const failed = {
      ...initialState,
      failures: {
        "whisper/tiny.en": fast,
        "whisper/large-v3-turbo": best,
      },
    };
    const loaded = reduce(failed, {
      type: "statusLoaded",
      status: status({
        models: [
          row({ id: "whisper", model: "large-v3-turbo", state: "installed" }),
        ],
      }),
    });
    expect(loaded.failures).toEqual({ "whisper/tiny.en": fast });
    const starting = reduce(failed, {
      type: "downloadStarted",
      ids: ["whisper"],
      variant: "tiny.en",
    });
    expect(starting.failures).toEqual({ "whisper/large-v3-turbo": best });
    expect(
      reduce(failed, { type: "variantChosen", variant: "small.en" }).failures,
    ).toEqual(failed.failures);
  });
});
