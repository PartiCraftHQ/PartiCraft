import {
  client,
  methods,
  type Client,
  type ClientConnection,
  type Stream,
} from '@agentclientprotocol/sdk';
import {
  PARTICRAFT_EXT_AGENT_REQUESTS,
  PARTICRAFT_EXT_NOTIFICATIONS,
  PartiCraftExtClient,
  type PartiCraftSessionNotification_unstable,
  type ProviderDeviceCodeNotification_unstable,
  type RecipeParamsResponse_unstable,
  type RequestRecipeParams_unstable,
  zPartiCraftSessionNotification_unstable,
  zProviderDeviceCodeNotification_unstable,
  zRequestRecipeParams_unstable,
} from '@tianix/agent-client';

const [particraftSessionUpdate, providerDeviceCode] = PARTICRAFT_EXT_NOTIFICATIONS;
const [particraftRecipeParamsRequest] = PARTICRAFT_EXT_AGENT_REQUESTS;

export type PartiCraftAcpCallbacks = Required<
  Pick<Client, 'requestPermission' | 'sessionUpdate' | 'createElicitation'>
> & {
  unstable_sessionRecipeRequestParams: (
    request: RequestRecipeParams_unstable
  ) => Promise<RecipeParamsResponse_unstable>;
  unstable_sessionUpdate: (notification: PartiCraftSessionNotification_unstable) => Promise<void>;
  unstable_providerDeviceCode: (
    notification: ProviderDeviceCodeNotification_unstable
  ) => Promise<void>;
};

export type PartiCraftAcpClient = {
  connection: ClientConnection;
  particraft: PartiCraftExtClient;
};

export function connectPartiCraftAcpClient(
  stream: Stream,
  callbacks: PartiCraftAcpCallbacks
): PartiCraftAcpClient {
  const app = client({ name: 'particraft' })
    .onRequest(methods.client.session.requestPermission, (context) =>
      callbacks.requestPermission(context.params)
    )
    .onNotification(methods.client.session.update, (context) =>
      callbacks.sessionUpdate(context.params)
    )
    .onRequest(methods.client.elicitation.create, (context) =>
      callbacks.createElicitation(context.params)
    )
    .onRequest(particraftRecipeParamsRequest.method, zRequestRecipeParams_unstable, (context) =>
      callbacks.unstable_sessionRecipeRequestParams(context.params)
    )
    .onNotification(particraftSessionUpdate.method, zPartiCraftSessionNotification_unstable, (context) =>
      callbacks.unstable_sessionUpdate(context.params)
    )
    .onNotification(
      providerDeviceCode.method,
      zProviderDeviceCodeNotification_unstable,
      (context) => callbacks.unstable_providerDeviceCode(context.params)
    );

  const connection = app.connect(stream);
  const particraft = new PartiCraftExtClient(connection.agent);

  return { connection, particraft };
}
