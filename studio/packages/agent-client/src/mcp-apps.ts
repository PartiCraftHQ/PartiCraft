import { RESOURCE_MIME_TYPE } from "@modelcontextprotocol/ext-apps/app-bridge";
import type {
  McpUiAppResourceConfig,
  McpUiAppToolConfig,
} from "@modelcontextprotocol/ext-apps/server";
import type {
  BlobResourceContents,
  ReadResourceResult,
  TextResourceContents,
  Tool,
} from "@modelcontextprotocol/sdk/types.js";

export const PARTICRAFT_MCP_UI_EXTENSION_ID = "io.modelcontextprotocol/ui" as const;

export interface PartiCraftMcpUiExtensionSettings {
  mimeTypes: string[];
}

export interface PartiCraftMcpHostCapabilities {
  extensions: Record<string, PartiCraftMcpUiExtensionSettings>;
}

export type PartiCraftToolUiMetadata = Extract<
  McpUiAppToolConfig["_meta"],
  { ui: unknown }
>["ui"];

export type PartiCraftToolMetadata = NonNullable<Tool["_meta"]> & {
  ui?: PartiCraftToolUiMetadata;
  particraft_extension?: string;
};

export type PartiCraftSessionTool = Tool & {
  meta?: PartiCraftToolMetadata;
  _meta?: PartiCraftToolMetadata;
};

export type PartiCraftTextResourceContents = TextResourceContents;

export type PartiCraftBlobResourceContents = BlobResourceContents;

export type PartiCraftResourceContents = TextResourceContents | BlobResourceContents;

export type PartiCraftReadResourceResult = ReadResourceResult;

export type PartiCraftResourceMetadata = NonNullable<
  Extract<NonNullable<McpUiAppResourceConfig["_meta"]>, { ui?: unknown }>["ui"]
>;

export interface PartiCraftMcpAppToolPayload {
  toolName: string;
  extensionName: string;
  resourceUri: string;
  toolMeta?: PartiCraftToolMetadata;
  resourceResult?: PartiCraftReadResourceResult | null;
  readError?: string;
}

export interface PartiCraftToolCallUpdateMeta {
  particraft?: {
    mcpApp?: PartiCraftMcpAppToolPayload;
    [key: string]: unknown;
  };
  [key: string]: unknown;
}

export const DEFAULT_PARTICRAFT_MCP_HOST_CAPABILITIES: PartiCraftMcpHostCapabilities = {
  extensions: {
    [PARTICRAFT_MCP_UI_EXTENSION_ID]: {
      mimeTypes: [RESOURCE_MIME_TYPE],
    },
  },
};
