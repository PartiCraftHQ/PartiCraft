import type { DictationProvider } from '../types/dictation';

export const ONLINE_DICTATION_PROVIDERS: readonly DictationProvider[] = [
  'openai',
  'groq',
  'elevenlabs',
  'model',
];

export const DICTATION_ALLOWED_PROVIDERS: readonly DictationProvider[] | null = null;
