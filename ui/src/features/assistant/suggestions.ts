/**
 * A small, rule-based "what next" brain: no model, no network — just the same deterministic
 * thinking as the rest of the assistant, reading the current page and saying what a sensible next
 * step could be. Each suggestion either names a command the assistant can run for the admin (after
 * asking them for anything it still needs), or, when the next step is inherently the admin's own
 * click (submitting a form that creates data), says so plainly instead of offering to do it.
 */
export interface Suggestion {
  label: string;
  /** A phrase CommandEngine can match, if the assistant is able to carry this step out itself. */
  command?: string;
}

export function suggestNextSteps(hash: string): Suggestion[] {
  const route = hash || "#/configurations";

  if (/^#\/configurations\/new/.test(route)) {
    return [{ label: "Pick the connectors you have, fill in their details, then press Create yourself — that step is always yours." }];
  }
  if (/^#\/configurations\/[^/]+\/add/.test(route)) {
    return [{ label: "Choose the connector to add, fill it in, then press Add yourself." }];
  }
  if (/^#\/configurations\/[^/]+\/graph/.test(route)) {
    return [{ label: "Ask about anything you see here — switch to “Ask the agent” for a question in plain words." }];
  }
  if (/^#\/configurations\/[^/]+$/.test(route)) {
    return [
      { label: "Refetch a connector to pull in the latest data", command: "refetch jira" },
      { label: "Open its knowledge graph", command: "view analytics" },
      { label: "Add another connector to this configuration yourself, from “Add a connector”." },
    ];
  }
  if (/^#\/settings/.test(route)) {
    return [{ label: "Open the Scheduler tab and review how often sources are re-read", command: "show settings" }];
  }
  if (/^#\/configurations$/.test(route)) {
    return [
      { label: "Set up a new connector", command: "create connector" },
      { label: "Review Settings and the scheduler", command: "show settings" },
    ];
  }
  return [];
}
