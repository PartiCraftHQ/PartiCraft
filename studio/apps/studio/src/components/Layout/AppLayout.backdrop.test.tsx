import type { ReactNode } from 'react';
import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { afterEach, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../i18n/test-utils';
import {
  resetUiAppearancePreferencesForTests,
  setUiAppearancePreferencesMemory,
} from '../../utils/uiPreferences';
import Hub from '../Hub';
import { AppLayout } from './AppLayout';

vi.mock('../../contexts/ChatContext', () => ({ useChatContext: () => ({ setChat: vi.fn() }) }));
vi.mock('../../jobs/useJobNotifications', () => ({ useJobNotifications: () => {} }));
vi.mock('../../projects/ProjectContext', () => ({
  ProjectProvider: ({ children }: { children: ReactNode }) => children,
  useProject: () => ({ activeProject: null, projects: [], refreshProjects: vi.fn() }),
}));
vi.mock('../../utils/workingDir', () => ({
  getInitialWorkingDir: () => '/tmp',
  getEffectiveWorkingDir: async () => '/tmp',
}));
vi.mock('../ConfigContext', () => ({ useConfig: () => ({ extensionsList: [] }) }));
vi.mock('../ChatInput', () => ({ default: () => null }));
vi.mock('../ChatSessionsContainer', () => ({ default: () => null }));
vi.mock('../Simulation/SimulationWorkspace', () => ({ default: () => null }));
vi.mock('./NavigationPanel', () => ({ Navigation: () => <input aria-label="Search" /> }));

afterEach(() => {
  cleanup();
  vi.unstubAllGlobals();
  resetUiAppearancePreferencesForTests();
  localStorage.clear();
});

it('shares one home canvas through collapse, accessibility changes and route switches', async () => {
  const media = Object.assign(new EventTarget(), { matches: false });
  vi.stubGlobal('matchMedia', (query: string) =>
    query.includes('reduced-transparency') ? media : Object.assign(new EventTarget(), { matches: false })
  );
  const router = createMemoryRouter([{
    element: <AppLayout activeSessions={[]} />,
    children: [
      { path: '/', element: <Hub setView={vi.fn()} draftRef={{ current: '' }} /> },
      ...['pair', 'settings', 'jobs', 'editor'].map((path) => ({ path, element: <div /> })),
    ],
  }]);
  const { container } = render(<IntlTestWrapper><RouterProvider router={router} /></IntlTestWrapper>);
  const wave = () => screen.getByTestId('hub-bg-ambient');
  const shared = () => container.querySelector('[data-shared-backdrop]');
  const first = wave();
  expect(first.parentElement).toBe(shared());
  fireEvent.click(screen.getByRole('button', { name: 'Collapse navigation' }));
  expect(wave()).toBe(first);
  fireEvent.click(screen.getByRole('button', { name: 'Open navigation' }));
  expect(wave()).toBe(first);
  act(() => {
    media.matches = true;
    media.dispatchEvent(new Event('change'));
  });
  expect(shared()).toBeNull();
  expect(wave().parentElement).toBe(screen.getByTestId('project-new-chat'));
  act(() => {
    media.matches = false;
    media.dispatchEvent(new Event('change'));
  });
  expect(wave().parentElement).toBe(shared());
  act(() => { setUiAppearancePreferencesMemory({ transparentSidebar: false }); });
  expect(wave().parentElement).toBe(screen.getByTestId('project-new-chat'));
  act(() => { setUiAppearancePreferencesMemory({ transparentSidebar: true, homePageBackground: 'blank' }); });
  expect(screen.queryByTestId('hub-bg-ambient')).toBeNull();
  act(() => { setUiAppearancePreferencesMemory({ homePageBackground: 'ambient', reduceMotion: true }); });
  expect(wave().parentElement).toBe(shared());
  for (const path of ['/pair', '/settings', '/jobs', '/editor']) {
    await act(() => router.navigate(path));
    expect(shared()).toBeNull();
    expect(screen.queryByTestId('hub-bg-ambient')).toBeNull();
  }
  await act(() => router.navigate('/?projectChat=1'));
  expect(wave().parentElement).toBe(shared());
});
