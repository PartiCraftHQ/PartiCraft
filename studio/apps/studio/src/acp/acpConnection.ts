import { evidenceConnection } from './evidence';
import { DEFAULT_PARTICRAFT_MCP_HOST_CAPABILITIES } from '@tianix/agent-client';
import { methods, PROTOCOL_VERSION, type InitializeResponse, type Stream } from '@agentclientprotocol/sdk';
import { createWebSocketStream } from '@agentclientprotocol/sdk/experimental/ws-client';
import packageJson from '../../package.json';
import { AGENT_SERVE_EXITED_USER_MESSAGE } from '../agentServeLeaseRegistry';
import {
  handleAcpPartiCraftSessionNotification,
  handleAcpProviderDeviceCodeNotification,
  handleAcpSessionNotification,
} from './chatNotifications';
import { requestAcpElicitation } from './elicitationRequests';
import {
  connectPartiCraftAcpClient,
  type PartiCraftAcpCallbacks,
  type PartiCraftAcpClient,
} from './agentAcpClient';
import { requestAcpPermission } from './permissionRequests';
import { requestAcpRecipeParams } from './recipeParamRequests';

type AcpConnection = {
  client: PartiCraftAcpClient;
  initializeResponse: InitializeResponse;
};

type AcpRecoveryListener = (recovering: boolean) => void;

const ACP_INITIALIZE_TIMEOUT_MS = 10_000;
const ACP_RECONNECT_BASE_DELAY_MS = 500;
const ACP_RECONNECT_MAX_DELAY_MS = 30_000;
const ACP_V1_PROTOCOL_VERSION: 1 = PROTOCOL_VERSION;

let currentConnection: AcpConnection | null = null;
let pendingConnection: Promise<AcpConnection> | null = null;
let connectionGeneration = 0;
let recovering = false;
const recoveryListeners = new Set<AcpRecoveryListener>();

export async function getAcpClient(): Promise<PartiCraftAcpClient> {
  return (await getConnection()).client;
}

export async function getAcpInitializeResponse(): Promise<InitializeResponse> {
  return (await getConnection()).initializeResponse;
}

export function reconnectAcpAfterSystemResume(): void {
  recoverConnection(true);
}

export function isAcpRecovering(): boolean {
  return recovering;
}

export function subscribeToAcpRecovery(listener: AcpRecoveryListener): () => void {
  recoveryListeners.add(listener);
  return () => {
    recoveryListeners.delete(listener);
  };
}

function setRecovering(nextRecovering: boolean): void {
  if (recovering === nextRecovering) {
    return;
  }

  recovering = nextRecovering;
  for (const listener of recoveryListeners) {
    listener(recovering);
  }
}

function recoverConnection(immediate: boolean): void {
  if (!currentConnection && !pendingConnection) {
    return;
  }

  setRecovering(true);
  const previousConnection = currentConnection;
  connectionGeneration += 1;
  evidenceConnection(undefined, { preserveVisible: true });
  currentConnection = null;
  pendingConnection = null;
  previousConnection?.client.connection.close();

  const generation = connectionGeneration;
  const recoveryAttempt = immediate
    ? openConnection(generation).catch((error) => {
        if (generation !== connectionGeneration || isAgentServeExitedError(error)) {
          throw error;
        }
        return retryWithBackoff(generation);
      })
    : retryWithBackoff(generation);
  pendingConnection = recoveryAttempt;
  void recoveryAttempt.then(
    () => {
      if (generation === connectionGeneration) {
        setRecovering(false);
      }
    },
    () => {
      if (pendingConnection === recoveryAttempt) {
        pendingConnection = null;
      }
      if (generation === connectionGeneration) {
        setRecovering(false);
      }
    }
  );
}

async function getConnection(): Promise<AcpConnection> {
  if (currentConnection) {
    return currentConnection;
  }

  if (!pendingConnection) {
    const generation = connectionGeneration;
    let connectionAttempt: Promise<AcpConnection>;
    connectionAttempt = openConnection(generation).catch((error) => {
      if (pendingConnection === connectionAttempt) {
        pendingConnection = null;
      }
      throw error;
    });
    pendingConnection = connectionAttempt;
  }

  return pendingConnection;
}

