import type { Api } from "@earendil-works/pi-ai";

export type StructuredFormat = { type: "json_object" } | {
  type: "json_schema";
  name: string;
  schema: Record<string, unknown>;
  description?: string;
  strict?: boolean | null;
};

export class OpenAIParameterError extends Error {
  constructor(message: string, readonly param: string, readonly code = "invalid_request") {
    super(message);
  }
}

export function isObject(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === "object" && !Array.isArray(value);
}

export function parseOutputFormat(value: unknown, param: "response_format" | "text.format"): StructuredFormat | undefined {
  if (value === undefined) return;
  if (!isObject(value)) throw new OpenAIParameterError(`'${param}' must be an object`, param);
  const type = value.type;
  if (type !== "text" && type !== "json_object" && type !== "json_schema") {
    throw new OpenAIParameterError(`'${param}.type' must be text, json_object, or json_schema`, `${param}.type`);
  }
  const nested = param === "response_format" && type === "json_schema";
  const fields = ["name", "schema", "description", "strict"];
  const allowed = nested ? ["type", "json_schema"] : type === "json_schema" ? ["type", ...fields] : ["type"];
  const extra = Object.keys(value).find(key => !allowed.includes(key));
  if (extra !== undefined) throw new OpenAIParameterError(`Unsupported field in '${param}'`, `${param}.${extra}`, "unsupported_parameter");
  if (type === "text") return;
  if (type === "json_object") return { type };

  const schemaParam = nested ? `${param}.json_schema` : param;
  const config = nested ? value.json_schema : value;
  if (!isObject(config)) throw new OpenAIParameterError(`'${schemaParam}' must be an object`, schemaParam);
  if (nested && Object.keys(config).some(key => !fields.includes(key))) {
    throw new OpenAIParameterError(`Unsupported field in '${schemaParam}'`, schemaParam, "unsupported_parameter");
  }
  const { name, schema, description, strict } = config;
  if (typeof name !== "string" || !/^[a-zA-Z0-9_-]{1,64}$/u.test(name)) {
    throw new OpenAIParameterError(`'${schemaParam}.name' must contain 1–64 letters, digits, underscores, or hyphens`, `${schemaParam}.name`);
  }
  if (!isObject(schema)) throw new OpenAIParameterError(`'${schemaParam}.schema' must be a JSON Schema object`, `${schemaParam}.schema`);
  if (description !== undefined && typeof description !== "string") {
    throw new OpenAIParameterError(`'${schemaParam}.description' must be a string`, `${schemaParam}.description`);
  }
  if (strict != null && typeof strict !== "boolean") {
    throw new OpenAIParameterError(`'${schemaParam}.strict' must be a boolean or null`, `${schemaParam}.strict`);
  }
  return { type, name, schema, ...(description !== undefined ? { description } : {}), ...(strict !== undefined ? { strict } : {}) };
}

export function isResponsesApi(api: Api): boolean {
  return api === "openai-responses" || api === "azure-openai-responses" || api === "openai-codex-responses";
}

export function supportsStructuredFormat(api: Api): boolean {
  return api === "openai-completions" || isResponsesApi(api);
}

/** Wire shape follows the resolved adapter, not the gateway endpoint called by the client. */
export function applyOutputFormat(payload: Record<string, unknown>, api: Api, provider: string, format: StructuredFormat): void {
  if (api === "openai-completions") {
    const { type, ...config } = format;
    payload.response_format = type === "json_schema" ? { type, json_schema: config } : { type };
    if (provider === "openrouter") {
      // Otherwise OpenRouter can select an upstream endpoint that ignores response_format.
      payload.provider = { ...(isObject(payload.provider) ? payload.provider : {}), require_parameters: true };
    }
  } else if (isResponsesApi(api)) {
    payload.text = { ...(isObject(payload.text) ? payload.text : {}), format };
  } else {
    throw new Error(`Upstream API '${api}' does not support gateway structured output`);
  }
}

export function isJsonOutput(format: StructuredFormat, text: string): boolean {
  try {
    const output: unknown = JSON.parse(text);
    return format.type !== "json_object" || isObject(output);
  } catch {
    return false;
  }
}

/** pi-ai normalizes Responses refusals to text and omits Chat refusal deltas. Keep refusals out of JSON output. */
export function trackRefusal(onResponsesTextDelta?: (delta: string) => void, onRefusalDelta?: (delta: string) => void) {
  let refusal = "";
  return {
    observe(event: unknown) {
      if (!isObject(event)) return;
      if (event.type === "response.output_text.delta" && typeof event.delta === "string") {
        onResponsesTextDelta?.(event.delta);
      } else if (event.type === "response.refusal.delta" && typeof event.delta === "string") {
        refusal += event.delta;
        onRefusalDelta?.(event.delta);
      } else if (event.type === "response.refusal.done" && typeof event.refusal === "string") {
        refusal = event.refusal;
      } else if (event.type === "response.output_item.done" && isObject(event.item) && Array.isArray(event.item.content)) {
        const final = event.item.content
          .flatMap(part => isObject(part) && part.type === "refusal" && typeof part.refusal === "string" ? [part.refusal] : [])
          .join("");
        if (final) refusal = final;
      } else if (Array.isArray(event.choices)) {
        const choice = event.choices[0];
        if (typeof choice?.delta?.refusal === "string") {
          refusal += choice.delta.refusal;
          onRefusalDelta?.(choice.delta.refusal);
        }
      }
    },
    get value() { return refusal; },
  };
}
