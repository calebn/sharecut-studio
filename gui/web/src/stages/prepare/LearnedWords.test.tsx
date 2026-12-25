import { act, fireEvent, render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GlossaryListEntryResponse } from "../../types/api.generated";
import { LearnedWords } from "./LearnedWords";
import type { WordListState } from "./useWordList";

const row = (
  n: number,
  over: Partial<GlossaryListEntryResponse> = {},
): GlossaryListEntryResponse => ({
  id: `id-${n}`,
  match: `heard ${n}`,
  replace: `Fixed ${n}`,
  match_type: "word",
  scope: "episode",
  added_at: `2026-01-${String(30 - n).padStart(2, "0")}T00:00:00Z`,
  active: true,
  ...over,
});

const rowsOf = (count: number) =>
  Array.from({ length: count }, (_, at) => row(at + 1));

const ready = (rows: readonly GlossaryListEntryResponse[], limit = 200) =>
  ({ status: "ready", rows, limit }) satisfies WordListState;

function setup(
  state: WordListState,
  extra: { applying?: boolean; pipelineBusy?: boolean } = {},
) {
  const onRemove = vi.fn();
  const onRetry = vi.fn();
  const onApply = vi.fn();
  const view = render(
    <LearnedWords
      state={state}
      onRemove={onRemove}
      onRetry={onRetry}
      onApply={onApply}
      applying={extra.applying ?? false}
      pipelineBusy={extra.pipelineBusy ?? false}
    />,
  );
  return { onRemove, onRetry, onApply, view };
}

const items = () => screen.queryAllByRole("listitem");

describe("LearnedWords copy and states", () => {
  it("shows the title and the line while loading, with no list", () => {
    setup({ status: "loading", rows: [], limit: 200 });
    expect(
      screen.getByRole("heading", { level: 3, name: "Word list" }),
    ).toBeTruthy();
    expect(
      screen.getByText(
        "Applied the next time the transcript is cleaned up, or now with Apply to transcript. Removing a word does not change the transcript.",
      ),
    ).toBeTruthy();
    expect(screen.queryByRole("list")).toBeNull();
    expect(screen.queryByRole("button")).toBeNull();
  });

  it("names the group by its title and describes it by the line", () => {
    setup(ready([row(1)]));
    const group = screen.getByRole("group", { name: "Word list" });
    expect(group.getAttribute("aria-describedby")).not.toBeNull();
    expect(group.hasAttribute("data-word-list")).toBe(true);
    expect(screen.getByRole("heading", { name: "Word list" }).tabIndex).toBe(
      -1,
    );
  });

  it("says where words come from when there are none", () => {
    setup(ready([]));
    expect(
      screen.getByText(
        "No words yet. When you fix a misheard word in Edit or Review, choose Add to word list to keep its spelling for this episode.",
      ),
    ).toBeTruthy();
    expect(screen.queryByRole("list")).toBeNull();
  });

  it("says the list is full at the limit the server gave", () => {
    setup(ready(rowsOf(3), 3));
    expect(
      screen.getByText(
        "The word list is full (3 words). Remove one to add another.",
      ),
    ).toBeTruthy();
  });

  it("says the load failed and calls retry from a uniquely named button", async () => {
    const { onRetry } = setup({ status: "failed", rows: [], limit: 200 });
    expect(screen.getByText("Couldn't load the word list.")).toBeTruthy();
    const button = screen.getByRole("button", {
      name: "Try again to load the word list",
    });
    expect(button.textContent).toBe("Try again");
    await userEvent.click(button);
    expect(onRetry).toHaveBeenCalledTimes(1);
  });

  it("reads a row as heard, becomes, corrected", () => {
    setup(ready([row(1, { match: "wazoo", replace: "Wazzu" })]));
    const item = items()[0] as HTMLElement;
    expect(item.textContent).toContain("wazoo");
    expect(item.textContent).toContain("becomes");
    expect(item.textContent).toContain("Wazzu");
    expect(item.getAttribute("data-active")).toBe("true");
    expect(within(item).queryByText(/Not used/)).toBeNull();
  });

  it("marks a row the cleanup cannot use in words and keeps it removable", async () => {
    const { onRemove } = setup(ready([row(1, { active: false })]));
    const item = items()[0] as HTMLElement;
    expect(item.getAttribute("data-active")).toBe("false");
    expect(
      within(item).getByText(
        "Not used. Another spelling for these words takes priority.",
      ),
    ).toBeTruthy();
    await userEvent.click(within(item).getByRole("button"));
    expect(onRemove).toHaveBeenCalledTimes(1);
  });

  it("uses only plain words for the person", () => {
    const { view } = setup(ready([row(1, { active: false })]));
    const names = [
      ...view.container.querySelectorAll("[aria-label],[data-tip]"),
    ]
      .map(
        (one) =>
          `${one.getAttribute("aria-label")} ${one.getAttribute("data-tip")}`,
      )
      .join(" ");
    expect(names).toContain("Remove from word list");
    expect(`${view.container.textContent} ${names}`).not.toMatch(
      /learned|glossary|rule|toast|custom dictionary/i,
    );
  });
});

