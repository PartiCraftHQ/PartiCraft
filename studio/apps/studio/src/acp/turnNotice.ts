import { getLocale } from '../i18n';
import type { Message, SystemNotificationContent } from '../types/message';
import { isRecord } from './adapter/shared';
import type { AcpCreditsExhaustedError } from './errors';

const connectionError = /connection (?:closed|lost|reset)|disconnected|network ?error|failed to fetch|ECONNRESET|连接中断|无法连接到模型/i;

// Both history replay and the RPC rejection can carry the same terminal
// event. Use an identity derived from the run, never replay its tool calls.
export function turnNotice(raw: unknown, detail?: string, credits?: AcpCreditsExhaustedError | null) {
  if (
    !isRecord(raw) ||
    typeof raw.userMessageId !== 'string' ||
    !raw.userMessageId ||
    typeof raw.runId !== 'string' ||
    !raw.runId
  )
    return;
  const quota = credits || raw.reason === 'credits_exhausted';
  const cancelled = raw.state === 'cancelled';
  if (!cancelled && raw.state !== 'missing_reply' && raw.state !== 'failed') return;
  if (raw.hasFinalReply === true && !quota && !cancelled) return;
  const zh = getLocale().locale.startsWith('zh');
  const userMessageId = raw.userMessageId;
  let content: SystemNotificationContent;
  if (cancelled) {
    content = { notificationType: 'inlineMessage', msg: zh ? '本轮已取消。' : 'Turn cancelled.' };
  } else if (quota) {
    content = {
      notificationType: 'creditsExhausted', userMessageId,
      title: zh ? '额度不足' : 'Insufficient credits',
      msg: credits?.message || (zh ? '模型额度已用尽。' : 'Model quota exhausted.'),
      ...(credits?.url ? { data: { top_up_url: credits.url } } : {}),
    };
  } else {
    let title = zh ? '请求失败' : 'Request failed';
    let msg = zh ? '请检查网络连接后重试。' : 'Check your connection and try again.';
    const summary = detail?.split(/\r?\n/, 1)[0].trim();
    if (['stream_disconnected', 'stream_incomplete', 'stream_timeout', 'host_interrupted'].includes(String(raw.reason))
        || connectionError.test(summary ?? '')) {
      title = zh ? '连接已中断' : 'Connection lost';
      msg = zh ? '网络或服务连接断开，本轮回复未完成。' : 'The connection closed before the reply finished.';
    } else if (raw.state === 'missing_reply') {
      title = zh ? '回复意外中断' : 'Response interrupted';
      msg = (!raw.reason && summary) || (zh ? '未收到完整回复。' : 'The reply was incomplete.');
    } else if (summary && summary.length <= 160 && summary !== '[object Object]') {
      msg = summary;
    }
    if (raw.submissionState === 'not_submitted') msg += zh ? '计算任务尚未提交。' : ' No job was submitted.';
    if (raw.submissionState === 'unknown') msg += zh ? '计算任务提交状态未知。' : ' Job submission unconfirmed.';
    if (raw.submissionState === 'accepted') msg += zh ? '计算任务已提交。' : ' Job submitted.';
    content = { notificationType: 'turnError', title, userMessageId, msg };
  }
  const at = typeof raw.at === 'string' ? Date.parse(raw.at) : NaN;
  const message: Message = {
    id: 'turn-notice-' + raw.runId,
    role: 'assistant',
    created: Math.floor((Number.isFinite(at) ? at : Date.now()) / 1000),
    content: [{ type: 'systemNotification', ...content }],
    metadata: { userVisible: true, agentVisible: false },
  };
  return { userMessageId, message };
}
