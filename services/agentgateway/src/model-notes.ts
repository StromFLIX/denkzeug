import { isObject } from "./openai-format.js";

const MAX_NOTE_CHARS = 4_000;

export type ModelNoteUpdate = { id: string; text: string; replace?: true };

/** Select only Responses API summary events. Pi's generic thinking stream can
 * contain raw reasoning (or an opaque replay signature), not displayable notes. */
export function createModelNotes() {
  const blocks = new Map<number, { part: number; length: number }>();
  let pending: ModelNoteUpdate[] = [];
  return {
    observe(event: unknown) {
      if (!isObject(event) || typeof event.output_index !== "number") return;
      const index = event.output_index;
      if (event.type === "response.reasoning_summary_text.delta" && typeof event.delta === "string") {
        const part = typeof event.summary_index === "number" ? event.summary_index : 0;
        const block = blocks.get(index) ?? { part, length: 0 };
        const text = ((part > block.part ? "\n\n" : "") + event.delta).slice(0, MAX_NOTE_CHARS - block.length);
        block.part = Math.max(part, block.part);
        block.length += text.length;
        blocks.set(index, block);
        if (text) pending.push({ id: String(index), text });
      } else if (event.type === "response.output_item.done" && isObject(event.item) && event.item.type === "reasoning") {
        const summary = Array.isArray(event.item.summary) ? event.item.summary
          .flatMap((part: unknown) => isObject(part) && part.type === "summary_text" && typeof part.text === "string" ? [part.text] : [])
          .join("\n\n").slice(0, MAX_NOTE_CHARS) : "";
        if (summary.trim()) pending.push({ id: String(index), text: summary, replace: true });
        blocks.delete(index);
      }
    },
    drain() {
      const updates = pending;
      pending = [];
      return updates;
    },
  };
}
