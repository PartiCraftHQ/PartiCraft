import type { PartiCraftMcpHostCapabilities } from "./mcp-apps.js";

export interface PartiCraftClientCapabilitiesMeta {
  particraft?: {
    mcpHostCapabilities?: PartiCraftMcpHostCapabilities;
    customNotifications?: boolean;
  };
}
