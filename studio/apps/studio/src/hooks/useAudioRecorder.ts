import { useState, useRef, useCallback, useEffect } from 'react';
import {
  dictationMessages,
  getDictationConfig,
  microphoneErrorMessage,
  resolveDictationProvider,
  resolveEffectiveDictationProvider,
  transcribeDictation,
} from '../acp/dictation';
import { useConfig } from '../components/ConfigContext';
import type { DictationProvider } from '../types/dictation';
import { errorMessage } from '../utils/conversionUtils';
import {
  encodeMonoPcm16Wav,
  resampleMonoLinear,
  TARGET_WAV_SAMPLE_RATE,
} from '../utils/wavEncoder';
import { useIntl } from '../i18n';
import {
  providerAvailabilityMessages,
  providerUnavailableError,
  useProviderConfigurationRevision,
} from '../acp/providerAvailability';

interface UseAudioRecorderOptions {
  onTranscription: (text: string) => void;
  onError: (message: string) => void;
}

const SAMPLE_RATE = TARGET_WAV_SAMPLE_RATE;
const SILENCE_MS = 800;
const MIN_SPEECH_MS = 200;
// RMS threshold for speech detection. Audio samples are Float32 in [-1, 1] range.
// 0.015 (~1.5% of full-scale) distinguishes normal speech from background noise
// without clipping early speech onsets. Determined empirically for 16kHz mono input.
const RMS_THRESHOLD = 0.015;

interface RecorderGeneration {
  provider: DictationProvider;
  audioContext: AudioContext | null;
  captureSampleRate: number;
  cancelled: boolean;
  completesAfterTranscription: boolean;
  pendingTranscriptions: number;
  stream: MediaStream | null;
  worklet: AudioWorkletNode | null;
  transcriptionQueue: Promise<void>;
}

function cleanupGeneration(generation: RecorderGeneration) {
  generation.cancelled = true;

  const worklet = generation.worklet;
  generation.worklet = null;
  if (worklet) {
    worklet.port.onmessage = null;
    worklet.disconnect();
  }

  const audioContext = generation.audioContext;
  generation.audioContext = null;
  if (audioContext) {
    void audioContext.close();
  }

  const stream = generation.stream;
  generation.stream = null;
  stream?.getTracks().forEach((track) => track.stop());
}

// Resolve worklet URL at runtime from window.location so it works under both
// the dev server (http://localhost) and packaged builds (file://).
const WORKLET_URL = new URL('audio-capture-worklet.js', window.location.href.split('#')[0]).href;

function rms(samples: Float32Array): number {
  let sum = 0;
  for (let i = 0; i < samples.length; i++) sum += samples[i] * samples[i];
  return Math.sqrt(sum / samples.length);
}

function mergeSamples(chunks: Float32Array[]): Float32Array {
  const total = chunks.reduce((length, chunk) => length + chunk.length, 0);
  const merged = new Float32Array(total);
  let offset = 0;
  for (const chunk of chunks) {
    merged.set(chunk, offset);
    offset += chunk.length;
  }
  return merged;
}

function blobToBase64(blob: Blob): Promise<string> {
  return new Promise((resolve, reject) => {
    const r = new FileReader();
    r.onloadend = () => resolve((r.result as string).split(',')[1]);
    r.onerror = reject;
    r.readAsDataURL(blob);
  });
}

