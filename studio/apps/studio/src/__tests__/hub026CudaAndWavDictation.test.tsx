import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { IntlTestWrapper } from '../i18n/test-utils';
import type { CudaSetupTask, EnvironmentReport } from '../compute/types';
import { CudaSetupProgress } from '../components/settings/compute/CudaSetupProgress';
import {
  CudaRequiredDialog,
  isLocalCudaMissingError,
  isLocalCudaMissingReport,
} from '../components/settings/compute/CudaRequiredDialog';
import {
  resolveDictationProvider,
  resolveEffectiveDictationProvider,
} from '../acp/dictation';
import {
  convertRecordedBlobToWav16kMono,
  encodeMonoPcm16Wav,
  isPcm16MonoWav,
  resampleMonoLinear,
  TARGET_WAV_SAMPLE_RATE,
  WAV_HEADER_BYTES,
} from '../utils/wavEncoder';

const originalElectron = window.electron;

function readFourCC(view: DataView, offset: number): string {
  return String.fromCharCode(
    view.getUint8(offset),
    view.getUint8(offset + 1),
    view.getUint8(offset + 2),
    view.getUint8(offset + 3)
  );
}

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  window.electron = originalElectron;
  vi.resetAllMocks();
});

describe('HUB-026 native 16kHz 16-bit mono PCM WAV encoder', () => {
  it('encodes canonical 44-byte RIFF/WAVE header and exact PCM16 quantization', () => {
    const samples = new Float32Array([0, 1, -1, 0.5, -0.5, 1.5, -1.5, Number.NaN]);
    const wavBuffer = encodeMonoPcm16Wav(samples, TARGET_WAV_SAMPLE_RATE);
    expect(wavBuffer.byteLength).toBe(WAV_HEADER_BYTES + samples.length * 2);

    const view = new DataView(wavBuffer);
    expect(readFourCC(view, 0)).toBe('RIFF');
    expect(view.getUint32(4, true)).toBe(36 + samples.length * 2);
    expect(readFourCC(view, 8)).toBe('WAVE');
    expect(readFourCC(view, 12)).toBe('fmt ');
    expect(view.getUint32(16, true)).toBe(16);
    expect(view.getUint16(20, true)).toBe(1); // PCM
    expect(view.getUint16(22, true)).toBe(1); // Mono
    expect(view.getUint32(24, true)).toBe(16000); // 16 kHz
    expect(view.getUint32(28, true)).toBe(32000); // ByteRate = 16000 * 1 * 2
    expect(view.getUint16(32, true)).toBe(2); // BlockAlign
    expect(view.getUint16(34, true)).toBe(16); // BitsPerSample
    expect(readFourCC(view, 36)).toBe('data');
    expect(view.getUint32(40, true)).toBe(samples.length * 2);
    expect(isPcm16MonoWav(wavBuffer, 16000)).toBe(true);

    // Sample quantization verification
    expect(view.getInt16(44, true)).toBe(0);
    expect(view.getInt16(46, true)).toBe(32767);
    expect(view.getInt16(48, true)).toBe(-32768);
    expect(view.getInt16(50, true)).toBe(16384);
    expect(view.getInt16(52, true)).toBe(-16384);
    expect(view.getInt16(54, true)).toBe(32767); // Clamped +1.5 -> +1.0
    expect(view.getInt16(56, true)).toBe(-32768); // Clamped -1.5 -> -1.0
    expect(view.getInt16(58, true)).toBe(0); // NaN -> 0
  });

  it('resamples 48kHz audio down to 16kHz deterministically', () => {
    const source = new Float32Array(480);
    for (let i = 0; i < source.length; i += 1) {
      source[i] = Math.sin((2 * Math.PI * 440 * i) / 48000);
    }
    const downsampled = resampleMonoLinear(source, 48000, 16000);
    expect(downsampled.length).toBe(160);
    expect(downsampled[0]).toBeCloseTo(0, 6);
    expect(downsampled[1]).toBeCloseTo(source[3], 5);
  });

  it('converts recorded audio/webm Blob via Web Audio AudioContext + OfflineAudioContext to 16kHz WAV', async () => {
    const renderedSamples = new Float32Array([0.25, -0.25, 0.5, -0.5]);
    const closeSpy = vi.fn().mockResolvedValue(undefined);
    const decodeSpy = vi.fn().mockResolvedValue({
      duration: 0.25,
      sampleRate: 48000,
      length: 12000,
      numberOfChannels: 2,
      getChannelData: () => new Float32Array(12000).fill(0.25),
    });

    class FakeAudioContext {
      decodeAudioData = decodeSpy;
      close = closeSpy;
    }

    const offlineCtor = vi.fn();
    class FakeOfflineAudioContext {
      destination = {};
      constructor(channels: number, length: number, sampleRate: number) {
        offlineCtor(channels, length, sampleRate);
      }
      createBufferSource() {
        return { buffer: null, connect: vi.fn(), start: vi.fn() };
      }
      async startRendering() {
        return { getChannelData: () => renderedSamples };
      }
    }

    vi.stubGlobal('AudioContext', FakeAudioContext);
    vi.stubGlobal('OfflineAudioContext', FakeOfflineAudioContext);

    const webmBlob = new Blob([new Uint8Array([0x1a, 0x45, 0xdf, 0xa3])], { type: 'audio/webm' });
    const wavBlob = await convertRecordedBlobToWav16kMono(webmBlob);

    expect(wavBlob.type).toBe('audio/wav');
    expect(decodeSpy).toHaveBeenCalledTimes(1);
    expect(closeSpy).toHaveBeenCalledTimes(1);
    expect(offlineCtor).toHaveBeenCalledWith(1, Math.ceil(0.25 * 16000), 16000);

    const outBuf = await wavBlob.arrayBuffer();
    expect(isPcm16MonoWav(outBuf, 16000)).toBe(true);
    expect(outBuf.byteLength).toBe(44 + renderedSamples.length * 2);
  });

  it('passes through an already canonical 16kHz mono PCM16 WAV Blob without decoding', async () => {
    const existingWav = encodeMonoPcm16Wav(new Float32Array([0.1, -0.1]), 16000);
    vi.stubGlobal('AudioContext', undefined);
    const blob = new Blob([existingWav], { type: 'audio/wav' });
    const result = await convertRecordedBlobToWav16kMono(blob);
    expect(result.type).toBe('audio/wav');
    expect(result.size).toBe(existingWav.byteLength);
  });
});

