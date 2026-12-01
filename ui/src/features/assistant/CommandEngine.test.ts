import { describe, expect, it, vi } from "vitest";
import { AssistantActionError, AssistantCancelledError, AvatarController } from "./AvatarController";
import { CommandEngine, extractName, tokenize } from "./CommandEngine";
import { extractConnectorKey } from "./connectorAliases";

// A controller only needs a usable `win`/`doc` for the paths these tests touch; there is no real
// `window`/`document` in the Node test environment.
const fakeController = () =>
  new AvatarController({
    doc: { querySelector: () => null } as unknown as Document,
    win: { setTimeout, location: { hash: "" }, addEventListener: () => undefined, removeEventListener: () => undefined } as unknown as Window & typeof globalThis,
    navigate: () => undefined,
  });

const stub = (run = vi.fn().mockResolvedValue(undefined), tokenSets = [["ping"]]) =>
  new CommandEngine([{ id: "ping", description: "ping", tokenSets, run }]);

describe("tokenize", () => {
  it("lowercases and drops punctuation", () => {
    expect(tokenize("Create a Connector, please!")).toEqual(new Set(["create", "a", "connector", "please"]));
  });
});

describe("CommandEngine matching", () => {
  const engine = new CommandEngine();

  it("matches a phrase tolerant of extra words, case-insensitively", () => {
    expect(engine.match("create a connector")?.id).toBe("create-connector");
    expect(engine.match("please make new connector for me")?.id).toBe("create-connector");
    expect(engine.match("CREATE CONNECTOR")?.id).toBe("create-connector");
  });

  it("matches the other workflows", () => {
    expect(engine.match("show settings")?.id).toBe("show-settings");
    expect(engine.match("can you refetch jira for me")?.id).toBe("refetch-jira");
    expect(engine.match("view analytics")?.id).toBe("view-analytics");
    expect(engine.match("open the knowledge graph")?.id).toBe("view-analytics");
    expect(engine.match("open jira")?.id).toBe("open-connector");
    expect(engine.match("switch to service now")?.id).toBe("open-connector");
  });

  it("treats choosing a connector as opening its tab, not as creating one", () => {
    expect(engine.match("choose github")?.id).toBe("open-connector");
    expect(engine.match("pick jira")?.id).toBe("open-connector");
    expect(engine.match("create it")?.id).toBe("submit-connector");
    expect(engine.match("create connector payments")?.id).toBe("create-connector");
  });

  it("returns null for input sharing no words with any command", () => {
    expect(engine.match("what is the weather today")).toBeNull();
    expect(engine.closestMatch("what is the weather today")).toBeNull();
  });

  it("extracts which connector the admin named, from several ways of saying it", () => {
    expect(extractConnectorKey("open jira")).toBe("jira");
    expect(extractConnectorKey("switch to Service Now please")).toBe("servicenow");
    expect(extractConnectorKey("go to azure devops")).toBe("ado");
    expect(extractConnectorKey("open settings")).toBeUndefined();
  });
});

describe("name extraction", () => {
  it("takes the words after the action as the name, when the admin just says it", () => {
    expect(extractName("create connector payments")).toBe("payments");
    expect(extractName("create connector Payments Platform")).toBe("Payments Platform");
    expect(extractName("add a new connector for the payments team")).toBe("payments team");
  });

  it("takes a name introduced by named or called, or in quotes", () => {
    expect(extractName("create connector named Payments Platform")).toBe("Payments Platform");
    expect(extractName('create a connector called "Checkout Team"')).toBe("Checkout Team");
  });

  it("returns undefined when no name was given", () => {
    expect(extractName("add new connector")).toBeUndefined();
  });
});

describe("CommandEngine handling", () => {
  it("runs an exact match straight away, with the name the admin gave", async () => {
    const run = vi.fn().mockResolvedValue(undefined);
    const engine = new CommandEngine([
      { id: "create-connector", description: "x", tokenSets: [["create", "connector"]], extract: (i) => ({ name: extractName(i) ?? "" }), run },
    ]);
    const controller = fakeController();
    const askUser = vi.spyOn(controller, "askUser");
    await engine.handle("create connector payments", controller);
    expect(run).toHaveBeenCalledWith(controller, { name: "payments" });
    expect(askUser).not.toHaveBeenCalled();
  });

  it("acts on the closest command directly, without asking to confirm", async () => {
    const run = vi.fn().mockResolvedValue(undefined);
    const controller = fakeController();
    const askUser = vi.spyOn(controller, "askUser");
    await stub(run, [["refetch", "jira"]]).handle("refetch", controller);
    expect(run).toHaveBeenCalledWith(controller, {});
    expect(askUser).not.toHaveBeenCalled();
  });

  it("asks once, in plain words, when nothing relates, and acts on the answer", async () => {
    const run = vi.fn().mockResolvedValue(undefined);
    const controller = fakeController();
    const askUser = vi.spyOn(controller, "askUser").mockResolvedValue("ping");
    await stub(run).handle("blah blah", controller);
    expect(askUser).toHaveBeenCalledTimes(1);
    expect(run).toHaveBeenCalledWith(controller, {});
  });

  it("ends politely with no action when the admin gives no answer", async () => {
    const run = vi.fn().mockResolvedValue(undefined);
    const controller = fakeController();
    const speak = vi.spyOn(controller, "speak").mockResolvedValue();
    vi.spyOn(controller, "askUser").mockResolvedValue("");
    await stub(run).handle("blah blah", controller);
    expect(run).not.toHaveBeenCalled();
    expect(speak).toHaveBeenCalledWith("No problem. Whenever you're ready, just tell me.");
  });

  it("gives one short hint, not the menu, when the answer still matches nothing", async () => {
    const run = vi.fn().mockResolvedValue(undefined);
    const controller = fakeController();
    const speak = vi.spyOn(controller, "speak").mockResolvedValue();
    vi.spyOn(controller, "askUser").mockResolvedValue("hmm");
    await stub(run).handle("blah blah", controller);
    expect(run).not.toHaveBeenCalled();
    expect(speak.mock.calls.flat().join(" ")).toMatch(/not sure yet/);
  });

  it("ends quietly when the admin stops a workflow part way through", async () => {
    const run = vi.fn().mockRejectedValue(new AssistantCancelledError("stopped"));
    await expect(stub(run).handle("ping", fakeController())).resolves.toBeUndefined();
  });

  it("ends quietly after a workflow has already explained why it stopped", async () => {
    const run = vi.fn().mockRejectedValue(new AssistantActionError("missing element"));
    await expect(stub(run).handle("ping", fakeController())).resolves.toBeUndefined();
  });
});
