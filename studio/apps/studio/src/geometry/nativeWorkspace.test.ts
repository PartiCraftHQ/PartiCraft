import { expect, it } from 'vitest';
import type { NativeGeometryState } from './types';
import {
  currentNativeWorkspace,
  isIntegrationSolverWorkspace,
  resultIsOutdated,
  usesNativeWorkspace,
} from './nativeWorkspace';

const state = (): NativeGeometryState => ({
  ok: true,
  summary: '',
  task: null,
  document: null,
  references: [],
  engine: {
    provider: 'native',
    pid: 10,
    runtime_id: 'native-1',
    status: 'ready',
    active_directory: '/a',
  },
  workspace: {
    mode: 'post',
    available: true,
    revision: 2,
    directory: '/a',
    pid: 10,
    runtime_id: 'native-1',
  },
});

it('accepts only a workspace from the current conversation and native process', () => {
  expect(currentNativeWorkspace(state(), '/a')?.mode).toBe('post');
  expect(currentNativeWorkspace(state(), '/b')).toBeNull();
  const retired = state();
  retired.workspace!.runtime_id = 'previous-native';
  expect(currentNativeWorkspace(retired, '/a')).toBeNull();
  retired.workspace!.runtime_id = 'native-1';
  retired.workspace!.pid = 11;
  expect(currentNativeWorkspace(retired, '/a')).toBeNull();
  retired.workspace!.pid = 10;
  retired.engine!.active_directory = '/b';
  expect(currentNativeWorkspace(retired, '/a')).toBeNull();
});

it('shows model changes only for the actual displayed result source', () => {
  const value = state();
  value.engineering = {
    schema: 'v1',
    revision: 2,
    title: '当前分析',
    nodes: [
      { id: 'old', label: '先前计算', kind: 'job', job_id: 'old-job', status: 'stale' },
      { id: 'current', label: '最近计算', kind: 'job', job_id: 'new-job', status: 'succeeded' },
    ],
  };
  expect(resultIsOutdated(value, 'old-job')).toBe(true);
  expect(resultIsOutdated(value, 'new-job')).toBe(false);
  expect(resultIsOutdated(value)).toBe(false);
});

it('routes registered new results natively and retains legacy/external result viewers', () => {
  const value = state();
  value.engine!.result_viewer = true;
  expect(usesNativeWorkspace(value, '/a', 'mpm', null)).toBe(true);
  expect(usesNativeWorkspace(value, '/a', 'mpm', 'unregistered-job')).toBe(false);
  value.integration_job_ids = ['public-job'];
  expect(usesNativeWorkspace(value, '/a', 'mpm', 'public-job')).toBe(true);
  value.workspace!.job_id = 'displayed-public-job';
  expect(usesNativeWorkspace(value, '/a', 'mpm', 'unregistered-job')).toBe(true);
  expect(usesNativeWorkspace(value, '/a', 'compute', 'public-job')).toBe(false);
});

it('recognizes scoped public protocol state without claiming a native view exists', () => {
  const value = state();
  value.engine = null;
  value.workspace = null;
  expect(
    isIntegrationSolverWorkspace(
      { solver_protocol: 'tianix-solver-integration/1.0.0', job_id: 'same-spelling' },
      '/a'
    )
  ).toBe(true);
  expect(usesNativeWorkspace(value, '/a', 'mpm', 'same-spelling')).toBe(false);
  expect(isIntegrationSolverWorkspace({ job_id: 'same-spelling' }, '/a')).toBe(false);
});

it('uses only the current directory registry for compatibility state missing the marker', () => {
  expect(
    isIntegrationSolverWorkspace({ job_id: 'current' }, '/a', {
      directory: '/a',
      jobIds: ['current'],
    })
  ).toBe(true);
  expect(
    isIntegrationSolverWorkspace({ job_id: 'current' }, '/a', {
      directory: '/b',
      jobIds: ['current'],
    })
  ).toBe(false);
  expect(
    isIntegrationSolverWorkspace({ job_id: 'other' }, '/a', {
      directory: '/a',
      jobIds: ['current'],
    })
  ).toBe(false);
});
