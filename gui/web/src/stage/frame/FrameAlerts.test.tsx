import { act, render, screen, within } from "@testing-library/react";
import { memo, useContext, useSyncExternalStore } from "react";
import { expect, it, vi } from "vitest";
import { FrameAlertProvider, FrameAlertSlot, FrameAlerts } from "./FrameAlerts";
import {
  AlertStoreContext,
  createAlertStore,
  FRAME_ALERT_PRIORITY,
  useFrameAlert,
  useFrameAlertList,
} from "./useFrameAlert";

function Raise({ priority, title }: { priority: number; title: string }) {
  useFrameAlert(priority, { state: "failed", title });
  return null;
}

it("shows the most urgent alert in one slot and counts the others", () => {
  render(
    <FrameAlerts>
      <Raise priority={FRAME_ALERT_PRIORITY.failed + 1} title="Needs you" />
      <Raise priority={FRAME_ALERT_PRIORITY.failed} title="Run failed" />
    </FrameAlerts>,
  );
  expect(
    within(screen.getByRole("status")).getByText("Run failed"),
  ).toBeVisible();
  expect(screen.queryByText("Needs you")).toBeNull();
  expect(screen.getByRole("button", { name: "1 more alert" })).toBeVisible();
});

it("drops an alert when its component unmounts", () => {
  const { rerender } = render(
    <FrameAlerts>
      <Raise priority={FRAME_ALERT_PRIORITY.failed} title="Run failed" />
    </FrameAlerts>,
  );
  expect(screen.getByText("Run failed")).toBeVisible();
  rerender(<FrameAlerts>{null}</FrameAlerts>);
  expect(screen.queryByText("Run failed")).toBeNull();
  expect(screen.getByRole("status")).toBeEmptyDOMElement();
});

it("shows the newest of two alerts with the same priority", () => {
  render(
    <FrameAlerts>
      <Raise priority={FRAME_ALERT_PRIORITY.failed} title="First failure" />
      <Raise priority={FRAME_ALERT_PRIORITY.failed} title="Second failure" />
    </FrameAlerts>,
  );
  expect(screen.getByText("Second failure")).toBeVisible();
  expect(screen.queryByText("First failure")).toBeNull();
});

it("keeps the order of equal alerts when the earlier one re-renders", () => {
  const tree = (first: string) => (
    <FrameAlerts>
      <Raise priority={FRAME_ALERT_PRIORITY.failed} title={first} />
      <Raise priority={FRAME_ALERT_PRIORITY.failed} title="Newer failure" />
    </FrameAlerts>
  );
  const { rerender } = render(tree("Older failure"));
  rerender(tree("Older failure, updated"));
  expect(screen.getByText("Newer failure")).toBeVisible();
  expect(screen.queryByText("Older failure, updated")).toBeNull();
});

function RaiseList({ titles }: { titles: string[] }) {
  useFrameAlertList(
    titles.map((title) => ({ id: title, state: "needs-you", title })),
  );
  return null;
}

it("lists room alerts above job failures and drops the ones that go away", () => {
  const tree = (titles: string[]) => (
    <FrameAlerts>
      <Raise priority={FRAME_ALERT_PRIORITY.failed} title="Run failed" />
      <RaiseList titles={titles} />
    </FrameAlerts>
  );
  const { rerender } = render(tree(["Your mic stopped.", "You're muted."]));
  expect(screen.getByText("Your mic stopped.")).toBeVisible();
  expect(screen.getByRole("button", { name: "2 more alerts" })).toBeVisible();
  rerender(tree(["You're muted."]));
  expect(screen.getByText("You're muted.")).toBeVisible();
  expect(screen.queryByText("Your mic stopped.")).toBeNull();
  rerender(tree([]));
  expect(screen.getByText("Run failed")).toBeVisible();
});

function Sibling() {
  useFrameAlertList([
    { id: "mic", state: "failed", title: "Your mic stopped." },
  ]);
  return null;
}

it("shows an alert raised by a sibling of the slot, as a stage body is", () => {
  render(
    <FrameAlertProvider>
      <FrameAlertSlot />
      <Sibling />
    </FrameAlertProvider>,
  );
  expect(screen.getByText("Your mic stopped.")).toBeVisible();
});

