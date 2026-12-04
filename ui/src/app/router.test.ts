import { describe, expect, it } from "vitest";
import { parseRoute, paths } from "./router";

describe("parseRoute", () => {
  it("lands on the knowledge graph, and has the configuration list", () => {
    expect(parseRoute("")).toEqual({ name: "knowledge" });
    expect(parseRoute("#/graph")).toEqual({ name: "knowledge" });
    expect(parseRoute("#/configurations")).toEqual({ name: "configurations" });
  });
  it("parses the processing and profile routes", () => {
    expect(parseRoute("#/configurations/abc/processing")).toEqual({ name: "processing", id: "abc" });
    expect(parseRoute("#/configurations/abc/add")).toEqual({ name: "add", id: "abc" });
    expect(parseRoute("#/profile")).toEqual({ name: "profile" });
    expect(parseRoute("#/settings")).toEqual({ name: "settings" });
    expect(parseRoute("#/agent/a/b")).toEqual({ name: "notfound" });
  });
  it("parses the configuration detail route", () => {
    expect(parseRoute("#/configurations/abc")).toEqual({ name: "configuration", id: "abc" });
  });
  it("parses the new-configuration route with an optional template", () => {
    expect(parseRoute("#/configurations/new")).toEqual({ name: "new" });
    expect(parseRoute("#/configurations/new?from=abc")).toEqual({ name: "new", from: "abc" });
  });
  it("keeps the connector tab when editing a connection from its row", () => {
    expect(parseRoute("#/configurations/new?from=abc&tab=jira")).toEqual({ name: "new", from: "abc", tab: "jira" });
    expect(paths.newConfiguration("abc", "jira")).toBe("#/configurations/new?from=abc&tab=jira");
    expect(paths.newConfiguration()).toBe("#/configurations/new");
  });
  it("flags unknown routes", () => {
    expect(parseRoute("#/nope/1/2/3")).toEqual({ name: "notfound" });
  });
});
