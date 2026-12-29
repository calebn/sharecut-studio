import { describe, expect, it } from "vitest";
import {
  closeSpaces,
  isUnspaced,
  joinWords,
  SENTENCE_END,
  spaceBetween,
} from "./wordSpacing";

describe("isUnspaced", () => {
  it.each([
    ["Chinese", "播客"],
    ["a rare Chinese letter", "\u{20000}"],
    ["Japanese", "カタ"],
    ["Thai", "ไทย"],
    ["Lao", "ລາວ"],
    ["Khmer", "ខ្មែរ"],
    ["Burmese", "မြန်မာ"],
    ["a mix", "iPhone很"],
  ])("knows %s", (_, text) => expect(isUnspaced(text)).toBe(true));

  it.each([
    ["English", "podcast"],
    ["Korean", "안녕"],
    ["Russian", "привет"],
    ["Arabic", "مرحبا"],
    ["Hindi", "नमस्ते"],
    ["nothing", ""],
  ])("leaves %s its spaces", (_, text) => expect(isUnspaced(text)).toBe(false));
});

describe("spaceBetween", () => {
  it("is nothing only where both sides are unspaced", () => {
    expect(spaceBetween("我", "们")).toBe("");
    expect(spaceBetween("今天，", "我")).toBe("");
    expect(spaceBetween("สวัสดี", "ครับ")).toBe("");
    expect(spaceBetween("\u{20000}", "\u{20001}")).toBe("");
    expect(spaceBetween("用", "iPhone")).toBe(" ");
    expect(spaceBetween("iPhone", "拍")).toBe(" ");
    expect(spaceBetween("안녕", "하세요")).toBe(" ");
    expect(spaceBetween("hello", "there")).toBe(" ");
    expect(spaceBetween("", "我")).toBe(" ");
  });

  it("keeps the space of two titles unless the language has none", () => {
    expect(spaceBetween("《기생충》", "《올드보이》")).toBe(" ");
    expect(spaceBetween("《活着》", "《霸王别姬》")).toBe("");
  });
});

describe("joinWords", () => {
  it("reads as each language is written", () => {
    expect(joinWords(["我", "们", "用", "iPhone", "拍", "照。"])).toBe(
      "我们用 iPhone 拍照。",
    );
    expect(joinWords(["안녕", "하세요"])).toBe("안녕 하세요");
    expect(joinWords(["one"])).toBe("one");
    expect(joinWords([])).toBe("");
  });

  it("joins spaced words as a plain join does, empty ones too", () => {
    const texts = ["", "Hello,", "", "“you”", "there", ""];
    expect(joinWords(texts)).toBe(texts.join(" "));
  });
});

describe("closeSpaces", () => {
  it("takes out only the spaces that are not written", () => {
    expect(closeSpaces("我 们 用 iPhone 拍")).toBe("我们用 iPhone 拍");
    expect(closeSpaces("so  you know")).toBe("so  you know");
  });
});

describe("SENTENCE_END", () => {
  it.each([
    "stop.",
    "“stop.”",
    "went!)",
    "so…",
    "好。",
    "「好。」",
    "吗？",
    "好！）",
    "کیا؟",
    "ہے۔",
    "है।",
    "សួស្តី។",
    "ကောင်း။",
  ])("takes %s as an end", (text) => expect(text).toMatch(SENTENCE_END));

  it.each(["so,", "3.5", "好，", "word", ")"])("goes on after %s", (text) =>
    expect(text).not.toMatch(SENTENCE_END),
  );
});
