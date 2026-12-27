/** @vitest-environment jsdom */
import { act, fireEvent, render } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { SimulationShowcase } from './SimulationShowcase';
const theme = vi.hoisted(() => ({ resolvedThemeId: 'light' }));
vi.mock('../../contexts/ThemeContext', () => ({ useTheme: () => theme }));
beforeEach(() => {
  theme.resolvedThemeId = 'light';
  vi.stubGlobal('matchMedia', vi.fn());
  vi.spyOn(HTMLMediaElement.prototype, 'play').mockResolvedValue();
  vi.spyOn(HTMLMediaElement.prototype, 'pause').mockImplementation(() => {});
  vi.spyOn(window, 'matchMedia').mockReturnValue({
    matches: false,
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  } as unknown as MediaQueryList);
  vi.stubGlobal(
    'IntersectionObserver',
    class {
      observe() {}
      disconnect() {}
    }
  );
});
afterEach(() => {
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});
describe('approved simulation gallery', () => {
  const testVideos = {
    'shear-light-approved.webm': '/assets/showcase/shear-light-approved.webm',
    'shear-dark-approved.webm': '/assets/showcase/shear-dark-approved.webm',
    'wake-light-approved.webm': '/assets/showcase/wake-light-approved.webm',
    'wake-dark-approved.webm': '/assets/showcase/wake-dark-approved.webm',
  } as const;

  it('uses theme-specific renders and advances both caption and indicator', () => {
    const view = render(
      <IntlTestWrapper>
        <SimulationShowcase videoSources={testVideos} />
      </IntlTestWrapper>
    );
    const video = () => view.container.querySelector('video')!;
    expect(video().getAttribute('src')).toContain('shear-light-approved');
    fireEvent.loadedData(video());
    fireEvent.ended(video());
    expect(video().getAttribute('src')).toContain('wake-light-approved');
    expect(
      view.getByRole('button', { name: 'Flow past a cylinder' }).getAttribute('aria-pressed')
    ).toBe('true');
    theme.resolvedThemeId = 'dark';
    view.rerender(
      <IntlTestWrapper>
        <SimulationShowcase videoSources={testVideos} />
      </IntlTestWrapper>
    );
    expect(video().getAttribute('src')).toContain('wake-dark-approved');
  });
  it('fades before manual selection and resumes the sequence', async () => {
    vi.useFakeTimers();
    const view = render(
      <IntlTestWrapper>
        <SimulationShowcase videoSources={testVideos} />
      </IntlTestWrapper>
    );
    fireEvent.click(view.getByRole('button', { name: 'Flow past a cylinder' }));
    expect(view.container.querySelector('.is-switching')).toBeTruthy();
    await act(async () => {
      await vi.advanceTimersByTimeAsync(180);
    });
    expect(view.container.querySelector('figure')?.dataset.case).toBe('1');
    fireEvent.ended(view.container.querySelector('video')!);
    expect(view.container.querySelector('figure')?.dataset.case).toBe('0');
  });
  it('does not turn a cancelled previous playback into a poster fallback', async () => {
    vi.useFakeTimers();
    let rejectOld: (reason: unknown) => void = () => {};
    vi.mocked(HTMLMediaElement.prototype.play).mockImplementationOnce(
      () =>
        new Promise<void>((_, reject) => {
          rejectOld = reject;
        })
    );
    const view = render(
      <IntlTestWrapper>
        <SimulationShowcase videoSources={testVideos} />
      </IntlTestWrapper>
    );
    fireEvent.loadedData(view.container.querySelector('video')!);
    fireEvent.click(view.getByRole('button', { name: 'Flow past a cylinder' }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(180);
    });
    await act(async () => {
      rejectOld(new DOMException('Source changed', 'AbortError'));
    });
    expect(view.container.querySelector('video')?.getAttribute('src')).toContain(
      'wake-light-approved'
    );
    fireEvent.loadedData(view.container.querySelector('video')!);
    expect(view.container.querySelector('img')).toBeNull();
  });

  it('invokes onTryCase with the active showcase clip id when Try in PartiCraft is clicked', async () => {
    vi.useFakeTimers();
    const onTryCase = vi.fn();
    const view = render(
      <IntlTestWrapper>
        <SimulationShowcase onTryCase={onTryCase} videoSources={testVideos} />
      </IntlTestWrapper>
    );
    fireEvent.click(view.getByTestId('showcase-try-button'));
    expect(onTryCase).toHaveBeenCalledWith('shear');
    fireEvent.click(view.getByRole('button', { name: 'Flow past a cylinder' }));
    await act(async () => {
      await vi.advanceTimersByTimeAsync(180);
    });
    fireEvent.click(view.getByTestId('showcase-try-button'));
    expect(onTryCase).toHaveBeenLastCalledWith('wake');
  });

  it('degrades cleanly to the static webp poster without rendering an empty video when webm assets are absent', () => {
    const view = render(
      <IntlTestWrapper>
        <SimulationShowcase videoSources={{}} />
      </IntlTestWrapper>
    );
    expect(view.container.querySelector('video')).toBeNull();
    const posterImg = view.container.querySelector('img');
    expect(posterImg).not.toBeNull();
    expect(posterImg?.getAttribute('src')).toContain('shear-light-approved');

    theme.resolvedThemeId = 'dark';
    view.rerender(
      <IntlTestWrapper>
        <SimulationShowcase videoSources={{}} />
      </IntlTestWrapper>
    );
    expect(view.container.querySelector('video')).toBeNull();
    expect(view.container.querySelector('img')?.getAttribute('src')).toContain(
      'shear-dark-approved'
    );
  });
});