async function openConnection(generation: number): Promise<AcpConnection> {
  const wsUrl = await window.electron.getAcpUrl();
  if (!wsUrl) {
    throw new Error('ACP URL is not available');
  }

  // Electron treats an explicitly passed undefined protocol as a subprotocol.
  const transport = createWebSocketStream(wsUrl, { protocols: [] });
  const independent = window.appConfig?.get('PARTICRAFT_INDEPENDENT_AGENT') === true;
  const stream = independent ? translateDesktopExtensions(transport) : transport;
  const client = connectPartiCraftAcpClient(stream, createClientCallbacks());

  try {
    const initializeResponse = await withTimeout(
      client.connection.agent.request(methods.agent.initialize, {
        protocolVersion: ACP_V1_PROTOCOL_VERSION,
        ...(independent
          ? {}
          : {
              _meta: {
                'particraft/useLoginShellPath': true,
              },
            }),
        clientCapabilities: {
          elicitation: { form: {} },
          ...(independent
            ? {}
            : {
                _meta: {
                  particraft: {
                    mcpHostCapabilities: DEFAULT_PARTICRAFT_MCP_HOST_CAPABILITIES,
                    customNotifications: true,
                    recipeParameterRequests: true,
                  },
                },
              }),
        },
        clientInfo: {
          name: packageJson.name,
          version: packageJson.version,
        },
      }),
      ACP_INITIALIZE_TIMEOUT_MS,
      `ACP initialize timed out after ${ACP_INITIALIZE_TIMEOUT_MS}ms`
    );

    if (generation !== connectionGeneration) {
      throw new Error('ACP connection attempt is no longer current');
    }

    const connection = { client, initializeResponse };
    currentConnection = connection;
    if (independent) evidenceConnection(client, { preserveVisible: true });
    const handleClose = () => {
      if (currentConnection === connection) {
        recoverConnection(false);
      }
    };
    connection.client.connection.closed.then(handleClose, handleClose);
    return connection;
  } catch (error) {
    client.connection.close(error);
    throw error;
  }
}

function translateDesktopExtensions(transport: Stream): Stream {
  const outgoing = transport.writable.getWriter();
  return {
    readable: transport.readable,
    writable: new WritableStream({
      write: (message) => {
        if (!('method' in message) || !message.method.startsWith('_particraft/unstable/')) {
          return outgoing.write(message);
        }
        const method = message.method.replace('_particraft/unstable/', '_particraft/');
        return outgoing.write({
          ...message,
          method,
        });
      },
      close: () => outgoing.close(),
      abort: (reason) => outgoing.abort(reason),
    }),
  };
}

async function retryWithBackoff(generation: number): Promise<AcpConnection> {
  for (let attempt = 0; generation === connectionGeneration; attempt += 1) {
    const maximumDelay = Math.min(
      ACP_RECONNECT_MAX_DELAY_MS,
      ACP_RECONNECT_BASE_DELAY_MS * 2 ** attempt
    );
    await delay(Math.floor(Math.random() * maximumDelay));

    if (generation !== connectionGeneration) {
      break;
    }

    try {
      return await openConnection(generation);
    } catch (error) {
      if (generation !== connectionGeneration || isAgentServeExitedError(error)) {
        throw error;
      }
    }
  }

  throw new Error('ACP connection attempt is no longer current');
}

function isAgentServeExitedError(error: unknown): boolean {
  return error instanceof Error && error.message.includes(AGENT_SERVE_EXITED_USER_MESSAGE);
}

function delay(delayMs: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, delayMs));
}

function createClientCallbacks(): PartiCraftAcpCallbacks {
  return {
    requestPermission: requestAcpPermission,
    createElicitation: requestAcpElicitation,
    unstable_sessionRecipeRequestParams: requestAcpRecipeParams,
    sessionUpdate: handleAcpSessionNotification,
    unstable_sessionUpdate: handleAcpPartiCraftSessionNotification,
    unstable_providerDeviceCode: handleAcpProviderDeviceCodeNotification,
  };
}

async function withTimeout<T>(promise: Promise<T>, timeoutMs: number, message: string): Promise<T> {
  let timeoutId: ReturnType<typeof setTimeout> | null = null;
  const timeout = new Promise<T>((_, reject) => {
    timeoutId = setTimeout(() => reject(new Error(message)), timeoutMs);
  });

  try {
    return await Promise.race([promise, timeout]);
  } finally {
    if (timeoutId !== null) {
      clearTimeout(timeoutId);
    }
  }
}