describe("LearnedWords rows and the Show all toggle", () => {
  it("names each Remove with both sides and gives every name once", () => {
    setup(ready(rowsOf(3)));
    const buttons = screen.getAllByRole("button", { name: /^Remove / });
    const names = buttons.map((one) => one.getAttribute("aria-label"));
    expect(names[0]).toBe("Remove “heard 1 → Fixed 1” from the word list");
    expect(new Set(names).size).toBe(names.length);
    expect(buttons[0]?.getAttribute("data-tip")).toBe("Remove from word list");
  });

  it("is a list for assistive technology", () => {
    setup(ready(rowsOf(2)));
    expect(screen.getByRole("list").getAttribute("role")).toBe("list");
  });

  it.each([1, 5, 6])("shows all %i rows and no toggle", (count) => {
    setup(ready(rowsOf(count)));
    expect(items()).toHaveLength(count);
    expect(screen.queryByRole("button", { name: /Show/ })).toBeNull();
  });

  it.each([7, 12])("shows the 5 newest of %i with a toggle", (count) => {
    setup(ready(rowsOf(count)));
    expect(items()).toHaveLength(5);
    expect(items()[4]?.getAttribute("data-word-id")).toBe("id-5");
    expect(
      screen.getByRole("button", { name: `Show all ${count} words` }),
    ).toBeTruthy();
  });

  it("expands in place and collapses again, keeping focus on the toggle", async () => {
    setup(ready(rowsOf(7)));
    const toggle = screen.getByRole("button", { name: "Show all 7 words" });
    expect(toggle.getAttribute("aria-expanded")).toBe("false");
    expect(toggle.getAttribute("aria-controls")).toBe(
      screen.getByRole("list").id,
    );
    await userEvent.click(toggle);
    expect(items()).toHaveLength(7);
    const fewer = screen.getByRole("button", { name: "Show fewer words" });
    expect(fewer.getAttribute("aria-expanded")).toBe("true");
    expect(document.activeElement).toBe(fewer);
    await userEvent.click(fewer);
    expect(items()).toHaveLength(5);
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: "Show all 7 words" }),
    );
  });
});

