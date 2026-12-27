import { defineMessages } from '../../../i18n';
import type { GraphicsBackend, RenderQualityPreset } from '../../../compute/types';

export const gpuRenderMessages = defineMessages({
  gpuSectionTitle: {
    id: 'computeEnvironment.gpuSectionTitle',
    defaultMessage: 'GPU rendering & post-processing',
  },
  detectedGpus: {
    id: 'computeEnvironment.detectedGpus',
    defaultMessage: 'Detected GPUs',
  },
  noGpuDetected: {
    id: 'computeEnvironment.noGpuDetected',
    defaultMessage: 'No hardware GPU adapter reported; WebGL will fall back cleanly.',
  },
  gpuActive: {
    id: 'computeEnvironment.gpuActive',
    defaultMessage: 'Active',
  },
  gpuSoftware: {
    id: 'computeEnvironment.gpuSoftware',
    defaultMessage: 'Software',
  },
  webglStatus: {
    id: 'computeEnvironment.webglStatus',
    defaultMessage: '3D WebGL2 status',
  },
  graphicsBackendLabel: {
    id: 'computeEnvironment.graphicsBackendLabel',
    defaultMessage: 'Graphics backend',
  },
  graphicsBackendHint: {
    id: 'computeEnvironment.graphicsBackendHint',
    defaultMessage: 'Applied on next restart. Active backend: {active}',
  },
  backendAuto: {
    id: 'computeEnvironment.backendAuto',
    defaultMessage: 'Auto (Recommended for all GPUs)',
  },
  backendD3d11: {
    id: 'computeEnvironment.backendD3d11',
    defaultMessage: 'ANGLE D3D11 (Windows compatibility)',
  },
  backendVulkan: {
    id: 'computeEnvironment.backendVulkan',
    defaultMessage: 'Vulkan (Modern discrete / integrated GPUs)',
  },
  backendGl: {
    id: 'computeEnvironment.backendGl',
    defaultMessage: 'Desktop OpenGL',
  },
  backendSwiftshader: {
    id: 'computeEnvironment.backendSwiftshader',
    defaultMessage: 'SwiftShader CPU (No-GPU fallback)',
  },
  renderQualityLabel: {
    id: 'computeEnvironment.renderQualityLabel',
    defaultMessage: 'Viewport fluency preset',
  },
  renderQualityHint: {
    id: 'computeEnvironment.renderQualityHint',
    defaultMessage: 'Takes effect immediately without reducing displayed particles.',
  },
  presetAuto: {
    id: 'computeEnvironment.presetAuto',
    defaultMessage: 'Auto (Adaptive smoothness)',
  },
  presetPerformance: {
    id: 'computeEnvironment.presetPerformance',
    defaultMessage: 'Performance (Smoothest interaction)',
  },
  presetBalanced: {
    id: 'computeEnvironment.presetBalanced',
    defaultMessage: 'Balanced',
  },
  presetQuality: {
    id: 'computeEnvironment.presetQuality',
    defaultMessage: 'Quality (Crisp DPR & shadows)',
  },
  preferHighPerfLabel: {
    id: 'computeEnvironment.preferHighPerfLabel',
    defaultMessage: 'Prefer high-performance GPU',
  },
  preferHighPerfHint: {
    id: 'computeEnvironment.preferHighPerfHint',
    defaultMessage: 'Requests the discrete AMD/NVIDIA GPU on dual-GPU laptops.',
  },
  restartRequiredBadge: {
    id: 'computeEnvironment.restartRequiredBadge',
    defaultMessage: 'Restart needed',
  },
  restartNow: {
    id: 'computeEnvironment.restartNow',
    defaultMessage: 'Restart to apply',
  },
  nonNvidiaComputeNote: {
    id: 'computeEnvironment.nonNvidiaComputeNote',
    defaultMessage:
      'Local CUDA acceleration requires an NVIDIA GPU; 3D WebGL rendering, CPU, and remote solvers remain available on all devices.',
  },
  solverStatusLabel: {
    id: 'computeEnvironment.solverStatusLabel',
    defaultMessage: 'Solver backend',
  },
});

export const BACKEND_OPTIONS: ReadonlyArray<{
  value: GraphicsBackend;
  message: (typeof gpuRenderMessages)['backendAuto'];
}> = [
  { value: 'auto', message: gpuRenderMessages.backendAuto },
  { value: 'd3d11', message: gpuRenderMessages.backendD3d11 },
  { value: 'vulkan', message: gpuRenderMessages.backendVulkan },
  { value: 'gl', message: gpuRenderMessages.backendGl },
  { value: 'swiftshader', message: gpuRenderMessages.backendSwiftshader },
];

export const PRESET_OPTIONS: ReadonlyArray<{
  value: RenderQualityPreset;
  message: (typeof gpuRenderMessages)['presetAuto'];
}> = [
  { value: 'auto', message: gpuRenderMessages.presetAuto },
  { value: 'performance', message: gpuRenderMessages.presetPerformance },
  { value: 'balanced', message: gpuRenderMessages.presetBalanced },
  { value: 'quality', message: gpuRenderMessages.presetQuality },
];
