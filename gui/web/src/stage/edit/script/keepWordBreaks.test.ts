import { describe, expect, it } from "vitest";
import { keepWordBreaks } from "./keepWordBreaks";

const WORDS = ["我们", "今天", "聊", "播客"];

describe("keepWordBreaks", () => {
  it.each([
    ["one changed word", "我们明天聊播客", "我们 明天 聊 播客"],
    ["the first word", "你们今天聊播客", "你们 今天 聊 播客"],
    ["the last word", "我们今天聊电影", "我们 今天 聊 电影"],
    ["a removed word", "我们聊播客", "我们 聊 播客"],
    ["letters added to a word", "我们今天早聊播客", "我们 今天早 聊 播客"],
    ["letters added in front", "啊我们今天聊播客", "啊我们 今天 聊 播客"],
    ["a typed space", "我们 早 今天聊播客", "我们 早 今天 聊 播客"],
    ["a new text", "你好", "你好"],
  ])("keeps the other words apart after %s", (_, typed, sent) =>
    expect(keepWordBreaks(WORDS, typed)).toBe(sent),
  );

  it("leaves one word one word", () => {
    expect(keepWordBreaks(["播客"], "博客")).toBe("博客");
    expect(keepWordBreaks(["我"], "我们")).toBe("我们");
    expect(keepWordBreaks(["们"], "我们")).toBe("我们");
  });

  it("keeps the breaks beside words of another language", () => {
    expect(
      keepWordBreaks(["我", "用", "iPhone", "拍", "照"], "我用 iPad 拍照"),
    ).toBe("我 用 iPad 拍 照");
  });

  it.each([
    "hello there friend",
    "hello friend",
    "helloa friend",
    "hellofriend",
    "hello big-friend",
    "say hello big friend",
    "hello big friendly",
    "hello, big friend",
    "big",
    "hello big bad friend",
  ])("sends a text with spaces as typed: %s", (typed) =>
    expect(keepWordBreaks(["hello", "big", "friend"], typed)).toBe(typed),
  );
});
