import { expect, it } from 'vitest';
import { deriveJobReceipts, extractSessionJobLinks, receiptLink } from './jobReceipts';
import type { Message } from '../types/message';
const receipt = 'tianix-job:mpm:job-4ed2eadfa35942f0';
const messages = [
  { role: 'user', content: [{ type: 'text', text: '提交' }] },
  {
    role: 'assistant',
    content: [
      {
        type: 'toolRequest',
        id: 'call',
        toolCall: { value: { name: 'mpm-solver-api__submit_job' } },
      },
    ],
  },
  {
    role: 'user',
    content: [
      {
        type: 'toolResponse',
        id: 'call',
        toolResult: {
          status: 'success',
          value: {
            content: [{ type: 'text', text: JSON.stringify({ ok: true, job_link: receipt }) }],
          },
        },
      },
    ],
  },
  { role: 'assistant', content: [{ type: 'text', text: '已提交' }] },
  { role: 'user', content: [{ type: 'text', text: '另一项工作' }] },
] as Message[];
it('binds links to the actual receipt for that turn, including after history reload', () => {
  const refs = deriveJobReceipts(messages);
  expect(refs[3]).toEqual([receipt]);
  expect(refs[4]).toEqual([]);
  expect(receiptLink('tianix-job:mpm:job-4edeadfa35942f0', refs[3])).toBe(receipt);
  expect(receiptLink('tianix-job:mpm:job-4edeadfa35942f0', refs[4])).not.toBe(receipt);
  expect(receiptLink('reports/参数.md', refs[3])).toBe('reports/参数.md');
});
it('never treats copied content from another tool as an authoritative job receipt', () => {
  const changed = structuredClone(messages);
  (changed[1].content[0] as any).toolCall.value.name = 'read_file';
  expect(deriveJobReceipts(changed)[3]).toEqual([]);
  expect(extractSessionJobLinks([messages[2], ...changed])).toEqual([]);
  expect(receiptLink('tianix-job:mpm:job-123', [receipt, 'tianix-job:mpm:job-456'])).toBe(
    'tianix-job:mpm:job-123'
  );
});
it('reads ACP structured receipts when visible tool output is only a natural-language summary', () => {
  const acp = structuredClone(messages);
  const response = acp[2].content[0] as Extract<
    Message['content'][number],
    { type: 'toolResponse' }
  >;
  response.toolResult.value = {
    content: [{ type: 'text', text: '已提交运行' }],
    structuredContent: { ok: true, job_link: receipt },
  };
  expect(deriveJobReceipts(acp)[3]).toEqual([receipt]);
});

it('recognizes submit_solver_job, unwrapped toolCall.name, nested structuredContent, and job_id fallback', () => {
  const solverMessages = [
    { role: 'user', content: [{ type: 'text', text: '开始计算' }] },
    {
      role: 'assistant',
      content: [
        {
          type: 'toolRequest',
          id: 'call-solver',
          toolCall: { value: { name: 'particraft-studio__submit_solver_job' } },
        },
        {
          type: 'toolRequest',
          id: 'call-flat',
          toolCall: { name: 'submit_solver_job' },
        },
      ],
    },
    {
      role: 'user',
      content: [
        {
          type: 'toolResponse',
          id: 'call-solver',
          toolResult: {
            status: 'success',
            value: {
              content: [],
              structuredContent: {
                isError: false,
                structuredContent: { status: 'queued', job_id: 'job-a1b2c3d4' },
              },
            },
          },
        },
        {
          type: 'toolResponse',
          id: 'call-flat',
          toolResult: {
            status: 'success',
            value: {
              content: [
                {
                  type: 'text',
                  text: JSON.stringify({ status: 'queued', job_id: 'run-deadbeef', backend: 'compute' }),
                },
              ],
            },
          },
        },
      ],
    },
    { role: 'assistant', content: [{ type: 'text', text: '已提交' }] },
  ] as unknown as Message[];

  const links = deriveJobReceipts(solverMessages)[3];
  expect(extractSessionJobLinks([...messages, ...solverMessages, ...messages])).toEqual([...links, receipt]);
  expect(links).toEqual([
    'tianix-job:mpm:job-a1b2c3d4',
    'tianix-job:compute:run-deadbeef',
  ]);
});
