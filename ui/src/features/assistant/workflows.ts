import { paths } from "../../app/router";
import { CONNECTOR_META } from "../../shared/api/connectors";
import { ConnectorKey } from "../../shared/api/types";
import { AvatarController } from "./AvatarController";
import { extractConnectorKey } from "./connectorAliases";

const CONNECTOR_CHOICES = Object.values(CONNECTOR_META).map((m) => m.label).join(", ");

const READY_SEARCH_TIMEOUT_MS = 4000;
const REFETCH_TIMEOUT_MS = 20000;

const isVisible = (el: Element | null): el is HTMLElement => !!el && (el as HTMLElement).offsetParent !== null;

/**
 * Starts a new connector: the admin's name (said in the command, or asked for), then which connector
 * to set up, whose tab is opened for the admin to fill in. Pressing Create is a separate spoken
 * command ("create it"), so creating never happens without the admin asking for it.
 */
export async function runCreateConnector(controller: AvatarController, args: { name?: string } = {}): Promise<void> {
  controller.beginSteps(["Open Connectors", "Start a new connector", "Get the name from you", "Choose the connector"]);
  await controller.speak("I will set up a new connector for you.");
  await controller.pointTo("nav-connectors");
  await controller.highlightElement("nav-connectors");
  if (!isVisible(document.querySelector('[data-assistant-id="new-connector"]'))) {
    await controller.clickElement("nav-connectors");
  }
  controller.completeStep(0);

  await controller.pointTo("new-connector");
  await controller.clickElement("new-connector");
  await controller.navigate(paths.newConfiguration(), "config-name");
  controller.completeStep(1);

  await controller.moveToElement("config-name");
  const name = args.name?.trim() || (await controller.askUser('What would you like to name this connector? For example, "Payments Platform".')).trim();
  controller.completeStep(2);

  if (name) {
    await controller.fillInput("config-name", name);
    await controller.speak(`"${name}" is filled in.`);
  } else {
    await controller.speak("No problem — type the name yourself when you're ready.");
  }

  const reply = await controller.askUser(`Which connector would you like to set up? You can choose ${CONNECTOR_CHOICES}.`);
  const key = extractConnectorKey(reply);
  if (!key) {
    await controller.speak(`I didn't catch which connector that is. Say one of: ${CONNECTOR_CHOICES}.`);
    return;
  }
  await openConnectorTab(controller, key);
  controller.completeStep(3);
}

/** Opens Settings, switches to the Scheduler tab, and explains what a cron field means. */
export async function runShowSettings(controller: AvatarController): Promise<void> {
  controller.beginSteps(["Open Settings", "Open the Scheduler tab", "Explain a cron field"]);
  await controller.speak("Let's look at Settings.");
  await controller.highlightElement("nav-settings");
  await controller.clickElement("nav-settings");
  await controller.navigate(paths.settings(), "settings-tab-scheduler");
  controller.completeStep(0);

  await controller.pointTo("settings-tab-scheduler");
  await controller.clickElement("settings-tab-scheduler");
  await controller.moveToElement("cron-jira");
  controller.completeStep(1);

  await controller.pointTo("cron-jira");
  await controller.speak(
    'This is a five-field cron expression in UTC — minute, hour, day of month, month, day of week. For example "*/30 * * * *" means every 30 minutes.',
  );
  controller.completeStep(2);
}

const normalizeName = (s: string) => s.toLowerCase().replace(/[^a-z0-9]+/g, " ").trim();

/**
 * Navigates to a ready configuration's detail page — asking the admin which one, by name, rather
 * than picking one on its own. Skipped only when the admin is already looking at that exact page,
 * since that was their own navigation, not a guess.
 */
const STATUS_LABEL: Record<string, string> = { processing: "still being read into a knowledge graph", submitted: "queued to be read", failed: "not ready — its last run failed" };

async function openReadyConfiguration(controller: AvatarController, alreadyThereId: string, purpose: string): Promise<boolean> {
  if (document.querySelector(`[data-assistant-id="${alreadyThereId}"]`)) return true;
  await controller.navigate(paths.configurations());
  await controller
    .waitUntil(() => document.querySelector('[data-assistant-id="config-row"]') !== null || document.querySelector(".empty") !== null, READY_SEARCH_TIMEOUT_MS)
    .catch(() => undefined);
  const rows = Array.from(document.querySelectorAll('[data-assistant-id="config-row"]')) as HTMLElement[];
  if (!rows.length) {
    await controller.speak("You don't have any connectors yet — say “create connector” and I'll help you set one up.");
    return false;
  }
  const ready = rows.filter((el) => el.getAttribute("data-config-status") === "ready");
  if (!ready.length) {
    await controller.speak("None of your connectors are ready yet — they're still being read into a knowledge graph. That usually takes a few moments, so please check back shortly.");
    return false;
  }
  const names = ready.map((r) => r.textContent?.trim() ?? "").filter(Boolean);
  const reply = await controller.askUser(`Which connector would you like me to ${purpose}? You have: ${names.join(", ")}.`);
  const normReply = normalizeName(reply);
  if (!normReply) {
    await controller.speak("I didn't catch a name, so I'll leave that to you.");
    return false;
  }
  const matchesReply = (r: HTMLElement) => {
    const n = normalizeName(r.textContent ?? "");
    return n.includes(normReply) || normReply.includes(n);
  };
  const chosen = rows.find(matchesReply);
  if (!chosen) {
    await controller.speak(`I couldn't match "${reply.trim()}" to one of your connectors, so I'll leave that to you.`);
    return false;
  }
  const status = chosen.getAttribute("data-config-status") ?? "";
  if (status !== "ready") {
    const name = chosen.textContent?.trim() ?? "that connector";
    await controller.speak(`"${name}" is ${STATUS_LABEL[status] ?? "not ready yet"}. Please check back shortly.`);
    return false;
  }
  await controller.moveToElement(chosen);
  await controller.clickElement(chosen);
  await controller.findElement(alreadyThereId);
  return true;
}

