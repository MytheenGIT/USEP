import { describe, expect, it } from "vitest";
import { ConnectorSummary } from "../api/types";
import { oldestLastRead, plural, sourceLabel, timeAgo } from "./format";

const summary = (over: Partial<ConnectorSummary> = {}): ConnectorSummary => ({
  enabled: true, targets: [], jql_queries: [], all_member_projects: false, auth_method: "token", encoded_query: "", credentials: "none", ...over,
});

describe("format", () => {
  it("describes elapsed time", () => {
    const now = Date.parse("2026-11-25T10:00:00Z");
    expect(timeAgo("2026-11-25T09:59:40Z", now)).toBe("just now");
    expect(timeAgo("2026-11-25T09:30:00Z", now)).toBe("30 min ago");
    expect(timeAgo("2026-11-25T07:00:00Z", now)).toBe("3 h ago");
    expect(timeAgo("2026-11-22T10:00:00Z", now)).toBe("3 d ago");
  });
  it("names sources", () => {
    expect(sourceLabel("jira")).toBe("Jira");
    expect(sourceLabel("other")).toBe("other");
    expect(sourceLabel("gitlab")).toBe("GitLab");
  });
  it("finds the most overdue enabled connector's last read", () => {
    expect(oldestLastRead({
      jira: summary({ last_read_at: "2026-11-20T00:00:00Z" }),
      github: summary({ last_read_at: "2026-11-25T00:00:00Z" }),
      figma: summary({ enabled: false, last_read_at: "2026-01-01T00:00:00Z" }), // not enabled: ignored
    })).toBe("2026-11-20T00:00:00Z");
  });
  it("is unknown when nothing is enabled, or an enabled connector has never been read", () => {
    expect(oldestLastRead({ jira: summary({ enabled: false }) })).toBeNull();
    expect(oldestLastRead({ jira: summary({ last_read_at: "2026-11-20T00:00:00Z" }), github: summary({ last_read_at: null }) })).toBeNull();
  });
});

describe("plural", () => {
  it("uses the singular for one and the plural otherwise", () => {
    expect(plural(1, "relationship")).toBe("1 relationship");
    expect(plural(0, "relationship")).toBe("0 relationships");
    expect(plural(3, "policy", "policies")).toBe("3 policies");
  });
});
