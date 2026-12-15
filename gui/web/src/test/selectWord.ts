import type userEvent from "@testing-library/user-event";

type Pointer = Pick<typeof userEvent, "dblClick">;

export async function selectWord(user: Pointer, word: Element): Promise<void> {
  await user.dblClick(word);
}