describe('HUB-026 4-mirror CUDA setup progress & local job CUDA-required dialog', () => {
  it('renders active mirror names, MB progress, percent, and 6-operator verification status', () => {
    const mirrors: Array<[string, string]> = [
      ['aliyun-cn', 'Aliyun mirror'],
      ['tencent-cn', 'Tencent Cloud mirror'],
      ['tsinghua-cn', 'Tsinghua TUNA mirror'],
      ['pypi-global', 'PyPI Global'],
    ];
    for (const [mirrorId, expectedLabel] of mirrors) {
      const task: CudaSetupTask = {
        id: `task-${mirrorId}`,
        state: 'running',
        phase: 'downloading',
        downloaded: 524_288_000,
        total: 1_647_316_656,
        percent: 31.8,
        activeMirror: mirrorId,
      };
      const view = render(
        <IntlTestWrapper>
          <CudaSetupProgress task={task} />
        </IntlTestWrapper>
      );
      expect(screen.getByTestId('cuda-active-mirror')).toHaveTextContent(expectedLabel);
      expect(screen.getByRole('progressbar', { value: { now: 32 } })).toBeTruthy();
      expect(screen.getByText(/500.*1,571.*MB/)).toBeTruthy();
      view.unmount();
    }

    const verifyTask: CudaSetupTask = {
      id: 'task-verify',
      state: 'running',
      phase: 'verifying',
      downloaded: 1_647_316_656,
      total: 1_647_316_656,
      percent: 100,
      activeMirror: 'aliyun-cn',
    };
    render(
      <IntlTestWrapper>
        <CudaSetupProgress task={verifyTask} />
      </IntlTestWrapper>
    );
    expect(screen.getByTestId('cuda-verify-stage')).toHaveTextContent(/NVRTC.*cuBLAS.*Thrust/);
  });

  it('detects missing local CUDA reports and structured cuda_setup_required errors accurately', () => {
    const localMissing: EnvironmentReport = {
      graphics: 'hardware',
      results: 'ready',
      solver: 'dependency-missing',
      freeDiskBytes: 20 * 2 ** 30,
      cuda: 'missing',
      computeSummary: {
        edition: 'full',
        localCudaSupported: true,
        localCudaReady: false,
        remoteConfigured: false,
      },
    };
    expect(isLocalCudaMissingReport(localMissing)).toBe(true);
    expect(
      isLocalCudaMissingReport({
        ...localMissing,
        solver: 'remote-ready',
        computeSummary: { ...localMissing.computeSummary!, remoteConfigured: true },
      })
    ).toBe(false);
    expect(isLocalCudaMissingError({ status: 'cuda_setup_required', code: 'CUDA_RUNTIME_MISSING' })).toBe(true);
    expect(isLocalCudaMissingError({ error_code: 'cuda_runtime_missing', nvidia_gpu_detected: true })).toBe(true);
    expect(isLocalCudaMissingError({ structuredContent: { error_code: 'cuda_runtime_missing' } })).toBe(true);
    expect(isLocalCudaMissingError({ code: 'CUDA_RUNTIME_MISSING', nvidia_gpu_detected: false })).toBe(false);
    expect(isLocalCudaMissingError({ error_code: 'cuda_runtime_missing', nvidia_gpu_detected: false })).toBe(false);
    expect(
      isLocalCudaMissingError({
        code: 'REMOTE_SOLVER_DEPENDENCY_MISSING',
        message: 'CUDA_RUNTIME_MISSING on remote host',
      })
    ).toBe(false);
    expect(
      isLocalCudaMissingError({
        message: 'CUDA_RUNTIME_MISSING',
        structuredContent: { code: 'REMOTE_SOLVER_DEPENDENCY_MISSING', nvidia_gpu_detected: false },
      })
    ).toBe(false);
    expect(isLocalCudaMissingError(new Error('CUDA_RUNTIME_MISSING: please setup cuda'))).toBe(true);
    expect(isLocalCudaMissingError(new Error('Network timeout'))).toBe(false);
  });

  it('supports one-click CUDA download, activation submit callback, and remote solver navigation', async () => {
    const startCudaSetup = vi.fn().mockResolvedValue({
      id: 'setup-1',
      state: 'completed',
      phase: 'verifying',
      downloaded: 1_647_316_656,
      total: 1_647_316_656,
      percent: 100,
      activeMirror: 'tencent-cn',
    } satisfies CudaSetupTask);
    const getCudaSetup = vi.fn().mockResolvedValue(null);
    const checkEnvironment = vi.fn().mockResolvedValue({
      graphics: 'hardware',
      results: 'ready',
      solver: 'ready',
      freeDiskBytes: 20 * 2 ** 30,
      cuda: 'ready',
    } satisfies EnvironmentReport);

    window.electron = {
      ...originalElectron,
      compute: {
        ...originalElectron.compute,
        getCudaSetup,
        startCudaSetup,
        checkEnvironment,
      },
    };

    const onReady = vi.fn();
    const onConfigureRemote = vi.fn();
    const onOpenChange = vi.fn();

    render(
      <IntlTestWrapper>
        <CudaRequiredDialog
          open={true}
          onOpenChange={onOpenChange}
          onReady={onReady}
          onConfigureRemote={onConfigureRemote}
        />
      </IntlTestWrapper>
    );

    fireEvent.click(screen.getByTestId('cuda-required-download-btn'));
    expect(startCudaSetup).toHaveBeenCalledTimes(1);
    expect(await screen.findByTestId('cuda-required-ready')).toBeTruthy();

    fireEvent.click(screen.getByTestId('cuda-required-submit-btn'));
    await waitFor(() => expect(onReady).toHaveBeenCalledTimes(1));

    fireEvent.click(screen.getByTestId('cuda-required-remote-btn'));
    expect(onConfigureRemote).toHaveBeenCalledTimes(1);
  });
});

describe('HUB-026 online-only dictation preference resolution', () => {
  it('migrates legacy local preference cleanly and preserves explicit disable', () => {
    expect(resolveDictationProvider('local')).toBeNull();
    expect(resolveDictationProvider('openai')).toBe('openai');
    expect(resolveDictationProvider('groq')).toBe('groq');
    expect(resolveDictationProvider('elevenlabs')).toBe('elevenlabs');
    expect(resolveDictationProvider('model')).toBe('model');

    expect(
      resolveEffectiveDictationProvider('local', {
        openai: { configured: false, description: 'OpenAI', usesProviderConfig: true },
        groq: { configured: true, description: 'Groq', usesProviderConfig: false },
      })
    ).toBe('groq');
    expect(resolveEffectiveDictationProvider('local', {})).toBeNull();
    expect(
      resolveEffectiveDictationProvider('', {
        openai: { configured: true, description: 'OpenAI', usesProviderConfig: true },
      })
    ).toBeNull();
  });
});
