import { describe, expect, it } from "vitest";
import { looksLikeCron } from "./SettingsPage";

describe("looksLikeCron", () => {
  it("accepts well-formed 5-field cron expressions", () => {
    expect(looksLikeCron("*/30 * * * *")).toBe(true);
    expect(looksLikeCron("0 2 * * 0")).toBe(true);
  });

  it("rejects the wrong number of fields or stray characters", () => {
    expect(looksLikeCron("")).toBe(false);
    expect(looksLikeCron("* * * *")).toBe(false);
    expect(looksLikeCron("not a cron")).toBe(false);
    expect(looksLikeCron("* * * * MON")).toBe(false);
  });
});
