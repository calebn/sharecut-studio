import { render, screen, waitFor } from "@testing-library/react";
import { beforeEach, describe, expect, it, vi } from "vitest";
import { listGlossaryEntries } from "../../api";
import { useDawStore } from "../../state/dawStore";
import { LearnedWordsHost } from "./LearnedWordsHost";

vi.mock("../../api", async (original) => ({
  ...(await original<typeof import("../../api")>()),
  listGlossaryEntries: vi.fn(),
}));

const list = vi.mocked(listGlossaryEntries);

beforeEach(() => {
  vi.clearAllMocks();
  list.mockResolvedValue({
    scope: "episode",
    limit: 200,
    entries: [
      {
        id: "w1",
        match: "wazoo",
        replace: "Wazzu",
        match_type: "word",
        scope: "episode",
        added_at: "2026-01-01T00:00:00Z",
        active: true,
      },
    ],
  });
});

describe("LearnedWordsHost", () => {
  it("loads and shows the words of the open episode for the host", async () => {
    useDawStore.setState({ projectPath: "/tmp/ep", projectEpoch: 1 });
    render(<LearnedWordsHost />);
    expect(screen.getByRole("heading", { name: "Word list" })).toBeTruthy();
    await waitFor(() =>
      expect(
        screen.getByRole("button", { name: /Remove “wazoo → Wazzu”/ }),
      ).toBeTruthy(),
    );
    expect(list).toHaveBeenCalledTimes(1);
  });

  it.each(["share:abc", "record:abc"])(
    "renders nothing and sends no request for the key %s",
    (key) => {
      useDawStore.setState({ projectPath: key, projectEpoch: 1 });
      const { container } = render(<LearnedWordsHost />);
      expect(container.firstChild).toBeNull();
      expect(list).not.toHaveBeenCalled();
    },
  );
});
