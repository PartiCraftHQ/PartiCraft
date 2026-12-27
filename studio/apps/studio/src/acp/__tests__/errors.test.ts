import { describe, expect, it } from 'vitest';
import { RequestError } from '@agentclientprotocol/sdk';
import {
  formatAcpError,
  normalizeAcpError,
  parseAcpCreditsExhaustedError,
  sanitizeClientErrorText,
} from '../errors';

describe('formatAcpError', () => {
  it('explains how to recover from a bare authentication sentinel error', () => {
    expect(formatAcpError(RequestError.authRequired())).toBe(
      '请先配置模型服务商或完成登录后重试。'
    );
  });

  it('routes chatgpt_codex OAuth 403 subscription_not_eligible to browser OAuth guidance', () => {
    const formatted = formatAcpError({
      code: -32000,
      message: 'ChatGPT model endpoint returned HTTP 403',
      data: {
        statusCode: 403,
        reason: 'subscription_not_eligible',
        errorCode: 'subscription_sharing_user_not_eligible',
        providerId: 'chatgpt_codex',
        transport: 'oauth',
        detail: 'This ChatGPT account cannot share subscription quota via third-party OAuth.',
        cliBridgeAvailable: true,
      },
    });
    expect(formatted).toContain('第三方 OAuth 订阅共享资格');
    expect(formatted).toContain('subscription_sharing_user_not_eligible');
    expect(formatted).toContain('具有授权资格的 ChatGPT 账号');
    expect(formatted).not.toContain('Codex CLI');
    expect(formatted).toContain('This ChatGPT account cannot share subscription quota');
    expect(formatted).not.toContain('请检查设置中的 API Key');
  });

  it('keeps workspace access errors distinct from missing credentials', () => {
    const formatted = formatAcpError(new RequestError(-32000, 'Authentication required', {
      reason: '3p_login_workspace_scope_denied',
      detail: 'Workspace rejected the OAuth client. request_id: fake-request-123',
    }));
    expect(formatted).toContain('工作区管理员或应用所有者');
    expect(formatted).toContain('3p_login_workspace_scope_denied');
    expect(formatted).toContain('fake-request-123');
    expect(formatted).not.toContain('API Key');
  });

  it('handles codex_cli cli_not_logged_in and cli_unavailable with browser sign-in guidance', () => {
    const notLoggedIn = formatAcpError({
      code: -32000,
      message: 'Codex CLI not signed in',
      data: {
        reason: 'cli_not_logged_in',
        providerId: 'chatgpt_codex',
        transport: 'codex_cli',
        detail: 'Not logged in',
      },
    });
    expect(notLoggedIn).toContain('通过浏览器登录 ChatGPT');
    expect(notLoggedIn).not.toContain('codex login');
    expect(notLoggedIn).not.toContain('API Key');

    const unavailable = formatAcpError({
      code: -32000,
      message: 'codex binary missing',
      data: {
        reason: 'cli_unavailable',
        providerId: 'chatgpt_codex',
        transport: 'codex_cli',
      },
    });
    expect(unavailable).toContain('通过浏览器登录 ChatGPT');
    expect(unavailable).not.toContain('codex login');
  });

  it('preserves sanitized detail and errorCode on traditional api_key HTTP 401/403', () => {
    const formatted = formatAcpError({
      code: -32000,
      message: 'Model endpoint returned HTTP 401',
      data: {
        statusCode: 401,
        reason: 'auth_failed',
        errorCode: 'invalid_api_key',
        providerId: 'openai',
        transport: 'api_key',
        detail: 'Incorrect API key provided for organization org_123.',
      },
    });
    expect(formatted).toContain('HTTP 401');
    expect(formatted).toContain('API Key');
    expect(formatted).toContain('invalid_api_key');
    expect(formatted).toContain('Incorrect API key provided for organization org_123.');
  });

  it('does not swallow specific Chinese or diagnostic messages on AUTH_REQUIRED_CODE (-32000)', () => {
    const chineseDiag = new RequestError(
      -32000,
      'ChatGPT 浏览器授权已过期（token expired），请重新授权。'
    );
    expect(formatAcpError(chineseDiag)).toBe(
      'ChatGPT 浏览器授权已过期（token expired），请重新授权。'
    );

    const englishDiag = new RequestError(
      -32000,
      'OAuth login rejected: region blocked for this account.'
    );
    expect(formatAcpError(englishDiag)).toBe(
      'OAuth login rejected: region blocked for this account.'
    );
  });

  it('preserves structured data across normalizeAcpError into formatAcpError', () => {
    const normalized = normalizeAcpError(
      {
        error: {
          code: -32000,
          message: 'Forbidden',
          data: {
            statusCode: 403,
            reason: 'subscription_not_eligible',
            errorCode: 'subscription_sharing_user_not_eligible',
            providerId: 'chatgpt_codex',
            transport: 'oauth',
            cliBridgeAvailable: true,
          },
        },
      },
      'fallback'
    );
    const formatted = formatAcpError(normalized);
    expect(formatted).toContain('具有授权资格的 ChatGPT 账号');
    expect(formatted).not.toContain('Codex CLI');
    expect(formatted).toContain('subscription_sharing_user_not_eligible');
  });

  it('strips unexpected Python tracebacks and source paths while preserving fault codes and clean prefixes', () => {
    const rawTraceback = [
      'Traceback (most recent call last):',
      '  File "C:\\workspace\\engine\\module_a.py", line 764, in _project',
      '    disp = seg.displacement',
      "AttributeError: 'RigidMotionSegment' object has no attribute 'displacement' (PC-ERR-A1B2C3D4E5)",
    ].join('\n');

    const sanitized = formatAcpError(new Error(rawTraceback));
    expect(sanitized).toContain('PC-ERR-A1B2C3D4E5');
    expect(sanitized).not.toContain('Traceback');
    expect(sanitized).not.toContain('module_a.py');
    expect(sanitized).not.toContain('line 764');
    expect(sanitized).not.toContain('displacement');

    const withPrefix = [
      '求解器输入参数校验失败：缺少网格维度。',
      'Traceback (most recent call last):',
      '  File "C:\\app\\simhub\\service.py", line 88, in validate',
      '    raise ValueError("bad grid")',
      'ValueError: bad grid',
    ].join('\n');
    expect(sanitizeClientErrorText(withPrefix)).toBe('求解器输入参数校验失败：缺少网格维度。');
  });
});

