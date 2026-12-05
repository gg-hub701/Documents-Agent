import { describe, expect, it } from "vitest";
import { formatRelative, guessFormat } from "../lib/format";
import { renderMarkdown } from "../lib/markdown";

describe("format helpers", () => {
  it("guesses formats from file names", () => {
    expect(guessFormat("季度经营数据.md")).toBe("md");
    expect(guessFormat("report.PDF")).toBe("pdf");
  });

  it("renders relative timestamps", () => {
    expect(formatRelative(new Date().toISOString())).toContain("刚刚");
  });
});

describe("markdown renderer", () => {
  it("keeps headings and tables", () => {
    const html = renderMarkdown("## 标题\n\n| a | b |\n| - | - |\n| 1 | 2 |");
    expect(html).toContain("<h2>标题</h2>");
    expect(html).toContain("<table>");
  });
});