describe("LearnedWords focus after Remove", () => {
  const removeAt = async (view: ReturnType<typeof setup>, id: string) => {
    const item = view.view.container.querySelector(`[data-word-id="${id}"]`);
    await userEvent.click(within(item as HTMLElement).getByRole("button"));
  };
  const without = (rows: GlossaryListEntryResponse[], id: string) =>
    rows.filter((one) => one.id !== id);
  const rerender = (view: ReturnType<typeof setup>, state: WordListState) =>
    view.view.rerender(
      <LearnedWords
        state={state}
        onRemove={view.onRemove}
        onRetry={view.onRetry}
        onApply={vi.fn()}
        applying={false}
        pipelineBusy={false}
      />,
    );

  it("moves to the next row's Remove", async () => {
    const rows = rowsOf(3);
    const view = setup(ready(rows));
    await removeAt(view, "id-2");
    rerender(view, ready(without(rows, "id-2")));
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: /Remove “heard 3/ }),
    );
  });

  it("moves to the previous row's Remove when the last row goes", async () => {
    const rows = rowsOf(3);
    const view = setup(ready(rows));
    await removeAt(view, "id-3");
    rerender(view, ready(without(rows, "id-3")));
    expect(document.activeElement).toBe(
      screen.getByRole("button", { name: /Remove “heard 2/ }),
    );
  });

  it("moves to the title when the only row goes", async () => {
    const rows = rowsOf(1);
    const view = setup(ready(rows));
    await removeAt(view, "id-1");
    rerender(view, ready([]));
    expect(document.activeElement).toBe(
      screen.getByRole("heading", { name: "Word list" }),
    );
  });

  it("does not move focus when the row comes back", async () => {
    const rows = rowsOf(3);
    const view = setup(ready(rows));
    await removeAt(view, "id-2");
    rerender(view, ready(without(rows, "id-2")));
    const elsewhere = screen.getByRole("button", { name: /Remove “heard 1/ });
    elsewhere.focus();
    rerender(view, ready(rows));
    expect(document.activeElement).toBe(elsewhere);
  });

  it("does not take focus when a refetch drops a row nobody removed here", () => {
    const rows = rowsOf(3);
    const view = setup(ready(rows));
    const button = screen.getByRole("button", { name: /Remove “heard 3/ });
    button.focus();
    rerender(view, ready(without(rows, "id-2")));
    expect(document.activeElement).toBe(button);
  });
});

describe("LearnedWords double press on Remove", () => {
  afterEach(() => vi.useRealTimers());

  const first = () => screen.getAllByRole("button", { name: /^Remove / })[0]!;

  it("removes one word when a double-click lands on the row that slid up", () => {
    vi.useFakeTimers();
    const rows = rowsOf(3);
    const view = setup(ready(rows));
    fireEvent.click(first());
    view.view.rerender(
      <LearnedWords
        state={ready(rows.slice(1))}
        onRemove={view.onRemove}
        onRetry={view.onRetry}
        onApply={vi.fn()}
        applying={false}
        pipelineBusy={false}
      />,
    );
    vi.advanceTimersByTime(100);
    fireEvent.click(first());
    expect(view.onRemove).toHaveBeenCalledTimes(1);
    expect(view.onRemove).toHaveBeenCalledWith(
      expect.objectContaining({ id: "id-1" }),
    );
  });

  it("removes again once the window has passed, for a click or the keyboard", async () => {
    vi.useFakeTimers();
    const view = setup(ready(rowsOf(3)));
    fireEvent.click(first());
    vi.advanceTimersByTime(600);
    fireEvent.click(first());
    expect(view.onRemove).toHaveBeenCalledTimes(2);
    vi.advanceTimersByTime(600);
    first().focus();
    fireEvent.keyDown(first(), { key: "Enter" });
    fireEvent.click(first());
    expect(view.onRemove).toHaveBeenCalledTimes(3);
  });
});