it("suppresses snapshot rebuilds and listener calls for equivalent alert updates, and notifies on any real change", () => {
  const store = createAlertStore();
  const listener = vi.fn();
  store.subscribe(listener);

  const onAction = vi.fn();
  const onSecondary = vi.fn();
  const onTertiary = vi.fn();
  const onLinkClick = vi.fn();

  store.set("a", FRAME_ALERT_PRIORITY.failed, {
    state: "failed",
    title: "Audio unavailable",
    detail: "Retry when back online",
    progress: 0.5,
    action: {
      label: "Retry",
      name: "Retry audio",
      onAction,
    },
    linkAction: {
      label: "Download",
      href: "blob:x",
      download: "a.wav",
      onClick: onLinkClick,
    },
    secondaryAction: {
      label: "Save copy",
      onAction: onSecondary,
    },
    tertiaryAction: {
      label: "Drop",
      onAction: onTertiary,
    },
  });
  const firstSnapshot = store.getSnapshot();
  expect(listener).toHaveBeenCalledTimes(1);

  // Fresh object wrappers with identical primitive/callback fields must be a no-op.
  for (let i = 0; i < 5; i += 1) {
    store.set("a", FRAME_ALERT_PRIORITY.failed, {
      state: "failed",
      title: "Audio unavailable",
      detail: "Retry when back online",
      progress: 0.5,
      action: {
        label: "Retry",
        name: "Retry audio",
        onAction,
      },
      linkAction: {
        label: "Download",
        href: "blob:x",
        download: "a.wav",
        onClick: onLinkClick,
      },
      secondaryAction: {
        label: "Save copy",
        onAction: onSecondary,
      },
      tertiaryAction: {
        label: "Drop",
        onAction: onTertiary,
      },
    });
  }
  expect(store.getSnapshot()).toBe(firstSnapshot);
  expect(listener).toHaveBeenCalledTimes(1);

  // Clearing an unknown key is also a no-op.
  store.set("missing", 0, null);
  expect(store.getSnapshot()).toBe(firstSnapshot);
  expect(listener).toHaveBeenCalledTimes(1);

  // Changing action callback reference updates snapshot and notifies.
  const nextAction = vi.fn();
  store.set("a", FRAME_ALERT_PRIORITY.failed, {
    state: "failed",
    title: "Audio unavailable",
    detail: "Retry when back online",
    progress: 0.5,
    action: {
      label: "Retry",
      name: "Retry audio",
      onAction: nextAction,
    },
    linkAction: {
      label: "Download",
      href: "blob:x",
      download: "a.wav",
      onClick: onLinkClick,
    },
    secondaryAction: {
      label: "Save copy",
      onAction: onSecondary,
    },
    tertiaryAction: {
      label: "Drop",
      onAction: onTertiary,
    },
  });
  expect(store.getSnapshot()).not.toBe(firstSnapshot);
  expect(listener).toHaveBeenCalledTimes(2);

  // Changing disabledReason or priority updates snapshot and notifies.
  const secondSnapshot = store.getSnapshot();
  store.set("a", FRAME_ALERT_PRIORITY.failed, {
    state: "failed",
    title: "Audio unavailable",
    detail: "Retry when back online",
    progress: 0.5,
    action: {
      label: "Retry",
      name: "Retry audio",
      onAction: nextAction,
      disabledReason: "Offline",
    },
  });
  expect(store.getSnapshot()).not.toBe(secondSnapshot);
  expect(listener).toHaveBeenCalledTimes(3);

  const thirdSnapshot = store.getSnapshot();
  store.set("a", FRAME_ALERT_PRIORITY.needsYou, {
    state: "failed",
    title: "Audio unavailable",
    detail: "Retry when back online",
    progress: 0.5,
    action: {
      label: "Retry",
      name: "Retry audio",
      onAction: nextAction,
      disabledReason: "Offline",
    },
  });
  expect(store.getSnapshot()).not.toBe(thirdSnapshot);
  expect(listener).toHaveBeenCalledTimes(4);

  // Clearing an active alert notifies and empties snapshot.
  store.set("a", 0, null);
  expect(store.getSnapshot()).toEqual([]);
  expect(listener).toHaveBeenCalledTimes(5);
});

it("suppresses FrameAlertSlot re-renders when useFrameAlertList receives equivalent rows", () => {
  const renders = vi.fn();
  const MemoConsumer = memo(function MemoConsumer() {
    const store = useContext(AlertStoreContext)!;
    useSyncExternalStore(
      (listener) => store.subscribe(listener),
      () => store.getSnapshot(),
    );
    renders();
    return null;
  });
  const tree = (title: string) => (
    <FrameAlertProvider>
      <MemoConsumer />
      <FrameAlertSlot />
      <RaiseList titles={[title]} />
    </FrameAlertProvider>
  );
  const { rerender } = render(tree("Mic muted"));
  const afterMount = renders.mock.calls.length;
  act(() => {
    rerender(tree("Mic muted"));
  });
  expect(renders).toHaveBeenCalledTimes(afterMount);

  act(() => {
    rerender(tree("Mic unplugged"));
  });
  expect(renders).toHaveBeenCalledTimes(afterMount + 1);
});
