import { act, render, screen } from "@testing-library/react";
import type { ComponentProps } from "react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useDawStore } from "../../state/dawStore";
import { minimalProject, sampleTrack } from "../../test/fixtures";
import type { StageId } from "../../types/stage";
import { StageCodeCover } from "./StageCodeCover";
import { StageHost } from "./StageHost";

type CoverModule = typeof import("./StageCodeCover");

const asked = vi.hoisted(() => [] as string[]);
const covered = vi.hoisted(() => [] as string[]);
const { prepareArrives, deliverArrives } = vi.hoisted(() => {
  const gate = () => {
    let resolve = () => {};
    const promise = new Promise<void>((done) => {
      resolve = done;
    });
    return { promise, resolve };
  };
  return { prepareArrives: gate(), deliverArrives: gate() };
});

// Each factory runs when the stage's code is first asked for, as its file would download.
vi.mock("../edit/EditWorkspace", () => {
  asked.push("edit");
  return { EditWorkspace: () => <p>Edit stage</p> };
});
vi.mock("./ReviewHost", () => {
  asked.push("review");
  return { ReviewHost: () => <p>Review stage</p> };
});
vi.mock("./PrepareStage", async () => {
  asked.push("prepare");
  await prepareArrives.promise;
  return { PrepareStage: () => <p>Prepare stage</p> };
});
vi.mock("./RecordStage", () => {
  asked.push("record");
  throw new TypeError("Failed to fetch dynamically imported module");
});
vi.mock("./DeliverStage", async () => {
  asked.push("deliver");
  await deliverArrives.promise;
  return { DeliverStage: () => <p>Deliver stage</p> };
});
vi.mock("./StageCodeCover", async (importOriginal) => {
  const { StageCodeCover } = await importOriginal<CoverModule>();
  return {
    StageCodeCover: (props: ComponentProps<typeof StageCodeCover>) => {
      covered.push(props.stage);
      return <StageCodeCover {...props} />;
    },
  };
});
vi.mock("./GuestDeliver", () => {
  asked.push("guestDeliver");
  return { GuestDeliver: () => <p>Guest Deliver stage</p> };
});

function open(stage: StageId, guestMode: string | null = null) {
  useDawStore
    .getState()
    .hydrate(
      guestMode ? "share:abc" : "/tmp/load/episode.sharecut",
      minimalProject({ tracks: [sampleTrack()] }),
    );
  useDawStore.setState({ stage, guestMode });
  return render(<StageHost guestShare={guestMode !== null} />);
}

beforeEach(() => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
});

afterEach(() => {
  vi.useRealTimers();
});

// In this order: a stage's code, once here, stays for the page.
describe("a stage's code", () => {
  it("is asked for as Review alone on a Viewer link, before and after its role is known", async () => {
    useDawStore.setState({ project: null, guestMode: null, stage: "edit" });
    const waiting = render(<StageHost guestShare />);
    await act(() => vi.advanceTimersByTimeAsync(10));
    expect(asked).toEqual(["review"]);
    waiting.unmount();

    open("review", "view");
    expect(await screen.findByText("Review stage")).toBeInTheDocument();
    await act(() => vi.advanceTimersByTimeAsync(10_000));
    expect(asked).toEqual(["review"]);
  });

  it("follows for the other stages an Editor link can open, two seconds later", async () => {
    open("review", "edit");
    await act(() => vi.advanceTimersByTimeAsync(1900));
    expect(asked).toEqual(["review"]);
    await act(() => vi.advanceTimersByTimeAsync(200));
    expect(asked.toSorted()).toEqual(["edit", "guestDeliver", "review"]);
  });

  it("shows the loading stage until it arrives", async () => {
    const { container } = open("prepare");
    const body = container.querySelector("[data-stage-host='prepare']");
    expect(body).toHaveAttribute("aria-busy", "true");
    prepareArrives.resolve();
    expect(await screen.findByText("Prepare stage")).toBeInTheDocument();
    expect(container.querySelector("[aria-busy='true']")).toBeNull();
  });

  it("tries once more by itself, then says so and leaves other stages alone", async () => {
    open("record");
    await act(() => vi.advanceTimersByTimeAsync(1400));
    expect(screen.queryByRole("alert")).toBeNull();
    await act(() => vi.advanceTimersByTimeAsync(200));
    const alert = await screen.findByRole("alert");
    expect(alert).toHaveTextContent("Record didn't load");
    expect(alert).toHaveTextContent(
      "Check that ShareCut is still running on this computer, then reload the page.",
    );
    expect(screen.getByRole("button", { name: "Reload" })).toBeInTheDocument();

    act(() => useDawStore.setState({ stage: "edit" }));
    expect(screen.getByText("Edit stage")).toBeInTheDocument();
    // Not even for one commit: a screen reader would say that Edit failed.
    expect(new Set(covered)).toEqual(new Set(["record"]));

    act(() => useDawStore.setState({ stage: "record" }));
    await act(() => vi.advanceTimersByTimeAsync(1600));
    expect(await screen.findByRole("alert")).toBeInTheDocument();
    act(() => useDawStore.setState({ stage: "deliver" }));
    expect(screen.queryByRole("alert")).toBeNull();
    deliverArrives.resolve();
    expect(await screen.findByText("Deliver stage")).toBeInTheDocument();
    expect(new Set(covered)).toEqual(new Set(["record"]));
  });
});

describe("a slow stage", () => {
  it("offers Retry only while the project itself is not here", async () => {
    vi.resetModules();
    vi.doMock("./PrepareStage", () => new Promise(() => {}));
    const { StageHost: Fresh } = await import("./StageHost");
    const { useDawStore: store } = await import("../../state/dawStore");
    store.setState({ project: null, guestMode: null, stage: "prepare" });
    render(<Fresh onRetryLoad={() => {}} />);
    await act(() => vi.advanceTimersByTimeAsync(4100));
    expect(screen.getByRole("button", { name: "Retry" })).toBeInTheDocument();
    act(() => store.setState({ project: minimalProject() }));
    expect(screen.queryByRole("button", { name: "Retry" })).toBeNull();
    expect(screen.getByText("Still loading…")).toBeInTheDocument();
  });

  it("shows when its second try works", async () => {
    vi.resetModules();
    let tries = 0;
    vi.doMock("./PrepareStage", () => ({
      get PrepareStage() {
        tries += 1;
        if (tries === 1)
          throw new TypeError("Importing a module script failed");
        return () => <p>Prepare at last</p>;
      },
    }));
    const { StageHost: Fresh } = await import("./StageHost");
    const { useDawStore: store } = await import("../../state/dawStore");
    store.getState().hydrate("/tmp/load/b.sharecut", minimalProject());
    store.setState({ guestMode: null, stage: "prepare" });
    render(<Fresh />);
    await act(() => vi.advanceTimersByTimeAsync(1600));
    expect(await screen.findByText("Prepare at last")).toBeInTheDocument();
    expect(screen.queryByRole("alert")).toBeNull();
  });
});

describe("StageCodeCover", () => {
  it("tells a guest what they can check", () => {
    render(<StageCodeCover stage="review" guest />);
    expect(screen.getByRole("alert")).toHaveTextContent("Review didn't load");
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Check your internet connection, then reload the page.",
    );
  });
});