/** Refetches Jira on whichever ready configuration the admin names, and reports the new "Last read" time. */
export async function runRefetchJira(controller: AvatarController): Promise<void> {
  controller.beginSteps(["Find out which connector", "Start Refetch", "Wait for it to finish"]);
  await controller.speak("I can refetch Jira for you — I'll need to know which connector.");
  if (!(await openReadyConfiguration(controller, "refetch-jira", "refetch Jira on"))) return;
  controller.completeStep(0);

  await controller.pointTo("refetch-jira");
  await controller.highlightElement("refetch-jira");
  await controller.clickElement("refetch-jira");
  controller.completeStep(1);

  await controller.waitUntil(() => document.querySelector('[data-assistant-id="config-status"]')?.textContent?.trim() === "Ready", REFETCH_TIMEOUT_MS);
  const text = document.querySelector('[data-assistant-id="read-times-jira"]')?.textContent?.replace(/\s+/g, " ").trim();
  await controller.speak(text ? `Done. ${text}.` : "Done. Jira has been refetched.");
  controller.completeStep(2);
}

/** Opens the knowledge graph for whichever ready configuration the admin names — the closest equivalent of "view analytics" here. */
export async function runViewAnalytics(controller: AvatarController): Promise<void> {
  controller.beginSteps(["Find out which connector", "Open its knowledge graph"]);
  await controller.speak("I can open a knowledge graph for you — I'll need to know which connector.");
  if (!(await openReadyConfiguration(controller, "view-knowledge-graph", "open the knowledge graph for"))) return;
  controller.completeStep(0);

  await controller.pointTo("view-knowledge-graph");
  await controller.highlightElement("view-knowledge-graph");
  await controller.clickElement("view-knowledge-graph");
  await controller.findElement("graph-page");
  controller.completeStep(1);
  await controller.speak("Here is the knowledge graph.");
}

/** Opens one connector's tab on the open form, then asks the admin to fill it in and say "create it" when ready. */
async function openConnectorTab(controller: AvatarController, key: ConnectorKey): Promise<void> {
  const label = CONNECTOR_META[key].label;
  const tabId = `connector-tab-${key}`;
  await controller.moveToElement(tabId);
  await controller.pointTo(tabId);
  await controller.clickElement(tabId);
  await controller.speak(`${label} is open. Fill in its details yourself — I never enter tokens or passwords. When you're ready, say "create it".`);
}

/**
 * Switches to a connector's tab on the connector form already open. It never starts a new connector
 * itself: with no form open it says how to start one.
 */
export async function runOpenConnector(controller: AvatarController, args: { connector?: string } = {}): Promise<void> {
  let key = args.connector as ConnectorKey | undefined;
  if (!key) {
    const reply = await controller.askUser(`Which connector would you like to set up? You can choose ${CONNECTOR_CHOICES}.`);
    key = extractConnectorKey(reply);
  }
  if (!key) {
    await controller.speak(`I didn't catch which connector that is. Say one of: ${CONNECTOR_CHOICES}.`);
    return;
  }
  const formOpen = !!document.querySelector('[data-assistant-id="config-name"], [data-assistant-id^="connector-tab-"]');
  if (!formOpen) {
    await controller.speak(`To set up ${CONNECTOR_META[key].label}, first say "create connector" and give it a name.`);
    return;
  }
  controller.beginSteps([`Open ${CONNECTOR_META[key].label}`]);
  await openConnectorTab(controller, key);
  controller.completeStep(0);
}

/** Presses the form's Create button, only when the admin has asked for it by voice. */
export async function runSubmitConnector(controller: AvatarController): Promise<void> {
  if (!document.querySelector('[data-assistant-id="connector-create"]')) {
    await controller.speak(`There's no connector form open right now. Say "create connector" to start one.`);
    return;
  }
  controller.beginSteps(["Press Create"]);
  await controller.highlightElement("connector-create");
  await controller.clickElement("connector-create");
  controller.completeStep(0);
  await controller.speak("Creating it now.");
}
