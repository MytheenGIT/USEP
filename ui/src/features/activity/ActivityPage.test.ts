import { describe, expect, it } from "vitest";
import { formatBytes, statusLabel, summarizeDetails } from "./ActivityPage";

describe("formatBytes", () => {
  it("picks a readable unit, and a dash when the size is not recorded", () => {
    expect(formatBytes(null)).toBe("—");
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(5 * 1024 * 1024)).toBe("5.0 MB");
  });
});

describe("statusLabel", () => {
  const names = { SUCCESS: "Success", IN_PROGRESS: "In progress" };
  it("uses the status table's name, compared without case, and a dash when there is none", () => {
    expect(statusLabel(null, names)).toBe("—");
    expect(statusLabel("success", names)).toBe("Success");
    expect(statusLabel("in_progress", names)).toBe("In progress");
  });
  it("shows a code the table does not hold with its words capitalised", () => {
    expect(statusLabel("partial_failure", names)).toBe("Partial failure");
  });
});

describe("summarizeDetails", () => {
  it("shows the fields as name and value, and cuts a long summary short", () => {
    expect(summarizeDetails(null)).toBe("—");
    expect(summarizeDetails({ actor: "admin", connectors: ["jira"] })).toBe('actor: admin · connectors: ["jira"]');
    expect(summarizeDetails({ message: "x".repeat(300) }).endsWith("…")).toBe(true);
  });
});
