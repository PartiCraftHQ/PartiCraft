export interface ThinkingSummary {
  current?: string;
  steps: string[];
}

/** Live transport facts only; never raw provider reasoning or a persisted message. */
export interface PromptActivity {
  sessionId: string;
  promptAttemptId: string;
  phase: 'waiting' | 'thinking' | 'responding' | 'tool' | 'compacting' | 'context-updated';
  lastEventAt: number;
  thinkingSummary?: ThinkingSummary;
}
