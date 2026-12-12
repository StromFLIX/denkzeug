import type { ExtensionAPI } from "@earendil-works/pi-coding-agent";

type Mode = "direct" | "searchable";
type Policy = { default?: Mode; groups?: Record<string, Mode>; tools?: Record<string, Mode> };

function readPolicy(): Policy {
  try { return JSON.parse(process.env.NAUTIONETTE_TOOL_EXPOSURE_JSON || "null") ?? {}; }
  catch { return {}; }
}

const policy = process.env.NAUTIONETTE_MEMBER_MODE === "true" ? {} : readPolicy();
const own = (map: Record<string, Mode> | undefined, key: string) =>
  map && Object.hasOwn(map, key) ? map[key] : undefined;

export function toolGroup(name: string, server: unknown): string {
  if (typeof server === "string" && server) return server;
  // Compatibility with a gateway not yet stamping federation metadata. Group
  // keys can contain underscores, so prefer the longest matching saved prefix.
  const match = Object.keys(policy.groups ?? {}).filter(group => name.startsWith(`${group}_`))
    .sort((a, b) => b.length - a.length)[0];
  return match || name.split("_")[0] || "other";
}

export function exposureFor(name: string, group: string): "direct" | "codemode" {
  return (own(policy.tools, name) ?? own(policy.groups, group) ?? policy.default) === "searchable"
    ? "codemode" : "direct";
}

type RegisteredExposure = { name: string; exposure?: string };
const MARKER = "nautionette.codemode-activation";

export function manageToolExposure(pi: ExtensionAPI, tools: readonly RegisteredExposure[]) {
  const searchable = new Set(tools.filter(tool => tool.exposure === "codemode").map(tool => tool.name));
  const direct = tools.filter(tool => tool.exposure !== "codemode").map(tool => tool.name);

  // Pi restores declared tools by name from the native transcript, regardless
  // of current exposure. Reconcile before startup prompts and after tree moves.
  function reconcile() {
    const current = pi.getActiveTools();
    const next = new Set(current.filter(name => !searchable.has(name)));
    for (const name of direct) next.add(name);
    if (searchable.size) next.add("codemode");
    if (next.size !== current.length || current.some(name => !next.has(name))) pi.setActiveTools([...next]);
  }
  pi.on("session_start", (_event, ctx) => {
    const previous = ctx.sessionManager.getBranch().findLast(entry =>
      entry.type === "custom" && entry.customType === MARKER)?.data === true;
    if (searchable.size) {
      if (!pi.getAllTools().some(tool => tool.name === "codemode")) {
        throw new Error("Searchable tools require Pi's Codemode extension");
      }
      if (!previous && !pi.getActiveTools().includes("codemode")) pi.appendEntry(MARKER, true);
    } else if (previous) {
      const independent = pi.getAllTools().some(tool => tool.exposure === "codemode" || tool.exposure === "deferred");
      if (!independent) pi.setActiveTools(pi.getActiveTools().filter(name => name !== "codemode"));
      pi.appendEntry(MARKER, false);
    }
    reconcile();
  });
  if (searchable.size) {
    pi.on("session_tree", reconcile);
    pi.on("context_with_system", event => {
      // pi-messages forwards historical system patches, not only the active
      // loadout. Keep old schemas and prompt snippets out of resumed requests
      // without changing the saved transcript or unrelated tools.
      let changed = false;
      const messages = event.messages.map(message => {
        if (message.role !== "system") return message;
        const { toolsAdded, toolsRemoved, sections, ...rest } = message;
        const added = toolsAdded?.filter(tool => !searchable.has(tool.name));
        const removed = toolsRemoved?.filter(tool => !searchable.has(tool.name));
        const snippets = sections?.tools?.split("\n").filter(line => {
          const name = /^- (\S+): /.exec(line)?.[1];
          return !name || !searchable.has(name);
        }).join("\n");
        if (added?.length === toolsAdded?.length && removed?.length === toolsRemoved?.length && snippets === sections?.tools) return message;
        changed = true;
        return {
          ...rest,
          ...(added?.length ? { toolsAdded: added } : {}),
          ...(removed?.length ? { toolsRemoved: removed } : {}),
          ...(sections ? { sections: snippets === undefined ? sections : { ...sections, tools: snippets } } : {}),
        };
      });
      if (changed) return { messages };
    });
  }
}