describe("LearnedWords Apply to transcript", () => {
  const apply = () => screen.queryByRole("button", { name: /^Appl/ });

  it("shows the button with an active word and presses it once", async () => {
    const view = setup(ready([row(1)]));
    const button = screen.getByRole("button", { name: "Apply to transcript" });
    expect(button.hasAttribute("disabled")).toBe(false);
    expect(button.getAttribute("aria-disabled")).toBeNull();
    await userEvent.click(button);
    expect(view.onApply).toHaveBeenCalledTimes(1);
  });

  it.each([
    ["loading", { status: "loading", rows: [], limit: 200 }],
    ["failed", { status: "failed", rows: [], limit: 200 }],
    ["empty", ready([])],
    ["all Not used", ready([row(1, { active: false })])],
  ] as const)("hides the button when the list is %s", (_name, state) => {
    setup(state);
    expect(apply()).toBeNull();
  });

  it("keeps the button once one word of several is in use", () => {
    setup(ready([row(1, { active: false }), row(2)]));
    expect(apply()).not.toBeNull();
  });

  it("explains why it waits during a run, without the disabled attribute", async () => {
    const view = setup(ready([row(1)]), { pipelineBusy: true });
    const button = screen.getByRole("button", { name: "Apply to transcript" });
    expect(button.hasAttribute("disabled")).toBe(false);
    expect(button.getAttribute("aria-disabled")).toBe("true");
    const reason = screen.getByText(
      "You can apply the word list when the run finishes.",
    );
    expect(button.getAttribute("aria-describedby")).toBe(reason.id);
    await userEvent.click(button);
    expect(view.onApply).not.toHaveBeenCalled();
  });

  it("says Applying while in flight and ignores repeat presses", async () => {
    const view = setup(ready([row(1)]), { applying: true });
    const button = screen.getByRole("button", { name: "Applying…" });
    expect(button.getAttribute("aria-busy")).toBe("true");
    expect(button.hasAttribute("disabled")).toBe(false);
    await userEvent.click(button);
    expect(view.onApply).not.toHaveBeenCalled();
  });

  it("keeps focus on the button after a press", async () => {
    setup(ready([row(1)]));
    const button = screen.getByRole("button", { name: "Apply to transcript" });
    await userEvent.click(button);
    expect(document.activeElement).toBe(button);
  });
});

