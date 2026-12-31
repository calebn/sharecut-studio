import {
  lazy,
  type ReactElement,
  Suspense,
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { flushSync } from "react-dom";
import { isLinkEnded, loadReviewBootstrap, markLinkEnded } from "./api";
import { forgetLinkAudio } from "./audio/chunkCache";
import {
  classifyBootstrapFailure,
  type GuestLoadFailure,
  guestLoadCover,
} from "./guestLoadFailure";
import { withAbortTimeout } from "./utils/abortTimeout";
import { ApiError } from "./utils/apiError";
import { readNotServed, requestedEpisodeName } from "./utils/notServed";
import { isSavedCopyFresh } from "./utils/savedCopyAge";
import "./styles/daw.css";
import "./stage/edit/script/registerTranscriptSelectionFollower";
import { OpenProjectFileHost } from "./desktop/OpenProjectFileHost";
import { FeatureProvider } from "./extensions/FeatureProvider";
import {
  useFeaturesReady,
  useHasFeature,
  useRetryFeatures,
} from "./extensions/FeaturesContext";
import { FEATURE_SHARE_UI_ROUTES } from "./extensions/features";
import { AskDialog } from "./feedback/AskDialog";
import { useBackOnline } from "./hooks/useBackOnline";
import { CONFIRM_TIMEOUT_MS, useDeadLinkWatch } from "./hooks/useDeadLinkWatch";
import { ModelsProvider } from "./models";
import { RoomLoadBoundary } from "./record/RoomLoadBoundary";
import { StudioLoadBoundary } from "./StudioLoadBoundary";
import {
  clearOfflineSnapshot,
  loadOfflineSnapshot,
  retireOfflineSnapshot,
} from "./services/offlineQueue/offlineStore";
import { unsentEditsNote } from "./services/offlineQueue/unsentEditsNote";
import { isShareProjectKey, shareProjectKey } from "./shareMode";
import { projectPathAt, type ShareRoute, shareRouteAt } from "./shareRoute";
import { GuestLoadingScreen } from "./stage/frame/GuestLoadingScreen";
import { ReviewLoadingScreen } from "./stage/frame/ReviewLoadingScreen";
import { StageLoading } from "./stage/frame/StageLoading";
import { GuestPageCover, NotServedCover } from "./stage/frame/StatusCovers";
import { composerPatch, initialSession } from "./state/composerSession";
import { useDawStore } from "./state/dawStore";
import { useHostBackCount } from "./state/hostReach";
import { clearOutbox } from "./state/outboxStore";
import {
  SavedCopyDateContext,
  subscribeSavedCopyReopen,
} from "./state/savedCopy";
import { cleanShareName } from "./state/shareName";
import { classifyStorageError, storageSentence } from "./state/storageHealth";
import { DawProvider } from "./state/store";
import {
  collectKeptPosts,
  collectUnsent,
  type UnsentText,
} from "./state/unsentText";
import { OpenBundleHost } from "./system/importSheet/OpenBundleHost";
import type { ProjectView } from "./types/project";
import { ErrorScreen } from "./ui";
import { isGuestPage } from "./utils/guestPage";
import { peekOpenStage } from "./utils/openIntent";
import { projectNameFromPath } from "./utils/projectUrl";
import { entryOf, shouldPrefetchStudio } from "./utils/studioPrefetch";

if (shouldPrefetchStudio(window.location, readNotServed() !== null)) {
  void (isGuestPage() ? import("./dawApp") : import("./hostDawApp"));
}

const DawApp = lazy(() =>
  import("./dawApp").then((m) => ({ default: m.DawApp })),
);

const HostDawApp = lazy(() =>
  import("./hostDawApp").then((m) => ({ default: m.HostDawApp })),
);

const GuestRoomApp = lazy(() =>
  import("./record/GuestRoomApp").then((m) => ({ default: m.GuestRoomApp })),
);

function projectPathFromQuery(): string | null {
  return projectPathAt(window.location.search);
}

function shareRouteFromLocation(): ShareRoute | null {
  return shareRouteAt(window.location.pathname, window.location.search);
}

type BootstrapError =
  | { failure: GuestLoadFailure; unsent?: UnsentText[]; note?: string }
  | { message: string; hint?: string };
type GuestAccess = {
  key: string;
  mode: string;
  capabilities: string[] | null;
  transcriptWords: boolean;
  videoEnabled: boolean;
  author: string | null;
  /** The episode's name, when the link's answer or its saved copy gave one. */
  name: string | null;
};
type CachedGuestProject = {
  key: string;
  project: ProjectView;
  savedAt: number | null;
};
type BootstrapRequest = {
  projectPath: string | null;
  reviewToken: string | null;
  recordToken: string | null;
  featuresReady: boolean;
  shareRoutesEnabled: boolean;
  attempt: number;
};
type BootstrapObservation = {
  request: BootstrapRequest;
  status: "pending" | "settled";
  guest: GuestAccess | null;
  cached: CachedGuestProject | null;
  error: BootstrapError | null;
};
type BootstrapOutcome =
  | { kind: "online"; guest: GuestAccess }
  | { kind: "cached"; guest: GuestAccess; cached: CachedGuestProject }
  | { kind: "error"; error: BootstrapError };

type HomeScreenState =
  | { status: "loading" }
  | { status: "ready"; element: ReactElement }
  | { status: "failed" };

/**
 * Home once its chunk loads. Not `lazy`, because a Suspense fallback holds for
 * 300 ms and would delay Home on every load. The studio prefetch waits for Home
 * so the two do not share a slow connection.
 */
function useHomeScreen(wanted: boolean): HomeScreenState {
  const [state, setState] = useState<HomeScreenState>({ status: "loading" });
  useEffect(() => {
    if (!wanted) return;
    void import("./stages/home/HomeScreen").then(
      (m) => {
        setState({ status: "ready", element: <m.HomeScreen /> });
        // A failed prefetch is ignored here; the lazy load reports its own failure.
        import("./hostDawApp").catch(() => {});
      },
      () => setState({ status: "failed" }),
    );
  }, [wanted]);
  return state;
}

function isHostAccessDenial(error: unknown): boolean {
  return (
    error instanceof ApiError &&
    error.status === 403 &&
    (error.code === "share_acl_denied" || error.code === "share_token_mismatch")
  );
}

function sameRequest(a: BootstrapRequest, b: BootstrapRequest) {
  return (
    a.projectPath === b.projectPath &&
    a.reviewToken === b.reviewToken &&
    a.recordToken === b.recordToken &&
    a.featuresReady === b.featuresReady &&
    a.shareRoutesEnabled === b.shareRoutesEnabled &&
    a.attempt === b.attempt
  );
}

/** How long a cover with no automatic retry counts an unanswered attempt as trying. */
const ATTEMPT_PATIENCE_MS = 30_000;

const COPY_RETRY_MS = 30_000;

/** Attempts for one link kept in flight: the newest and the two before it. */
const MAX_ATTEMPTS_IN_FLIGHT = 3;

function abortAll(flight: AbortController[]) {
  for (const controller of flight.splice(0)) controller.abort();
}

type Standing = "newest" | "replaced" | "gone";

function bootstrapFailureKind(error: BootstrapError | null) {
  return error && "failure" in error ? error.failure.kind : null;
}

/**
 * What an attempt's outcome does to the observation. A replaced attempt (a
 * later attempt for the same link took over) is not thrown away: its answer
 * with the episode opens it, unless the episode is already open or the
 * failure now held says the link is gone or its published version unavailable,
 * and nothing else it says counts. Pending or
 * settled does not matter: a newer attempt that failed fast leaves nothing
 * pending while an older, slower one is still on its way. Once the episode is
 * open the other attempts are aborted, but one that answers anyway can only
 * refresh it (the newest). Definitive published-version refusal also closes a saved copy.
 */
function settleBootstrap(
  state: BootstrapObservation,
  request: BootstrapRequest,
  standing: Standing,
  completed: BootstrapOutcome | null,
): BootstrapObservation {
  const token = request.reviewToken;
  if (standing === "gone" || token === null) return state;
  // An ended link stays ended: no answer, even a late 200, reopens it.
  if (isLinkEnded(token)) return state;
  const open = state.guest?.key === shareProjectKey(token);
  if (standing === "replaced") {
    const failure = bootstrapFailureKind(state.error);
    return completed?.kind === "online" &&
      !open &&
      failure !== "bad-link" &&
      failure !== "published-unavailable"
      ? { ...state, status: "settled", guest: completed.guest, error: null }
      : state;
  }
  if (state.request !== request) return state;
  if (completed?.kind === "online") {
    return { ...state, status: "settled", guest: completed.guest, error: null };
  }
  if (
    completed?.kind === "error" &&
    bootstrapFailureKind(completed.error) === "published-unavailable"
  ) {
    return {
      ...state,
      status: "settled",
      guest: null,
      cached: null,
      error: completed.error,
    };
  }
  if (open) return { ...state, status: "settled" };
  if (completed?.kind === "cached") {
    return {
      ...state,
      status: "settled",
      guest: completed.guest,
      cached: completed.cached,
      error: null,
    };
  }
  if (completed?.kind === "error") {
    return { ...state, status: "settled", error: completed.error };
  }
  return { ...state, status: "settled" };
}

function admitBootstrap(
  request: BootstrapRequest,
  previous: BootstrapObservation | null,
): BootstrapObservation {
  const retained: BootstrapObservation = previous
    ? { ...previous, request }
    : {
        request,
        status: request.reviewToken ? "pending" : "settled",
        guest: null,
        cached: null,
        error: null,
      };
  if (!request.featuresReady) return retained;
  if (request.reviewToken && isLinkEnded(request.reviewToken)) {
    return { ...retained, status: "settled" };
  }
  if (
    (request.reviewToken || request.recordToken) &&
    !request.shareRoutesEnabled
  ) {
    return {
      ...retained,
      status: "settled",
      error: request.reviewToken
        ? { failure: { kind: "no-review-routes" } }
        : {
            message:
              "Share / guest routes (review and record) are not available (online extension not loaded).",
          },
    };
  }
  if (request.recordToken) {
    return { ...retained, status: "settled", guest: null, error: null };
  }
  // A new attempt for the same review link keeps showing why the last one
  // failed, so the cover and its button stay on screen while it runs.
  const holdsError =
    request.reviewToken !== null &&
    previous?.request.reviewToken === request.reviewToken &&
    previous.request.featuresReady === request.featuresReady;
  return {
    ...retained,
    status: request.reviewToken ? "pending" : "settled",
    error: holdsError ? retained.error : null,
  };
}

function AppInner({ bootName }: { bootName: string | null }) {
  const shareRoute = shareRouteFromLocation();
  const reviewToken = shareRoute?.kind === "review" ? shareRoute.token : null;
  const recordToken = shareRoute?.kind === "record" ? shareRoute.token : null;
  const featuresReady = useFeaturesReady();
  const retryFeatures = useRetryFeatures();
  const shareRoutesEnabled = useHasFeature(FEATURE_SHARE_UI_ROUTES);
  const projectPath = projectPathFromQuery();
  const home = useHomeScreen(entryOf(window.location) === "home");
  const [attempt, setAttempt] = useState(0);
  const input: BootstrapRequest = {
    projectPath,
    reviewToken,
    recordToken,
    featuresReady,
    shareRoutesEnabled,
    attempt,
  };
  const [bootstrap, setBootstrap] = useState(() => admitBootstrap(input, null));
  let current = bootstrap;
  if (!sameRequest(bootstrap.request, input)) {
    current = admitBootstrap(input, bootstrap);
    setBootstrap(current);
  }
  const { request, guest, cached: cachedGuestProject, error } = current;
  const shareKey = guest?.key ?? null;
  const guestMode = guest?.mode ?? null;
  const shareCapabilities = guest?.capabilities ?? null;
  const shareTranscriptWords = guest?.transcriptWords ?? false;
  const shareVideoEnabled = guest?.videoEnabled ?? false;
  const shareAuthor = guest?.author ?? null;
  // The page's own name stands in until the link's answer or its saved copy has one,
  // and stays when neither carries a name.
  const shareName = guest?.name ?? (reviewToken ? bootName : null);
  const shareBootstrapping = current.status === "pending";
  // A hung features call is not a dead button: asking again replaces it.
  const retry = () => {
    if (!featuresReady) retryFeatures();
    setAttempt((n) => n + 1);
  };
  const projectLoading = () =>
    reviewToken || shareKey || isShareProjectKey(projectPath ?? "") ? (
      <ReviewLoadingScreen name={shareName} onRetry={retry} />
    ) : (
      <StageLoading
        stage={
          (projectPath && peekOpenStage(projectPath)) ||
          (reviewToken ? "review" : "prepare")
        }
        name={projectPath ? projectNameFromPath(projectPath) : undefined}
        onRetry={() => window.location.reload()}
      />
    );

  useBackOnline(
    error !== null &&
      "failure" in error &&
      error.failure.kind === "offline" &&
      !shareBootstrapping,
    attempt,
    retry,
  );

  const autoRetryMs =
    error && "failure" in error
      ? guestLoadCover(error.failure).autoRetryMs
      : null;

  // A cover that retries by itself replaces a hung attempt at its delay. One
  // that does not would leave a pressed button "Trying…" for good, so an
  // attempt still unanswered after the patience stops counting as trying: the
  // button returns and can be pressed again. The attempt stays in flight and is
  // judged like any other when it answers.
  const [stalledAttempt, setStalledAttempt] = useState<number | null>(null);
  const waiting = shareBootstrapping && error !== null && autoRetryMs === null;
  useEffect(() => {
    if (!waiting) return;
    const timer = window.setTimeout(
      () => setStalledAttempt(attempt),
      ATTEMPT_PATIENCE_MS,
    );
    return () => window.clearTimeout(timer);
  }, [waiting, attempt]);
  const trying =
    shareBootstrapping && error !== null && stalledAttempt !== attempt;

  // Counts from the start of each attempt and keeps counting while one is in
  // flight: the request has no timeout, so a hung attempt is replaced after the
  // delay instead of ending the retries. A press starts a new attempt, and so
  // a new count.
  useEffect(() => {
    if (autoRetryMs === null) return;
    const timer = window.setTimeout(
      () => setAttempt((n) => n + 1),
      autoRetryMs,
    );
    return () => window.clearTimeout(timer);
  }, [autoRetryMs, attempt]);

  const readsCopy =
    reviewToken !== null &&
    shareKey !== null &&
    shareCapabilities === null &&
    cachedGuestProject !== null &&
    !error;
  const committedCopyKey = useRef<string | null>(null);
  useLayoutEffect(() => {
    committedCopyKey.current =
      readsCopy && cachedGuestProject.key === shareKey ? shareKey : null;
  }, [cachedGuestProject, readsCopy, shareKey]);
  const copyIdle = readsCopy && !shareBootstrapping;
  useBackOnline(copyIdle, attempt, retry);
  useEffect(() => {
    if (!readsCopy) return;
    const timer = window.setTimeout(
      () => setAttempt((n) => n + 1),
      COPY_RETRY_MS,
    );
    return () => window.clearTimeout(timer);
  }, [readsCopy, attempt]);
  useLayoutEffect(() => {
    if (!readsCopy) return;
    return subscribeSavedCopyReopen(() => setAttempt((n) => n + 1));
  }, [readsCopy]);
  const backSeq = useHostBackCount(reviewToken);
  const seenBack = useRef(backSeq);
  useEffect(() => {
    if (backSeq === seenBack.current || !copyIdle) return;
    seenBack.current = backSeq;
    setAttempt((n) => n + 1);
  }, [backSeq, copyIdle]);

  // Tells an attempt whether a later one for the same link replaced it, or the
  // link changed or the page left (the effect's cleanup runs for both, so it
  // cannot tell them apart). The generation moves whenever the link does, so an
  // attempt for a link the guest left and came back to stays gone.
  // It also owns each attempt's AbortController. A request has no timeout, so
  // a host that hangs would otherwise collect one open request per retry and
  // use up the browser's connections to it, and a host that came back would
  // stay unreachable. At most MAX_ATTEMPTS_IN_FLIGHT are kept: the newest and
  // the ones before it, so a slow host can still answer a replaced attempt.
  const attempts = useRef<{
    newest: BootstrapRequest | null;
    link: string;
    generation: number;
    flight: AbortController[];
  }>({ newest: null, link: "", generation: 0, flight: [] });
  useEffect(() => {
    const link = `${request.reviewToken}|${request.recordToken}|${request.featuresReady}|${request.shareRoutesEnabled}`;
    const now = attempts.current;
    if (link !== now.link) {
      now.link = link;
      now.generation += 1;
      abortAll(now.flight);
    }
    now.newest = request;
    return () => {
      now.newest = null;
    };
  }, [request]);

  useEffect(() => {
    const tracker = attempts.current;
    return () => abortAll(tracker.flight);
  }, []);

  const endSession = useCallback(
    (token: string, kind: "bad-link" | "restricted" = "bad-link") => {
      const tracker = attempts.current;
      if (tracker.newest?.reviewToken !== token || isLinkEnded(token)) return;
      markLinkEnded(token);
      abortAll(tracker.flight);
      void Promise.all([collectKeptPosts(token), unsentEditsNote(token)]).then(
        ([kept, note]) => {
          if (tracker.newest?.reviewToken === token) {
            flushSync(() => {
              const store = useDawStore.getState();
              let unsent = kept;
              if (store.projectPath === shareProjectKey(token)) {
                unsent = collectUnsent(kept);
                store.setIsPlaying(false);
                useDawStore.setState(composerPatch(initialSession));
              }
              setBootstrap((state) =>
                state.request.reviewToken === token
                  ? {
                      ...state,
                      status: "settled",
                      guest: null,
                      cached: null,
                      error: { failure: { kind }, unsent, note },
                    }
                  : state,
              );
            });
          }
          void retireOfflineSnapshot(token);
          void forgetLinkAudio(token);
        },
      );
    },
    [],
  );
  useDeadLinkWatch(shareKey ? reviewToken : null, endSession);

  useEffect(() => {
    const { featuresReady, shareRoutesEnabled, reviewToken, recordToken } =
      request;
    if (!featuresReady || !shareRoutesEnabled || !reviewToken || recordToken)
      return;
    if (isLinkEnded(reviewToken)) return;
    const tracker = attempts.current;
    const generation = tracker.generation;
    const confirmingCopy =
      committedCopyKey.current === shareProjectKey(reviewToken);
    const controller = new AbortController();
    tracker.flight.push(controller);
    while (tracker.flight.length > MAX_ATTEMPTS_IN_FLIGHT) {
      tracker.flight.shift()?.abort();
    }
    const standing = (): Standing =>
      tracker.newest === request
        ? "newest"
        : tracker.newest !== null && tracker.generation === generation
          ? "replaced"
          : "gone";
    void (async () => {
      let outcome: BootstrapOutcome | null = null;
      try {
        const bootstrap = await loadReviewBootstrap(
          reviewToken,
          controller.signal,
        ).catch((error: unknown) => {
          if (
            !confirmingCopy ||
            !isHostAccessDenial(error) ||
            controller.signal.aborted ||
            standing() !== "newest"
          ) {
            throw error;
          }
          return withAbortTimeout(
            CONFIRM_TIMEOUT_MS,
            "The server didn't answer.",
            (signal) => loadReviewBootstrap(reviewToken, signal),
            controller.signal,
          );
        });
        const caps = bootstrap.capabilities ?? [];
        if (standing() === "gone") return;
        if (!caps.includes("view")) {
          outcome = { kind: "error", error: { failure: { kind: "bad-link" } } };
          return;
        }
        outcome = {
          kind: "online",
          guest: {
            key: shareProjectKey(reviewToken),
            mode: bootstrap.guest_mode ?? "view",
            capabilities: caps,
            transcriptWords: bootstrap.reads_transcript_words,
            videoEnabled: bootstrap.video_enabled === true,
            author: bootstrap.author ?? null,
            name: cleanShareName(bootstrap.meta?.name),
          },
        };
      } catch (e: unknown) {
        // Abandoned on purpose (the episode opened elsewhere, or the link or
        // page went away): there is nothing to show or to save.
        if (controller.signal.aborted || standing() !== "newest") return;
        if (isHostAccessDenial(e)) {
          endSession(reviewToken, "restricted");
          return;
        }
        const failure = classifyBootstrapFailure(e, navigator.onLine !== false);
        if (failure.kind === "bad-link") {
          let unsent: UnsentText[] | undefined;
          let note: string | undefined;
          if (e instanceof ApiError && e.code === "share_not_found") {
            const kept = await collectKeptPosts(reviewToken);
            unsent = collectUnsent(kept);
            note = await unsentEditsNote(reviewToken);
            void clearOfflineSnapshot(reviewToken).catch(() => undefined);
            void clearOutbox(reviewToken).catch(() => undefined);
            void forgetLinkAudio(reviewToken);
          }
          outcome = {
            kind: "error",
            error: {
              failure,
              ...(unsent?.length ? { unsent } : {}),
              ...(note ? { note } : {}),
            },
          };
          return;
        }
        if (failure.kind === "published-unavailable") {
          outcome = { kind: "error", error: { failure } };
          return;
        }
        // A saved copy that cannot be read is no saved copy: the guest still
        // gets the cover for the failure, never the host's Home.
        let browserBlocksCopy = false;
        const saved = await loadOfflineSnapshot(reviewToken).catch(
          (readError: unknown) => {
            // Only a refused database is told on reload; a missing copy or one too big to fit is not.
            browserBlocksCopy = classifyStorageError(readError) === "blocked";
            return undefined;
          },
        );
        if (standing() !== "newest") return;
        const cachedProject = saved?.project as ProjectView | undefined;
        if (
          cachedProject &&
          typeof cachedProject === "object" &&
          isSavedCopyFresh(saved?.saved_at)
        ) {
          const key = shareProjectKey(reviewToken);
          outcome = {
            kind: "cached",
            guest: {
              key,
              mode: "view",
              capabilities: null,
              transcriptWords: false,
              videoEnabled: false,
              author: null,
              name: cleanShareName(cachedProject.meta?.name),
            },
            cached: {
              key,
              project: cachedProject,
              savedAt: saved?.saved_at ?? null,
            },
          };
          return;
        }
        outcome = {
          kind: "error",
          error: browserBlocksCopy
            ? { failure, note: storageSentence("blocked") }
            : { failure },
        };
      } finally {
        tracker.flight = tracker.flight.filter((one) => one !== controller);
        const now = standing();
        // The episode opening, live or as the saved copy, makes the other
        // attempts pointless. An older answer ignored on an open copy must
        // leave the current attempt and its confirmation running.
        if (
          (outcome?.kind === "online" || outcome?.kind === "cached") &&
          now !== "gone" &&
          (now === "newest" ||
            committedCopyKey.current !== shareProjectKey(reviewToken))
        ) {
          abortAll(tracker.flight);
        }
        if (now !== "gone") {
          const completed = outcome;
          setBootstrap((state) =>
            settleBootstrap(state, request, now, completed),
          );
        }
      }
    })();
  }, [request, endSession]);

  if (recordToken && !error) {
    return (
      <RoomLoadBoundary>
        <Suspense
          fallback={
            <GuestLoadingScreen
              label="Joining the room…"
              onRetry={() => window.location.reload()}
            />
          }
        >
          <GuestRoomApp token={recordToken} />
        </Suspense>
      </RoomLoadBoundary>
    );
  }
  if (
    reviewToken &&
    (!featuresReady || (shareBootstrapping && !error && !shareKey))
  ) {
    return <ReviewLoadingScreen name={shareName} onRetry={retry} />;
  }
  if (!featuresReady) {
    return projectLoading();
  }
  if (error && "failure" in error) {
    return (
      <GuestPageCover
        failure={error.failure}
        trying={trying}
        onRetry={retry}
        unsent={error.unsent}
        note={error.note}
      />
    );
  }
  if (error) {
    return <ErrorScreen message={error.message} hint={error.hint} />;
  }

  if (shareKey) {
    return (
      <DawProvider
        projectPath={shareKey}
        initialProject={
          cachedGuestProject?.key === shareKey
            ? cachedGuestProject.project
            : null
        }
        guestMode={guestMode}
        shareCapabilities={shareCapabilities}
        shareTranscriptWords={shareTranscriptWords}
        shareVideoEnabled={shareVideoEnabled}
        shareAuthor={shareAuthor}
        shareName={shareName}
      >
        <Suspense fallback={projectLoading()}>
          <SavedCopyDateContext.Provider
            value={
              cachedGuestProject?.key === shareKey
                ? cachedGuestProject.savedAt
                : null
            }
          >
            <DawApp guestShare />
          </SavedCopyDateContext.Provider>
        </Suspense>
      </DawProvider>
    );
  }

  if (!projectPath) {
    if (home.status === "failed") {
      return (
        <ErrorScreen
          message="ShareCut couldn't open Home."
          hint="Check that ShareCut is still running on this computer."
          action={{ label: "Reload", onClick: () => window.location.reload() }}
        />
      );
    }
    return home.status === "ready" ? home.element : projectLoading();
  }

  return (
    <DawProvider projectPath={projectPath} initialProject={null}>
      <Suspense fallback={projectLoading()}>
        <HostDawApp />
      </Suspense>
    </DawProvider>
  );
}

export default function App({ bootName = null }: { bootName?: string | null }) {
  const notServed = readNotServed();
  if (notServed) {
    return (
      <NotServedCover
        notServed={notServed}
        requestedName={requestedEpisodeName(window.location.search)}
        onNavigate={(href) => window.location.assign(href)}
      />
    );
  }
  const guest = isGuestPage();
  const inner = <AppInner bootName={bootName} />;
  return (
    <StudioLoadBoundary guest={guest}>
      <FeatureProvider>
        {guest ? inner : <ModelsProvider>{inner}</ModelsProvider>}
        <AskDialog />
        {guest ? null : <OpenProjectFileHost />}
        {guest ? null : <OpenBundleHost />}
      </FeatureProvider>
    </StudioLoadBoundary>
  );
}