export const useAudioRecorder = ({ onTranscription, onError }: UseAudioRecorderOptions) => {
  const intl = useIntl();
  const [isStarting, setIsStarting] = useState(false);
  const [isRecording, setIsRecording] = useState(false);
  const [isTranscribing, setIsTranscribing] = useState(false);
  const [isEnabled, setIsEnabled] = useState(false);
  const [canConfigureDictation, setCanConfigureDictation] = useState(true);
  const [provider, setProvider] = useState<DictationProvider | null>(null);

  const { read, config } = useConfig();
  const configurationRevision = useProviderConfigurationRevision();

  const activeGenerationRef = useRef<RecorderGeneration | null>(null);
  const mountedRef = useRef(true);

  // VAD state (all refs to avoid re-render/stale closure issues)
  const samplesRef = useRef<Float32Array[]>([]);
  const isSpeakingRef = useRef(false);
  const silenceStartRef = useRef(0);
  const speechStartRef = useRef(0);
  const providerRef = useRef(provider);
  providerRef.current = provider;

  // Keep callback refs fresh
  const onTranscriptionRef = useRef(onTranscription);
  onTranscriptionRef.current = onTranscription;
  const onErrorRef = useRef(onError);
  onErrorRef.current = onError;

  useEffect(() => {
    let current = true;
    const check = async () => {
      try {
        const val = await read('voice_dictation_provider', false);
        if (!current) return;
        if (val === '') {
          setIsEnabled(false);
          setProvider(null);
          setCanConfigureDictation(false);
          return;
        }
        setCanConfigureDictation(true);
        const providers = await getDictationConfig();
        if (!current) return;
        const effective = resolveEffectiveDictationProvider(val, providers);
        if (!effective) {
          setIsEnabled(false);
          setProvider(null);
          return;
        }
        setIsEnabled(!!providers[effective]?.configured);
        setProvider(effective);
      } catch (error) {
        console.error('Failed to check dictation config:', error);
        if (current) {
          setIsEnabled(false);
          setProvider(resolveDictationProvider(config.voice_dictation_provider));
          setCanConfigureDictation(config.voice_dictation_provider !== '');
        }
      }
    };
    void check();
    return () => {
      current = false;
    };
  }, [read, config, configurationRevision]);

  const resetSpeech = useCallback(() => {
    samplesRef.current = [];
    isSpeakingRef.current = false;
    silenceStartRef.current = 0;
    speechStartRef.current = 0;
  }, []);

  const isActiveGeneration = useCallback(
    (generation: RecorderGeneration) =>
      mountedRef.current && activeGenerationRef.current === generation && !generation.cancelled,
    []
  );

  const transcribeChunk = useCallback(
    async (samples: Float32Array, generation: RecorderGeneration) => {
      const prov = generation.provider;
      if (!prov || !isActiveGeneration(generation)) return;

      generation.pendingTranscriptions++;
      setIsTranscribing(true);

      try {
        const previous = generation.transcriptionQueue;
        let finish!: () => void;
        generation.transcriptionQueue = new Promise<void>((resolve) => {
          finish = resolve;
        });
        try {
          await previous;
          if (!isActiveGeneration(generation)) return;
          const savedVal = await read('voice_dictation_provider', false);
          const statuses = await getDictationConfig();
          if (resolveEffectiveDictationProvider(savedVal, statuses) !== prov)
            throw await providerUnavailableError();
          const pcm16k = resampleMonoLinear(samples, generation.captureSampleRate, SAMPLE_RATE);
          const wav = new Blob([encodeMonoPcm16Wav(pcm16k, SAMPLE_RATE)], { type: 'audio/wav' });
          const base64 = await blobToBase64(wav);
          if (!isActiveGeneration(generation)) return;

          const text = await transcribeDictation(base64, 'audio/wav', prov);
          if (text && isActiveGeneration(generation)) {
            onTranscriptionRef.current(text);
          } else if (isActiveGeneration(generation)) {
            onErrorRef.current(intl.formatMessage(dictationMessages.noSpeech));
          }
        } finally {
          finish();
        }
      } catch (error) {
        if (isActiveGeneration(generation)) {
          onErrorRef.current(
            intl.formatMessage(dictationMessages.error, { detail: errorMessage(error) })
          );
        }
      } finally {
        generation.pendingTranscriptions--;
        if (generation.pendingTranscriptions === 0 && isActiveGeneration(generation)) {
          setIsTranscribing(false);
          if (generation.completesAfterTranscription) {
            activeGenerationRef.current = null;
            generation.cancelled = true;
          }
        }
      }
    },
    [intl, isActiveGeneration, read]
  );

  const flush = useCallback(
    (generation: RecorderGeneration) => {
      if (!isActiveGeneration(generation)) return;

      const chunks = samplesRef.current;
      if (chunks.length === 0) return;

      samplesRef.current = [];
      void transcribeChunk(mergeSamples(chunks), generation);
    },
    [isActiveGeneration, transcribeChunk]
  );

  const handleSamples = useCallback(
    (samples: Float32Array, generation: RecorderGeneration) => {
      if (!isActiveGeneration(generation)) return;

      const now = Date.now();

      if (rms(samples) > RMS_THRESHOLD) {
        if (!isSpeakingRef.current) {
          isSpeakingRef.current = true;
          speechStartRef.current = now;
        }
        silenceStartRef.current = 0;
        samplesRef.current.push(new Float32Array(samples));
      } else if (isSpeakingRef.current) {
        samplesRef.current.push(new Float32Array(samples));

        if (silenceStartRef.current === 0) {
          silenceStartRef.current = now;
        } else if (now - silenceStartRef.current > SILENCE_MS) {
          if (now - speechStartRef.current > MIN_SPEECH_MS) {
            flush(generation);
          } else {
            samplesRef.current = [];
          }
          isSpeakingRef.current = false;
          silenceStartRef.current = 0;
        }
      }
    },
    [flush, isActiveGeneration]
  );

  const cancelActiveGeneration = useCallback(() => {
    const generation = activeGenerationRef.current;
    activeGenerationRef.current = null;
    if (generation) cleanupGeneration(generation);
    resetSpeech();

    if (mountedRef.current) {
      setIsRecording(false);
      setIsTranscribing(false);
      setIsStarting(false);
    }
  }, [resetSpeech]);

  const stopRecording = useCallback(() => {
    const generation = activeGenerationRef.current;
    if (!generation) return;
    // Stop capture while preserving already submitted phrases and their ordering.
    if (isSpeakingRef.current) flush(generation);
    generation.completesAfterTranscription = true;
    cleanupGeneration(generation);
    generation.cancelled = false;
    resetSpeech();
    setIsRecording(false);
    setIsStarting(false);
    if (generation.pendingTranscriptions === 0) {
      generation.cancelled = true;
      activeGenerationRef.current = null;
      setIsTranscribing(false);
    }
  }, [flush, resetSpeech]);

  useEffect(() => {
    const generation = activeGenerationRef.current;
    if (generation && (!isEnabled || generation.provider !== provider)) cancelActiveGeneration();
  }, [provider, isEnabled, cancelActiveGeneration]);

  const startRecording = useCallback(async () => {
    if (!isEnabled || !provider) {
      onErrorRef.current(
        intl.formatMessage(
          provider ? providerAvailabilityMessages.unavailable : dictationMessages.disabled
        )
      );
      return;
    }

    cancelActiveGeneration();
    setIsStarting(true);
    const generation: RecorderGeneration = {
      provider,
      audioContext: null,
      captureSampleRate: SAMPLE_RATE,
      cancelled: false,
      completesAfterTranscription: false,
      pendingTranscriptions: 0,
      stream: null,
      worklet: null,
      transcriptionQueue: Promise.resolve(),
    };
    activeGenerationRef.current = generation;

    try {
      const savedVal = await read('voice_dictation_provider', false);
      const statuses = await getDictationConfig();
      const selected = resolveEffectiveDictationProvider(savedVal, statuses);
      if (!isActiveGeneration(generation)) return;
      if (!selected || selected !== providerRef.current || !statuses[selected]?.configured) {
        setIsEnabled(false);
        throw await providerUnavailableError();
      }
      const preferredMic = await read('voice_dictation_preferred_mic', false);
      if (!isActiveGeneration(generation)) return;

      const audioConstraints: MediaTrackConstraints = {
        echoCancellation: true,
        noiseSuppression: true,
        autoGainControl: true,
      };
      if (preferredMic && typeof preferredMic === 'string') {
        audioConstraints.deviceId = { exact: preferredMic };
      }

      const stream = await navigator.mediaDevices.getUserMedia({ audio: audioConstraints });
      generation.stream = stream;
      if (!isActiveGeneration(generation)) {
        cleanupGeneration(generation);
        return;
      }

      const ctx = new AudioContext({ sampleRate: SAMPLE_RATE });
      generation.audioContext = ctx;
      generation.captureSampleRate =
        Number.isFinite(ctx.sampleRate) && ctx.sampleRate > 0 ? ctx.sampleRate : SAMPLE_RATE;

      await ctx.audioWorklet.addModule(WORKLET_URL);
      if (!isActiveGeneration(generation)) {
        cleanupGeneration(generation);
        return;
      }

      const source = ctx.createMediaStreamSource(stream);
      const worklet = new AudioWorkletNode(ctx, 'audio-capture');
      generation.worklet = worklet;

      worklet.port.onmessage = (e: MessageEvent<Float32Array>) => handleSamples(e.data, generation);

      // Connect through silent gain to keep worklet processing alive
      const silence = ctx.createGain();
      silence.gain.value = 0;
      source.connect(worklet);
      worklet.connect(silence);
      silence.connect(ctx.destination);

      if (isActiveGeneration(generation)) {
        setIsStarting(false);
        setIsRecording(true);
      }
    } catch (error) {
      const isCurrent = isActiveGeneration(generation);
      if (activeGenerationRef.current === generation) {
        activeGenerationRef.current = null;
      }
      cleanupGeneration(generation);
      if (isCurrent) {
        resetSpeech();
        setIsRecording(false);
        setIsTranscribing(false);
        setIsStarting(false);
        onErrorRef.current(
          intl.formatMessage(microphoneErrorMessage(error), { detail: errorMessage(error) })
        );
      }
    }
  }, [
    cancelActiveGeneration,
    handleSamples,
    intl,
    isActiveGeneration,
    isEnabled,
    provider,
    read,
    resetSpeech,
  ]);

  useEffect(() => {
    mountedRef.current = true;
    return () => {
      mountedRef.current = false;
      cancelActiveGeneration();
    };
  }, [cancelActiveGeneration]);

  return {
    isEnabled,
    canConfigureDictation,
    dictationProvider: provider,
    isRecording,
    isTranscribing,
    isStarting,
    startRecording,
    stopRecording,
  };
};
