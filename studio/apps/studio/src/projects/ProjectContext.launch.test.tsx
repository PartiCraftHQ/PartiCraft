import { act, render, screen } from '@testing-library/react';
import { MemoryRouter, useLocation } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import { ProjectProvider, useProject } from './ProjectContext';
import type { OpenedProject } from './types';

const electron = window.electron;
afterEach(() => {
  window.electron = electron;
});

function CurrentProject() {
  const { activeProject } = useProject();
  const { pathname, search } = useLocation();
  return (
    <output>
      {activeProject?.name}
      {pathname}
      {search}
    </output>
  );
}

it('drains cold-start archives on mount, then resumes second-instance and picker opens', async () => {
  const project = (id: string): OpenedProject => ({
    id,
    name: id,
    rootPath: '/projects/' + id,
    createdAt: '',
    updatedAt: '',
    resumeSessionId: id + ' & chat',
  });
  let active = project('cold');
  const pending = [active];
  let notify!: (fromLaunch?: boolean) => void;
  const openArchive = vi.fn(async (_temporary = false, fromLaunch = false) => {
    const next = fromLaunch ? pending.shift() : project('picker');
    if (next) active = next;
    return next ?? null;
  });
  window.electron = {
    ...electron,
    projects: {
      ...electron.projects,
      openArchive,
      list: async () => ({ projects: [active], activeProjectId: active.id }),
      onOpenRequested: (listener) => {
        notify = listener;
        return () => {};
      },
    },
  };
  render(
    <MemoryRouter>
      <ProjectProvider>
        <CurrentProject />
      </ProjectProvider>
    </MemoryRouter>
  );
  expect(await screen.findByText('cold/pair?resumeSessionId=cold%20%26%20chat')).toBeVisible();
  pending.push(project('second'));
  await act(async () => notify(true));
  expect(await screen.findByText('second/pair?resumeSessionId=second%20%26%20chat')).toBeVisible();
  expect(openArchive.mock.calls.every(([, fromLaunch]) => fromLaunch === true)).toBe(true);
  await act(async () => notify());
  expect(await screen.findByText('picker/pair?resumeSessionId=picker%20%26%20chat')).toBeVisible();
  expect(openArchive.mock.calls.filter(([, fromLaunch]) => !fromLaunch)).toHaveLength(1);
});
