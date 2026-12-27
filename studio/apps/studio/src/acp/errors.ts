import { RequestError } from '@agentclientprotocol/sdk';
import { errorMessage } from '../utils/conversionUtils';

export interface AcpCreditsExhaustedError {
  message: string;
  url?: string;
}

export interface AcpStructuredErrorData {
  statusCode?: number;
  reason?: string;
  errorCode?: string;
  providerId?: string;
  transport?: string;
  detail?: string;
  url?: string;
}

const CREDITS_EXHAUSTED_REASON = 'credits_exhausted';
const AUTH_REQUIRED_CODE = -32000;

// Kept in sync with the ACP server recipe_params_cancelled error reason.
const RECIPE_PARAMS_CANCELLED_REASON = 'recipe_params_cancelled';

export const RECIPE_PARAMETER_SCOPES_UNSUPPORTED_MESSAGE =
  'The connected PartiCraft server does not support securely scoped deeplink recipe parameters. Update the server and try again.';

export class RecipeParameterScopesUnsupportedError extends Error {
  constructor() {
    super(RECIPE_PARAMETER_SCOPES_UNSUPPORTED_MESSAGE);
    this.name = 'RecipeParameterScopesUnsupportedError';
  }
}

export function isRecipeParameterScopesUnsupported(
  error: unknown
): error is RecipeParameterScopesUnsupportedError {
  return error instanceof RecipeParameterScopesUnsupportedError;
}

export class RecipeDeclinedError extends Error {
  constructor() {
    super('Recipe was not trusted by the user');
    this.name = 'RecipeDeclinedError';
  }
}

export function isRecipeDeclined(error: unknown): error is RecipeDeclinedError {
  return error instanceof RecipeDeclinedError;
}

export function isRecipeParamsCancelled(error: unknown): boolean {
  return asAcpJsonRpcError(error)?.data?.reason === RECIPE_PARAMS_CANCELLED_REASON;
}

const CREDITS_EXHAUSTED_TEXT_RE =
  /HTTP\s*402|insufficient[\s_-]*(?:balance|quota|credits?|funds?)|quota[\s_-]*exceeded|out of credits|credit balance|余额不足|额度不足/i;

const GENERIC_AUTH_SENTINEL_RE =
  /^(?:authentication required|auth(?:entication)?_required|unauthorized|unauthenticated)\.?$/i;

const STACK_START =
  /Traceback \(most recent call last\):|File\s+["'][^"'\r\n]+["'],\s*line\s+\d+|(?:^|[\r\n])\s*at\s+.*:\d+:\d+/i;
const FAULT_CODE_RE = /\bPC-ERR-[A-F0-9]{6,16}\b/i;
const INTERNAL_LEAK_RE =
  /(?:coupled_solver|mpmgpu|simhub|agent_interface|particraft_|tianix_|site-packages|[\\/][^\\/\s]+\.(?:py|pyx|pyd)|\b[ME]::[a-f0-9]{6,12}\b)/i;

