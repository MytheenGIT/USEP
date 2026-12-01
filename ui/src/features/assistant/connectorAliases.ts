import { ConnectorKey } from "../../shared/api/types";

/** Every connector the app knows, and the words the admin might use to name it. */
export const CONNECTOR_ALIASES: [ConnectorKey, string[]][] = [
  ["servicenow", ["service now", "servicenow"]],
  ["ado", ["azure devops", "azure dev ops", "devops", "ado"]],
  ["jira", ["jira"]],
  ["confluence", ["confluence"]],
  ["gitlab", ["gitlab", "git lab"]],
  ["github", ["github", "git hub"]],
  ["figma", ["figma"]],
];

/** The connector the admin named, by any of its common aliases — longer, more specific aliases win over short ones. */
export function extractConnectorKey(input: string): ConnectorKey | undefined {
  const norm = ` ${input.toLowerCase().replace(/[^a-z0-9\s]/g, " ")} `;
  let best: ConnectorKey | undefined;
  let bestLen = 0;
  for (const [key, aliases] of CONNECTOR_ALIASES) {
    for (const alias of aliases) {
      if (norm.includes(` ${alias} `) && alias.length > bestLen) {
        best = key;
        bestLen = alias.length;
      }
    }
  }
  return best;
}
