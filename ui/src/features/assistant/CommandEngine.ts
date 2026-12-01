import { AssistantActionError, AvatarController } from "./AvatarController";
import { CONNECTOR_ALIASES, extractConnectorKey } from "./connectorAliases";
import { runCreateConnector, runOpenConnector, runRefetchJira, runShowSettings, runSubmitConnector, runViewAnalytics } from "./workflows";

export interface CommandDef {
  id: string;
  /** Shown in the clickable command list. */
  description: string;
  /** Each inner array is one accepted phrasing: every word in it must appear (in any order, extra words ignored). */
  tokenSets: string[][];
  /** Pulls out whatever the admin's own words already gave, e.g. a name — so the workflow never has to invent one. */
  extract?: (input: string) => Record<string, string>;
  run: (controller: AvatarController, args: Record<string, string>) => Promise<void>;
}

const NOT_SURE_HINT = `I'm not sure yet. Try something like "create connector Payments" or "open Jira".`;

/** Words that describe the action rather than name the thing, so what remains after them is the name. */
const CREATE_FILLER = /\b(create|make|add|new|setup|set|up|start|connector|a|an|the|please|for|me|named|called|name|is|with)\b/gi;

/**
 * The name the admin gave: a quoted phrase, whatever follows "named"/"called", or — for a plain
 * "create connector payments" — the words left once the action words are removed.
 */
export function extractName(input: string): string | undefined {
  const quoted = input.match(/["“]([^"”]+)["”]/) ?? input.match(/'([^']+)'/);
  if (quoted) return quoted[1].trim();
  const keyword = input.match(/\b(?:named|called|name(?:d)?\s+is|with\s+the\s+name)\s*[:\-]?\s*(.+)$/i);
  if (keyword) return keyword[1].trim().replace(/[.?!]+$/, "");
  const rest = input
    .replace(CREATE_FILLER, " ")
    .replace(/[^\p{L}\p{N}\s&_.'-]/gu, " ")
    .replace(/\s+/g, " ")
    .trim();
  return rest || undefined;
}

/** "open jira", "switch to service now", "fill in azure devops" — any verb plus any alias. */
const OPEN_CONNECTOR_VERBS = ["open", "switch", "go", "fill", "choose", "pick", "select", "use", "connect", "establish"];
const openConnectorTokenSets: string[][] = CONNECTOR_ALIASES.flatMap(([, aliases]) =>
  aliases.flatMap((alias) => OPEN_CONNECTOR_VERBS.map((verb) => [verb, ...alias.split(" ")])),
);

export const COMMANDS: CommandDef[] = [
  {
    id: "create-connector",
    description: 'Create connector — say the name too, e.g. "create connector Payments Platform"',
    tokenSets: [["create", "connector"], ["new", "connector"], ["make", "connector"], ["add", "connector"], ["setup", "connector"], ["set", "up", "connector"], ["start", "connector"]],
    extract: (input) => {
      const args: Record<string, string> = {};
      const name = extractName(input);
      if (name) args.name = name;
      return args;
    },
    run: runCreateConnector,
  },
  {
    id: "open-connector",
    description: 'Open a connector — say which one, e.g. "open Jira", so you can fill in its details yourself',
    tokenSets: openConnectorTokenSets,
    extract: (input) => {
      const args: Record<string, string> = {};
      const connector = extractConnectorKey(input);
      if (connector) args.connector = connector;
      return args;
    },
    run: runOpenConnector,
  },
  {
    id: "submit-connector",
    description: 'Create it — once the details are filled in, say "create it" and I\'ll press Create',
    tokenSets: [["create", "it"], ["submit"], ["save", "it"]],
    run: runSubmitConnector,
  },
  {
    id: "show-settings",
    description: "Show settings — opens Settings and explains the scheduler",
    tokenSets: [["show", "settings"], ["open", "settings"], ["settings"], ["show", "scheduler"], ["open", "scheduler"], ["check", "scheduler"], ["review", "scheduler"], ["scheduler"], ["preferences"], ["options"]],
    run: runShowSettings,
  },
  {
    id: "refetch-jira",
    description: "Refetch Jira — refetches Jira on a connector you choose",
    tokenSets: [
      ["refetch", "jira"], ["refresh", "jira"], ["resync", "jira"], ["rerun", "jira"], ["update", "jira"], ["generate", "report"], ["pull", "jira"], ["sync", "jira"],
    ],
    run: runRefetchJira,
  },
  {
    id: "view-analytics",
    description: "View analytics — opens the knowledge graph for a connector you choose",
    tokenSets: [
      ["view", "analytics"], ["show", "analytics"], ["analytics"], ["view", "knowledge", "graph"], ["knowledge", "graph"],
      ["show", "graph"], ["view", "graph"], ["open", "graph"], ["insights"], ["stats"], ["statistics"],
    ],
    run: runViewAnalytics,
  },
];

/** Lowercases and splits on anything that is not a letter or digit, dropping empty tokens. */
export function tokenize(input: string): Set<string> {
  return new Set(
    input
      .toLowerCase()
      .replace(/[^a-z0-9\s]/g, " ")
      .split(/\s+/)
      .filter(Boolean),
  );
}

const matchesAnySet = (tokens: Set<string>, tokenSets: string[][]): boolean => tokenSets.some((set) => set.every((t) => tokens.has(t)));

/** How many words of its best-matching phrasing this command shares with the input — 0 means no overlap at all. */
const overlapScore = (tokens: Set<string>, tokenSets: string[][]): number => Math.max(0, ...tokenSets.map((set) => set.filter((t) => tokens.has(t)).length));

/**
 * Deterministic phrase matching: no LLM, no network. Case-insensitive and tolerant of extra words.
 * Every workflow is read-only or stops before submitting, so acting on the closest command without a
 * confirmation round-trip is safe; a workflow that needs a detail (a name, a connector) asks for it itself.
 */
export class CommandEngine {
  constructor(private readonly commands: CommandDef[] = COMMANDS) {}

  match(input: string): CommandDef | null {
    const tokens = tokenize(input);
    return this.commands.find((c) => matchesAnySet(tokens, c.tokenSets)) ?? null;
  }

  /** The command sharing the most words with the input, or null when none shares any. */
  closestMatch(input: string): CommandDef | null {
    const tokens = tokenize(input);
    let best: CommandDef | null = null;
    let bestScore = 0;
    for (const c of this.commands) {
      const score = overlapScore(tokens, c.tokenSets);
      if (score > bestScore) {
        bestScore = score;
        best = c;
      }
    }
    return best;
  }

  private async dispatch(input: string, controller: AvatarController): Promise<boolean> {
    const command = this.match(input) ?? this.closestMatch(input);
    if (!command) return false;
    await command.run(controller, command.extract?.(input) ?? {});
    return true;
  }

  /**
   * Acts on what the admin said straight away. If nothing relates to any command, asks once, in plain
   * words, and acts on that answer. A workflow that stopped already explained why, so it ends quietly.
   */
  async handle(input: string, controller: AvatarController): Promise<void> {
    controller.clearCancelled(); // a fresh command always gets a fresh run, even right after a stop
    try {
      if (await this.dispatch(input, controller)) return;
      const reply = await controller.askUser("I didn't quite catch that. What would you like to do?");
      if (!reply.trim()) {
        await controller.speak("No problem. Whenever you're ready, just tell me.");
        return;
      }
      if (!(await this.dispatch(reply, controller))) await controller.speak(NOT_SURE_HINT);
    } catch (e) {
      if (e instanceof AssistantActionError) return;
      throw e;
    }
  }
}