describe('parseAcpCreditsExhaustedError', () => {
  it('parses structured ACP credits exhausted errors', () => {
    expect(
      parseAcpCreditsExhaustedError({
        code: -32603,
        message: 'Please add credits to your account, then resend your message to continue.',
        data: {
          reason: 'credits_exhausted',
          url: 'https://router.tetrate.ai/billing',
        },
      })
    ).toEqual({
      message: 'Please add credits to your account, then resend your message to continue.',
      url: 'https://router.tetrate.ai/billing',
    });
  });

  it('parses wrapped JSON-RPC errors', () => {
    expect(
      parseAcpCreditsExhaustedError({
        error: {
          code: -32603,
          message: 'Add credits to continue.',
          data: {
            reason: 'credits_exhausted',
          },
        },
      })
    ).toEqual({
      message: 'Add credits to continue.',
    });
  });

  it('ignores non-credits-exhausted errors', () => {
    expect(
      parseAcpCreditsExhaustedError({
        code: -32603,
        message: 'Something failed.',
        data: {
          reason: 'provider_error',
        },
      })
    ).toBeNull();
  });
});

describe('client diagnostics', () => {
  const credentials =
    ['Authorization: Bearer opaque', ['sk', 'test', 'private'].join('-'),
     ['AIza', 'Private_123'].join(''), '?key=visible&lang=zh "api_key":"raw" access_token=other'].join(' ');
  const stack = [
    'Invalid request',
    'Traceback (most recent call last):',
    '  File "/home/测试/目录 1/solver.py", line 9, in run',
    '    private_call()',
    'RuntimeError: StepRejected dt_min exhausted. ' + credentials + ' (PC-ERR-A12345)',
  ].join('\n');

  it.each([
    stack, new Error(stack), new RequestError(-32000, stack),
    { error: { code: -32602, message: 'Invalid request', data: { reason: 'custom', detail: stack } } },
    { code: -32602, message: 'Invalid request', data: { reason: stack, detail: credentials } },
    { code: -32602, message: 'Invalid request', data: { reason: stack } },
    { code: -32000, message: 'Model endpoint returned HTTP 401', data: stack },
    normalizeAcpError({ cause: { code: -32000, message: 'Forbidden', data: {
      reason: 'auth_failed', detail: stack, errorCode: ['sk', 'test', 'hidden'].join('-'),
    } } }, 'fallback'),
  ])('keeps the business rejection and short fault code through each error path', (input) => {
    const result = formatAcpError(input);
    expect(result).toContain('StepRejected dt_min exhausted');
    expect(result).toContain('PC-ERR-A12345');
    expect(result).not.toMatch(/opaque|sk-test|AIza|visible|raw|other|Traceback|目录 1|private_call/);
    expect(sanitizeClientErrorText(result)).toBe(result);
  });

  it('redacts quoted keys without damaging a task ID or losing a forwarded fault code', () => {
    const text = formatAcpError({
      code: -32000, message: 'Failed (PC-ERR-AB1234)',
      data: 'task-17 密钥：本地值 "password": "private phrase" x-goog-api-key=private',
    });
    expect(text).toContain('task-17');
    expect(text).toContain('PC-ERR-AB1234');
    expect(text).not.toMatch(/本地值|private|phrase/);
    expect(sanitizeClientErrorText(text)).toBe(text);
  });

  it('also cleans stack-free SDK text, URL keys, credit errors and JS frames', () => {
    const text = sanitizeClientErrorText(credentials + ' /home/someone/a path/test.py');
    expect(text).not.toMatch(/opaque|sk-test|AIza|visible|raw|other|someone|test.py/);
    expect(text).toContain('&lang=zh');
    expect(sanitizeClientErrorText(text)).toBe(text);
    expect(sanitizeClientErrorText('Forbidden\n    at fn (file:///secret.js:4:2)')).toBe('Forbidden');
    expect(parseAcpCreditsExhaustedError({ message: 'HTTP 402 ' + credentials, data: {
      reason: 'credits_exhausted', url: 'https://billing.test/?key=visible',
    } })).toMatchObject({ url: 'https://billing.test/?key=[redacted]' });
  });
});
