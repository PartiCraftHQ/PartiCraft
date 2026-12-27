# @tianix/agent-client

TypeScript client library for communicating with PartiCraft Agent over an existing
Agent Client Protocol (ACP) transport.

This package provides:

- TypeScript types and Zod validators for PartiCraft ACP extension methods
- `PartiCraftExtClient` for calling PartiCraft extension methods (`_particraft/unstable/...`)
- Client capability definitions and MCP Apps helpers

It does not install, resolve, or start the PartiCraft Agent runtime. Applications own
the transport and process lifecycle.

## Installation

```bash
pnpm add @tianix/agent-client @agentclientprotocol/sdk
```

## Usage

Compose the PartiCraft extension client with the standard ACP SDK:

```typescript
import {
  client as createAcpClient,
  methods,
  PROTOCOL_VERSION,
  type Stream,
} from "@agentclientprotocol/sdk";
import { PartiCraftExtClient } from "@tianix/agent-client";

async function connectToPartiCraft(stream: Stream) {
  const app = createAcpClient({ name: "my-product" });
  const connection = app.connect(stream);
  const particraft = new PartiCraftExtClient(connection.agent);

  await connection.agent.request(methods.agent.initialize, {
    protocolVersion: PROTOCOL_VERSION,
    clientInfo: {
      name: "my-product",
      version: "1.0.0",
    },
    clientCapabilities: {},
  });

  return { connection, particraft };
}
```

The application creates and owns the `stream`, including its connection and
process lifecycle. Call `connection.close()` when the application no longer
needs the connection.

## Development

From `packages/agent-client`:

```bash
pnpm run build
```

The generated TypeScript types come from `contracts/agent/acp-schema.json` and `contracts/agent/acp-meta.json`.