function redactCredentials(text: string): string {
  return text
    .replace(/\b(Bearer\s+)(?:\[redacted\]|[^\s"',;<>，。]+)/gi, '$1[redacted]')
    .replace(
      /((?<![a-z0-9])(?:(?:x-(?:goog-)?)?api[ _-]?key|key|(?:access[_-]?|refresh[_-]?|id[_-]?)?token|authorization|password|(?:client[_-]?)?secret|code_verifier|signature|密钥)["']?\s*[:=：]\s*(?:Bearer\s+|Basic\s+)?)(?:"[^"\r\n]*"|'[^'\r\n]*'|\[redacted\]|["']?[^\s"'&,;<>#，。}]+)/gi,
      '$1[redacted]'
    )
    .replace(/(?<![a-zA-Z0-9])(?:sk-[\w-]+|AIza[\w-]+)/g, '[redacted]')
    .replace(/(?:[a-z]:[\\/]Users|\/(?:home|Users))[\\/][^"'\r\n]*?(?:\.(?:py[dx]?|exe)\b|(?=\s+(?:Bearer\b|PC-ERR-)|["'\r\n]|$))/gi, '[local path]');
}

/** Clean before formatting, including SDK text that has already lost its traceback header. */
export function sanitizeClientErrorText(text: string): string {
  const faultCode = FAULT_CODE_RE.exec(text)?.[0]?.toUpperCase();
  const stack = STACK_START.exec(text);
  const prefix = redactCredentials(stack ? text.slice(0, stack.index) : text);
  let summary = prefix;
  if (stack) {
    const lines = prefix.split(/\r?\n/).map((line) => line.trim())
      .filter((line) => line && !INTERNAL_LEAK_RE.test(line));
    // Only recover a domain rejection from an exception line, never arbitrary source or locals.
    const rejection = /^(?:[\w.]+(?:Error|Exception):\s*)?(?:Invalid request[:：]?\s*)?((?:StepRejected\b|STEP_REJECTED\b|拒步)[^\r\n]*)/im
      .exec(text.slice(stack.index))?.[1];
    if (rejection) {
      const reason = redactCredentials(rejection);
      if (!INTERNAL_LEAK_RE.test(reason) && !lines.includes(reason)) lines.push(reason);
    }
    summary = lines.join('\n') || '内部服务执行异常。';
  }
  return faultCode && !summary.toUpperCase().includes(faultCode)
    ? `${summary} (${faultCode})`
    : summary;
}

function formatCreditsMessage(raw: string): string {
  const trimmed = sanitizeClientErrorText(raw).trim();
  if (!trimmed) {
    return '当前模型 API 账户余额或额度不足，请前往服务商充值或切换其他模型 / API Key 后重试。';
  }
  if (/^Model endpoint returned HTTP 402/i.test(trimmed) || /insufficient balance/i.test(trimmed)) {
    return `当前模型 API 账户余额不足（HTTP 402），请前往模型服务商充值，或在设置中切换其他模型 / API Key 后重试。\n原始返回：${trimmed}`;
  }
  return trimmed;
}

export function parseAcpCreditsExhaustedError(error: unknown): AcpCreditsExhaustedError | null {
  const jsonRpcError = asAcpJsonRpcError(error);
  if (jsonRpcError?.data?.reason === CREDITS_EXHAUSTED_REASON) {
    const url = readString(jsonRpcError.data, 'url');
    const detail =
      typeof jsonRpcError.data.detail === 'string' && jsonRpcError.data.detail.trim()
        ? jsonRpcError.data.detail.trim()
        : jsonRpcError.message;
    return {
      message: formatCreditsMessage(detail),
      ...(url ? { url } : {}),
    };
  }

  const rawMsg = errorMessage(error, '').trim();
  if (rawMsg && CREDITS_EXHAUSTED_TEXT_RE.test(rawMsg)) {
    return {
      message: formatCreditsMessage(rawMsg),
    };
  }

  return null;
}

function readString(record: Record<string, unknown>, key: string): string | undefined {
  const value = record[key];
  return typeof value === 'string' && value.trim() ? sanitizeClientErrorText(value.trim()) : undefined;
}

function readNumber(record: Record<string, unknown>, key: string): number | undefined {
  const value = record[key];
  return typeof value === 'number' && Number.isFinite(value) ? value : undefined;
}

function parseStructuredData(data: Record<string, unknown>): AcpStructuredErrorData {
  return {
    statusCode: readNumber(data, 'statusCode'),
    reason: readString(data, 'reason'),
    errorCode: readString(data, 'errorCode'),
    providerId: readString(data, 'providerId'),
    transport: readString(data, 'transport'),
    detail: readString(data, 'detail'),
    url: readString(data, 'url'),
  };
}

function appendStructuredDetail(
  headline: string,
  detail?: string,
  errorCode?: string
): string {
  const lines = [headline];
  const metaParts: string[] = [];
  if (errorCode && !headline.includes(errorCode)) {
    metaParts.push(`错误码：${errorCode}`);
  }
  if (detail) {
    if (metaParts.length > 0 && !detail.includes(errorCode ?? '')) {
      lines.push(`${metaParts.join('，')}`);
    }
    lines.push(`详细信息：${detail}`);
  } else if (metaParts.length > 0) {
    lines.push(metaParts.join('，'));
  }
  return lines.join('\n');
}

const WORKSPACE_SCOPE_DENIED = '3p_login_workspace_scope_denied';
const WORKSPACE_REQUEST_ID = /\brequest[_ ]id\s*:\s*([a-z0-9_-]{1,128})(?![a-z0-9_-])/i;

export function chatGptWorkspaceScopeDenied(error: unknown) {
  const rpc = asAcpJsonRpcError(error);
  const data = rpc?.data ?? {};
  const diagnostic = acpErrorMessage(error) ?? errorMessage(error, '');
  if (
    data.errorCode !== WORKSPACE_SCOPE_DENIED &&
    data.reason !== WORKSPACE_SCOPE_DENIED &&
    !diagnostic.toLowerCase().includes(WORKSPACE_SCOPE_DENIED)
  ) return null;

  const rawRequestId = readString(data, 'requestId') ?? readString(data, 'request_id');
  const requestId = rawRequestId && /^[a-z0-9_-]{1,128}$/i.test(rawRequestId)
    ? rawRequestId
    : WORKSPACE_REQUEST_ID.exec(diagnostic)?.[1];
  return { errorCode: WORKSPACE_SCOPE_DENIED, requestId };
}

function formatSubscriptionNotEligible(errorCode?: string, detail?: string): string {
  const codeLabel = errorCode ?? 'subscription_sharing_user_not_eligible';
  return appendStructuredDetail(
    `OpenAI 限制了当前 ChatGPT 账号的第三方 OAuth 订阅共享资格（${codeLabel}）。请使用具有授权资格的 ChatGPT 账号或切换其他模型服务商。`,
    detail,
    codeLabel
  );
}

function formatStructuredAcpError(
  structured: AcpStructuredErrorData,
  fallbackMessage: string
): string | null {
  const {
    statusCode,
    reason,
    errorCode,
    providerId,
    transport,
    detail,
  } = structured;
  const rawEffectiveDetail =
    detail ?? (fallbackMessage && !GENERIC_AUTH_SENTINEL_RE.test(fallbackMessage) ? fallbackMessage : undefined);
  const effectiveDetail = rawEffectiveDetail ? sanitizeClientErrorText(rawEffectiveDetail) : undefined;
  const statusTag = statusCode ? `（HTTP ${statusCode}）` : '';

  const isSubscriptionNotEligible =
    reason === 'subscription_not_eligible' ||
    errorCode === 'subscription_sharing_user_not_eligible' ||
    /subscription_sharing_user_not_eligible/i.test(effectiveDetail ?? '');

  if (isSubscriptionNotEligible) {
    return formatSubscriptionNotEligible(errorCode, effectiveDetail);
  }

  if (transport === 'codex_cli' || reason === 'cli_not_logged_in' || reason === 'cli_unavailable') {
    return appendStructuredDetail('请在模型设置中通过浏览器登录 ChatGPT。', undefined, errorCode);
  }

  if (reason === 'credits_exhausted') {
    return formatCreditsMessage(effectiveDetail ?? fallbackMessage);
  }

  if (reason === 'rate_limited') {
    return appendStructuredDetail(
      `模型接口请求过于频繁或触发限流${statusTag}，请稍后重试。`,
      effectiveDetail,
      errorCode
    );
  }

  if (reason === 'region_blocked') {
    return appendStructuredDetail(
      `当前地区或网络出口受模型服务商限制${statusTag}，请检查网络出口或切换其他模型服务商。`,
      effectiveDetail,
      errorCode
    );
  }

  if (reason === 'model_not_allowed') {
    return appendStructuredDetail(
      `当前账户无权访问所选模型或模型不可用${statusTag}，请更换模型或检查服务商权限。`,
      effectiveDetail,
      errorCode
    );
  }

  if (reason === 'bad_request') {
    return appendStructuredDetail(
      `模型请求参数被服务端拒绝${statusTag}。`,
      effectiveDetail,
      errorCode
    );
  }

  if (reason === 'auth_failed') {
    if (transport === 'oauth' || providerId === 'chatgpt_codex') {
      return appendStructuredDetail(
        `ChatGPT / OAuth 登录态已失效或无权限${statusTag}，请在模型设置中重新授权。`,
        effectiveDetail,
        errorCode
      );
    }
    return appendStructuredDetail(
      `模型服务商鉴权失败${statusTag}，请检查 API Key、账户权限或地区/模型限制。`,
      effectiveDetail,
      errorCode
    );
  }

  if (statusCode === 401 || statusCode === 403) {
    if (transport === 'oauth' || providerId === 'chatgpt_codex') {
      return appendStructuredDetail(
        `ChatGPT / OAuth 订阅接口拒绝访问${statusTag}，请在模型设置中重新授权。`,
        effectiveDetail,
        errorCode
      );
    }
    return appendStructuredDetail(
      `模型服务商鉴权失败${statusTag}，请检查 API Key、账户权限或地区/模型限制。`,
      effectiveDetail,
      errorCode
    );
  }

  if (detail && reason) {
    const headline = fallbackMessage || detail;
    const extra = detail === headline ? [] : [detail];
    if ((/StepRejected|STEP_REJECTED|拒步/i.test(reason) || FAULT_CODE_RE.test(reason)) &&
        !headline.includes(reason) && !detail.includes(reason)) {
      extra.unshift(reason);
    }
    return appendStructuredDetail(headline, extra.join('\n'), errorCode);
  }

  return null;
}

export function formatAcpError(error: unknown): string {
  const denied = chatGptWorkspaceScopeDenied(error);
  if (denied) {
    return [
      'OpenAI 拒绝了工作区访问。请取消尚未完成的登录，然后使用有权限的 ChatGPT 账号和工作区重试。仍被拒绝时，请向工作区管理员或应用所有者申请访问权限。',
      denied.errorCode,
      denied.requestId && `请求 ID ${denied.requestId}`,
    ].filter(Boolean).join('\n');
  }
  const jsonRpc = asAcpJsonRpcError(error);
  if (jsonRpc) {
    const formatted = formatStructuredAcpError(parseStructuredData(jsonRpc.data), jsonRpc.message.trim());
    if (formatted) {
      return formatted;
    }
  }

  if (jsonRpc?.code === -32602 && !readString(jsonRpc.data, 'detail')) {
    const reason = readString(jsonRpc.data, 'reason');
    if (reason) return appendStructuredDetail(jsonRpc.message || 'Invalid request', reason);
  }

  const errorCode =
    error instanceof RequestError
      ? error.code
      : isRecord(error) && typeof error.code === 'number'
        ? error.code
        : isRecord(error) && isRecord(error.error) && typeof error.error.code === 'number'
          ? error.error.code
          : undefined;

  if (errorCode === AUTH_REQUIRED_CODE) {
    const rawMsg = sanitizeClientErrorText(acpErrorMessage(error) ?? errorMessage(error, '')).trim();
    if (!rawMsg || GENERIC_AUTH_SENTINEL_RE.test(rawMsg)) {
      return '请先配置模型服务商或完成登录后重试。';
    }
    if (/subscription_sharing_user_not_eligible/i.test(rawMsg)) {
      return formatSubscriptionNotEligible('subscription_sharing_user_not_eligible', rawMsg);
    }
    // Preserve specific diagnostics (including Chinese text, HTTP codes and OAuth details).
    return rawMsg;
  }

  const raw = sanitizeClientErrorText(acpErrorMessage(error) ?? errorMessage(error)).trim();
  if (/subscription_sharing_user_not_eligible/i.test(raw)) {
    return formatSubscriptionNotEligible('subscription_sharing_user_not_eligible', raw);
  }
  if (/ChatGPT model endpoint returned HTTP 40[13]/i.test(raw)) {
    return `ChatGPT / OAuth 订阅接口拒绝访问，请在模型设置中重新授权。\n原始返回：${raw}`;
  }
  if (/Model endpoint returned HTTP 401/i.test(raw) || /Model endpoint returned HTTP 403/i.test(raw)) {
    return `模型服务商鉴权失败，请检查 API Key、账户权限或地区/模型限制。\n原始返回：${raw}`;
  }
  if (/Model endpoint returned HTTP 429/i.test(raw)) {
    return `模型接口请求过于频繁或触发限流（HTTP 429），请稍后重试。\n原始返回：${raw}`;
  }
  if (/Model request timed out/i.test(raw)) {
    return '模型服务响应超时，请检查网络状况后重试。';
  }
  if (/Could not connect to the model endpoint/i.test(raw)) {
    return '无法连接到模型服务接口，请检查网络连接、Base URL 或代理设置。';
  }
  return sanitizeClientErrorText(raw);
}

interface AcpJsonRpcError {
  code?: number;
  message: string;
  data: Record<string, unknown>;
}

export function acpTurnStatus(error: unknown) {
  return asAcpJsonRpcError(error)?.data.turnStatus;
}

function asAcpJsonRpcError(error: unknown): AcpJsonRpcError | null {
  if (!isRecord(error)) {
    return null;
  }

  const candidate = isRecord(error.error)
    ? error.error
    : isRecord(error.cause) && isRecord(error.cause.data)
      ? error.cause
      : error;
  if (!isRecord(candidate.data)) {
    return null;
  }

  const message =
    typeof candidate.message === 'string'
      ? candidate.message
      : typeof error.message === 'string'
        ? error.message
        : '';

  return {
    ...(typeof candidate.code === 'number' ? { code: candidate.code } : {}),
    message: sanitizeClientErrorText(message),
    data: candidate.data,
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

export function acpErrorMessage(error: unknown): string | null {
  if (!isRecord(error)) {
    return null;
  }

  const candidate = isRecord(error.error) ? error.error : isRecord(error.cause) && isRecord(error.cause.data) ? error.cause : error;
  if (!isRecord(candidate)) {
    return null;
  }
  if (typeof candidate.data === 'string' && candidate.data.trim()) {
    const data = sanitizeClientErrorText(candidate.data);
    const code = typeof candidate.message === 'string' && FAULT_CODE_RE.exec(candidate.message)?.[0];
    return code && !data.includes(code) ? `${data} (${code})` : data;
  }
  if (isRecord(candidate.data)) {
    const detail = readString(candidate.data, 'detail');
    const message = readString(candidate, 'message') ?? '';
    if (message && detail && !message.includes(detail)) {
      return `${message} (${detail})`;
    }
    if (message) return message;
    if (detail) return detail;
  }
  return typeof candidate.message === 'string' && candidate.message.trim()
    ? sanitizeClientErrorText(candidate.message)
    : null;
}

export function normalizeAcpError(error: unknown, fallback: string): Error {
  const jsonRpc = asAcpJsonRpcError(error);
  const message = acpErrorMessage(error);
  if (message) {
    const normalized = new Error(message) as Error & {
      code?: number;
      data?: Record<string, unknown>;
    };
    if (jsonRpc) {
      normalized.data = Object.fromEntries(
        Object.entries(jsonRpc.data).map(([key, value]) => [
          key, typeof value === 'string' ? sanitizeClientErrorText(value) : value,
        ])
      );
      if (jsonRpc.code !== undefined) normalized.code = jsonRpc.code;
    }
    return normalized;
  }
  if (error instanceof Error) {
    return error;
  }
  return new Error(sanitizeClientErrorText(typeof error === 'string' ? error : fallback));
}
