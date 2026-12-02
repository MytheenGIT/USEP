import { describe, expect, it } from "vitest";
import { formatBytes } from "./ActivityPage";

describe("formatBytes", () => {
  it("picks a readable unit, and a dash when the size is not recorded", () => {
    expect(formatBytes(null)).toBe("—");
    expect(formatBytes(0)).toBe("0 B");
    expect(formatBytes(1536)).toBe("1.5 KB");
    expect(formatBytes(5 * 1024 * 1024)).toBe("5.0 MB");
  });
});
