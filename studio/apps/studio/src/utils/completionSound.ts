import type { CompletionSoundMode } from './settings';
import { getCompletionSoundMode } from './uiPreferences';

/**
 * Zero-footprint Web Audio tactile completion chime (< 180ms, peak gain <= 0.12).
 * Uses pure sine oscillators with exponential decay envelopes (no bundled media files).
 */
export const CHIME_PEAK_GAIN = 0.11;
export const CHIME_DURATION_SEC = 0.17;

let sharedAudioContext: AudioContext | null = null;

function getAudioContextConstructor(): typeof AudioContext | null {
  if (typeof window === 'undefined') return null;
  const ctor =
    window.AudioContext ??
    (window as unknown as { webkitAudioContext?: typeof AudioContext }).webkitAudioContext;
  return typeof ctor === 'function' ? ctor : null;
}

function getOrCreateAudioContext(): AudioContext | null {
  if (sharedAudioContext && sharedAudioContext.state !== 'closed') {
    return sharedAudioContext;
  }
  const AudioCtx = getAudioContextConstructor();
  if (!AudioCtx) return null;
  try {
    sharedAudioContext = new AudioCtx();
    return sharedAudioContext;
  } catch {
    return null;
  }
}

async function detectWindowInBackground(): Promise<boolean> {
  if (typeof window === 'undefined') return false;
  if (typeof window.electron?.isWindowFocused === 'function') {
    try {
      const focused = await window.electron.isWindowFocused();
      return !focused;
    } catch {
      // Fall through to DOM visibility check.
    }
  }
  if (typeof document === 'undefined') return false;
  return document.hidden || !document.hasFocus();
}

export interface PlayCompletionChimeOptions {
  /** Force playback regardless of mode/focus (used by the Settings Preview button). */
  preview?: boolean;
  /** Override configured mode (defaults to persisted completionSoundMode). */
  mode?: CompletionSoundMode;
  /** Explicit background state when already queried by caller. */
  isBackground?: boolean;
}

export async function playTactileCompletionChime(
  options: PlayCompletionChimeOptions = {}
): Promise<boolean> {
  const { preview = false } = options;

  if (!preview) {
    const mode = options.mode ?? getCompletionSoundMode();
    if (mode === 'off') return false;
    if (mode === 'background_only') {
      const inBackground =
        options.isBackground !== undefined
          ? options.isBackground
          : await detectWindowInBackground();
      if (!inBackground) return false;
    }
  }

  const ctx = getOrCreateAudioContext();
  if (!ctx) return false;

  try {
    if (ctx.state === 'suspended' && typeof ctx.resume === 'function') {
      await ctx.resume();
    }

    const now = ctx.currentTime;
    // Two-note woody/relay fifth interval: D5 (587.33 Hz) -> A5 (880 Hz), total 170ms.
    const notes: Array<{ freq: number; start: number; end: number; peak: number }> = [
      { freq: 587.33, start: now, end: now + 0.085, peak: 0.085 },
      { freq: 880.0, start: now + 0.055, end: now + CHIME_DURATION_SEC, peak: CHIME_PEAK_GAIN },
    ];

    for (const note of notes) {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.setValueAtTime(note.freq, note.start);

      gain.gain.setValueAtTime(0.0001, note.start);
      gain.gain.linearRampToValueAtTime(note.peak, note.start + 0.006);
      gain.gain.exponentialRampToValueAtTime(0.0001, note.end);

      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(note.start);
      osc.stop(note.end + 0.005);
    }

    return true;
  } catch {
    return false;
  }
}

export function resetCompletionAudioContextForTests(): void {
  if (sharedAudioContext && typeof sharedAudioContext.close === 'function') {
    void sharedAudioContext.close().catch(() => {});
  }
  sharedAudioContext = null;
}