describe("LearnedWords search and sort", () => {
  afterEach(() => vi.useRealTimers());

  const named = (count: number) =>
    Array.from({ length: count }, (_, at) =>
      row(at + 1, {
        match: at < 3 ? `zor ${at + 1}` : `heard ${at + 1}`,
        replace: at < 3 ? `Zorro ${at + 1}` : `Fixed ${at + 1}`,
      }),
    );
  const search = () =>
    screen.getByRole("searchbox", { name: "Search the word list" });
  const status = () => screen.getByRole("status");
  const typeQuery = (text: string) =>
    fireEvent.change(search(), { target: { value: text } });
  const stateWith = (rows: GlossaryListEntryResponse[]) => ready(rows);
  const rerenderRows = (
    view: ReturnType<typeof setup>,
    rows: GlossaryListEntryResponse[],
  ) =>
    view.view.rerender(
      <LearnedWords
        state={stateWith(rows)}
        onRemove={view.onRemove}
        onRetry={view.onRetry}
        onApply={view.onApply}
        applying={false}
        pipelineBusy={false}
      />,
    );

  it("shows no controls and no status at six words", () => {
    setup(ready(rowsOf(6)));
    expect(screen.queryByRole("searchbox")).toBeNull();
    expect(screen.queryByRole("combobox")).toBeNull();
    expect(screen.queryByRole("status")).toBeNull();
  });

  it("shows both labelled controls and an empty status at seven words", () => {
    setup(ready(rowsOf(7)));
    expect(search().getAttribute("type")).toBe("search");
    expect(screen.getByRole("combobox", { name: "Sort" })).toBeTruthy();
    expect(
      screen.getAllByRole("option").map((option) => option.textContent),
    ).toEqual(["Newest first", "A to Z"]);
    expect(status().textContent).toBe("");
  });

  it.each(["loading", "failed"] as const)(
    "hides the controls while %s",
    (s) => {
      setup({ status: s, rows: [], limit: 200 });
      expect(screen.queryByRole("searchbox")).toBeNull();
    },
  );

  it("shows every match with no Show all while a query is set, then restores expanded", () => {
    vi.useFakeTimers();
    setup(ready(named(8)));
    fireEvent.click(screen.getByRole("button", { name: "Show all 8 words" }));
    expect(items()).toHaveLength(8);
    typeQuery("zor");
    expect(items()).toHaveLength(3);
    expect(screen.queryByRole("button", { name: /Show/ })).toBeNull();
    typeQuery("");
    expect(items()).toHaveLength(8);
    expect(
      screen.getByRole("button", { name: "Show fewer words" }),
    ).toBeTruthy();
  });

  it("shows every match while searching, even when the list was collapsed", () => {
    setup(ready(Array.from({ length: 9 }, (_, at) => row(at + 1))));
    expect(items()).toHaveLength(5);
    typeQuery("heard");
    expect(items()).toHaveLength(9);
  });

  it("settles the status at 500 ms with one update after a burst", () => {
    vi.useFakeTimers();
    setup(ready(named(8)));
    typeQuery("z");
    vi.advanceTimersByTime(300);
    typeQuery("zo");
    vi.advanceTimersByTime(300);
    typeQuery("zor");
    vi.advanceTimersByTime(499);
    expect(status().textContent).toBe("");
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(status().textContent).toBe("3 of 8 words");
  });

  it("drops the first query's pending status when typing again within 500 ms", () => {
    vi.useFakeTimers();
    setup(ready(named(8)));
    typeQuery("zor");
    vi.advanceTimersByTime(300);
    typeQuery("nine");
    act(() => {
      vi.advanceTimersByTime(200);
    });
    expect(status().textContent).toBe("");
    act(() => {
      vi.advanceTimersByTime(300);
    });
    expect(status().textContent).toBe("No words match “nine”.");
  });

  it("says no word matches, and Clear search empties and focuses the input", () => {
    vi.useFakeTimers();
    setup(ready(named(8)));
    typeQuery("  nothing ");
    act(() => {
      vi.advanceTimersByTime(500);
    });
    expect(status().textContent).toBe("No words match “nothing”.");
    expect(items()).toHaveLength(0);
    fireEvent.click(screen.getByRole("button", { name: "Clear search" }));
    expect((search() as HTMLInputElement).value).toBe("");
    expect(document.activeElement).toBe(search());
    expect(status().textContent).toBe("");
    expect(screen.queryByRole("button", { name: "Clear search" })).toBeNull();
  });

  it("orders A to Z by the corrected spelling without moving focus", async () => {
    const user = userEvent.setup();
    setup(ready(named(8)));
    const select = screen.getByRole("combobox", { name: "Sort" });
    await user.selectOptions(select, "az");
    expect(document.activeElement).toBe(select);
    const first = items()[0] as HTMLElement;
    expect(first.textContent).toContain("Fixed 4");
    await user.selectOptions(select, "newest");
    expect((items()[0] as HTMLElement).textContent).toContain("Zorro 1");
  });

  it("moves to the next Remove on screen after removing with a filter", async () => {
    const rows = named(8);
    const view = setup(ready(rows));
    typeQuery("zor");
    const first = screen.getAllByRole("button", { name: /^Remove / })[0]!;
    await userEvent.click(first);
    rerenderRows(
      view,
      rows.filter((one) => one.id !== "id-1"),
    );
    expect(document.activeElement).toBe(
      screen.getAllByRole("button", { name: /^Remove / })[0],
    );
    expect(items()).toHaveLength(2);
  });

  it("lands in the search input when the last match is removed", async () => {
    const rows = named(8);
    const view = setup(ready(rows));
    typeQuery("Zorro 1");
    await userEvent.click(screen.getByRole("button", { name: /^Remove / }));
    rerenderRows(
      view,
      rows.filter((one) => one.id !== "id-1"),
    );
    expect(document.activeElement).toBe(search());
  });

  it("keeps the controls once shown while words remain", async () => {
    const user = userEvent.setup();
    const rows = named(8);
    const view = setup(ready(rows));
    rerenderRows(view, rows.slice(0, 6));
    await user.type(search(), "heard");
    await user.click(screen.getByRole("button", { name: "Clear search" }));
    expect(search()).toBe(document.activeElement);
    expect((search() as HTMLInputElement).value).toBe("");
    await user.type(search(), "z");
    await user.keyboard("{Backspace}");
    expect(search()).toBe(document.activeElement);
    const select = screen.getByRole("combobox", { name: "Sort" });
    await user.selectOptions(select, "az");
    await user.selectOptions(select, "newest");
    expect(screen.getByRole("combobox", { name: "Sort" })).toBe(
      document.activeElement,
    );
    rerenderRows(view, rows.slice(0, 3));
    expect(search()).toBeTruthy();
  });

  it("keeps A to Z below 7 words", async () => {
    const rows = named(8);
    const view = setup(ready(rows));
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: "Sort" }),
      "az",
    );
    rerenderRows(view, rows.slice(0, 6));
    expect(
      (screen.getByRole("combobox", { name: "Sort" }) as HTMLSelectElement)
        .value,
    ).toBe("az");
    expect(items().map((item) => item.textContent)).toEqual(
      [4, 5, 6, 1, 2, 3].map((n) =>
        expect.stringContaining(n > 3 ? `Fixed ${n}` : `Zorro ${n}`),
      ),
    );
  });

  it("resets search and sort when the list empties", async () => {
    const rows = named(8);
    const view = setup(ready(rows));
    typeQuery("zor");
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: "Sort" }),
      "az",
    );
    rerenderRows(view, []);
    expect(screen.queryByRole("searchbox")).toBeNull();
    rerenderRows(view, rows);
    expect((search() as HTMLInputElement).value).toBe("");
    expect(
      (screen.getByRole("combobox", { name: "Sort" }) as HTMLSelectElement)
        .value,
    ).toBe("newest");
    expect((items()[0] as HTMLElement).textContent).toContain("Zorro 1");
    expect(items()).toHaveLength(5);
  });

  it("blanks the status at once when the query changes", () => {
    vi.useFakeTimers();
    setup(ready(named(8)));
    typeQuery("zor");
    act(() => {
      vi.advanceTimersByTime(500);
    });
    expect(status().textContent).toBe("3 of 8 words");
    typeQuery("nine");
    expect(status().textContent).toBe("");
    act(() => {
      vi.advanceTimersByTime(500);
    });
    expect(status().textContent).toBe("No words match “nine”.");
    typeQuery("heard");
    expect(status().textContent).toBe("");
    act(() => {
      vi.advanceTimersByTime(500);
    });
    expect(status().textContent).toBe("5 of 8 words");
    typeQuery("");
    expect(status().textContent).toBe("");
  });

  it("shows Clear search while a query is set, with or without matches", () => {
    setup(ready(named(8)));
    expect(screen.queryByRole("button", { name: "Clear search" })).toBeNull();
    typeQuery("zor");
    expect(screen.getByRole("button", { name: "Clear search" })).toBeTruthy();
    typeQuery("");
    expect(screen.queryByRole("button", { name: "Clear search" })).toBeNull();
  });

  it("keeps the query and the sort across new rows from a refetch", async () => {
    const rows = named(8);
    const view = setup(ready(rows));
    typeQuery("zor");
    await userEvent.selectOptions(
      screen.getByRole("combobox", { name: "Sort" }),
      "az",
    );
    rerenderRows(view, [
      row(20, { match: "zor 9", replace: "Zorro 9" }),
      ...rows,
    ]);
    expect((search() as HTMLInputElement).value).toBe("zor");
    expect(
      (screen.getByRole("combobox", { name: "Sort" }) as HTMLSelectElement)
        .value,
    ).toBe("az");
    expect(items()).toHaveLength(4);
  });

  it("leaves Apply and the full notice on the whole list while nothing matches", () => {
    setup(ready(named(8), 8));
    typeQuery("nothing");
    expect(items()).toHaveLength(0);
    expect(
      screen.getByRole("button", { name: "Apply to transcript" }),
    ).toBeTruthy();
    expect(
      screen.getByText(
        "The word list is full (8 words). Remove one to add another.",
      ),
    ).toBeTruthy();
  });
});
