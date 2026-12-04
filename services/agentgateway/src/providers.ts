import type { CredentialStore, MutableModels } from "@earendil-works/pi-ai";
import { builtinModels } from "@earendil-works/pi-ai/providers/all";

export interface ProviderExtraField {
  key: string;
  env: string;
  label: string;
  placeholder?: string;
  help?: string;
  required?: boolean;
  secret?: boolean;
  default?: string;
}

export const CLOUD_EXTRA_FIELDS: Record<string, ProviderExtraField[]> = {
  "amazon-bedrock": [
    {
      key: "aws_region",
      env: "AWS_REGION",
      label: "AWS region",
      placeholder: "us-east-1",
      default: "us-east-1",
      required: true,
      help: "AWS region where Bedrock models are enabled.",
    },
    {
      key: "aws_access_key_id",
      env: "AWS_ACCESS_KEY_ID",
      label: "AWS access key ID (optional if using bearer token)",
      placeholder: "AKIA…",
      help: "Optional IAM access key ID; leave empty when using a Bedrock bearer token or IAM role.",
    },
    {
      key: "aws_secret_access_key",
      env: "AWS_SECRET_ACCESS_KEY",
      label: "AWS secret access key (optional)",
      secret: true,
      help: "Paired with AWS access key ID when not using a Bedrock bearer token.",
    },
  ],
  azure: [
    {
      key: "azure_base_url",
      env: "AZURE_OPENAI_BASE_URL",
      label: "Azure OpenAI endpoint URL",
      placeholder: "https://my-resource.openai.azure.com/openai/v1",
      required: true,
      help: "Your Azure OpenAI resource endpoint URL.",
    },
    {
      key: "azure_deployment_map",
      env: "AZURE_OPENAI_DEPLOYMENT_NAME_MAP",
      label: "Deployment name map (optional)",
      placeholder: "gpt-4o=my-gpt4o-deployment",
      help: "Optional comma-separated model=deployment overrides.",
    },
  ],
  "google-vertex": [
    {
      key: "google_cloud_project",
      env: "GOOGLE_CLOUD_PROJECT",
      label: "Google Cloud project ID",
      placeholder: "my-gcp-project",
      required: true,
      help: "GCP project ID with Vertex AI enabled.",
    },
    {
      key: "google_cloud_location",
      env: "GOOGLE_CLOUD_LOCATION",
      label: "Google Cloud location",
      placeholder: "us-central1",
      default: "us-central1",
      required: true,
      help: "Vertex AI region (for example us-central1, europe-west4, or global).",
    },
  ],
  "cloudflare-ai-gateway": [
    {
      key: "cloudflare_account_id",
      env: "CLOUDFLARE_ACCOUNT_ID",
      label: "Cloudflare account ID",
      placeholder: "32-hex account ID",
      required: true,
    },
    {
      key: "cloudflare_gateway_id",
      env: "CLOUDFLARE_GATEWAY_ID",
      label: "Cloudflare AI Gateway ID",
      placeholder: "my-gateway",
      required: true,
    },
  ],
  "cloudflare-workers-ai": [
    {
      key: "cloudflare_account_id",
      env: "CLOUDFLARE_ACCOUNT_ID",
      label: "Cloudflare account ID",
      placeholder: "32-hex account ID",
      required: true,
    },
  ],
};

export interface BuiltinProviderDescriptor {
  id: string;
  name: string;
  base_url: string;
  model_count: number;
  supports_api_key: boolean;
  api_key_name: string | null;
  supports_oauth: boolean;
  oauth_name: string | null;
  oauth_is_subscription: boolean;
  has_oauth_credential: boolean;
  extra_fields: ProviderExtraField[];
}

export function createGatewayModels(credentialStore: CredentialStore): MutableModels {
  return builtinModels({ credentials: credentialStore });
}

export async function listBuiltinProviders(
  models: MutableModels,
  credentialStore: CredentialStore,
): Promise<BuiltinProviderDescriptor[]> {
  const creds = await credentialStore.list();
  const oauthSet = new Set(creds.filter((c) => c.type === "oauth").map((c) => c.providerId));
  const out: BuiltinProviderDescriptor[] = [];
  for (const provider of models.getProviders()) {
    const chatModels = provider.getModels();
    out.push({
      id: provider.id,
      name: provider.name,
      base_url: provider.baseUrl ?? "",
      model_count: chatModels.length,
      supports_api_key: Boolean(provider.auth?.apiKey),
      api_key_name: provider.auth?.apiKey?.name ?? null,
      supports_oauth: Boolean(provider.auth?.oauth),
      oauth_name: provider.auth?.oauth?.name ?? null,
      oauth_is_subscription: Boolean(provider.auth?.oauth?.isSubscription),
      has_oauth_credential: oauthSet.has(provider.id),
      extra_fields: CLOUD_EXTRA_FIELDS[provider.id] ?? [],
    });
  }
  out.sort((a, b) => a.name.localeCompare(b.name));
  return out;
}

export function listProviderModels(models: MutableModels, providerId: string): Array<Record<string, unknown>> | null {
  const provider = models.getProvider(providerId);
  if (!provider) return null;
  return provider.getModels().map((m) => {
    const efforts = m.thinkingLevelMap
      ? Object.entries(m.thinkingLevelMap)
          .filter(([, mapped]) => mapped !== null && mapped !== undefined)
          .map(([level]) => (level === "off" ? "none" : level))
      : m.reasoning
        ? ["low", "medium", "high"]
        : [];
    return {
      id: m.id,
      name: m.name || m.id,
      context_length: m.contextWindow,
      max_output_tokens: m.maxTokens,
      supports_images: Array.isArray(m.input) ? m.input.includes("image") : false,
      supports_reasoning: Boolean(m.reasoning),
      reasoning_efforts: efforts,
      cost: m.cost,
    };
  });
}
