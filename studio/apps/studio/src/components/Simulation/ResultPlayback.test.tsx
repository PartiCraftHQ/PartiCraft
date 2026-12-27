import { act, cleanup, fireEvent, render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { IntlTestWrapper } from '../../i18n/test-utils';
import { ResultPlayback } from './ResultPlayback';

afterEach(() => {
  cleanup();
  vi.useRealTimers();
});

describe('result playback', () => {
  it('waits for loaded frames, advances in order and pauses without losing position', () => {
    vi.useFakeTimers();
    const change = vi.fn();
    const view = (index: number, ready: boolean) => (
      <ResultPlayback count={21} index={index} ready={ready} onChange={change} />
    );
    const { rerender } = render(view(0, false), { wrapper: IntlTestWrapper });
    fireEvent.click(screen.getByRole('button', { name: 'Play' }));
    act(() => vi.advanceTimersByTime(5000));
    expect(change).not.toHaveBeenCalled();
    rerender(view(0, true));
    act(() => vi.advanceTimersByTime(180));
    expect(change).toHaveBeenLastCalledWith(1);
    rerender(view(1, false));
    act(() => vi.advanceTimersByTime(5000));
    expect(change).toHaveBeenCalledTimes(1);
    rerender(view(1, true));
    fireEvent.click(screen.getByRole('button', { name: 'Pause' }));
    act(() => vi.advanceTimersByTime(1000));
    expect(change).toHaveBeenCalledTimes(1);
  });

  it('deducts read and draw time without skipping overdue frames', () => {
    vi.useFakeTimers();
    const change = vi.fn();
    const view = (index: number, ready: boolean) =>
      <ResultPlayback count={49} index={index} ready={ready} onChange={change} />;
    const { rerender } = render(view(0, true), { wrapper: IntlTestWrapper });
    fireEvent.click(screen.getByRole('button', { name: 'Play' }));
    act(() => vi.advanceTimersByTime(180));
    expect(change).toHaveBeenLastCalledWith(1);
    rerender(view(1, false));
    act(() => vi.advanceTimersByTime(150));
    rerender(view(1, true));
    act(() => vi.advanceTimersByTime(30));
    expect(change).toHaveBeenLastCalledWith(2);
    rerender(view(2, false));
    act(() => vi.advanceTimersByTime(800));
    expect(change).toHaveBeenCalledTimes(2);
    rerender(view(2, true));
    act(() => vi.advanceTimersByTime(1));
    expect(change).toHaveBeenLastCalledWith(3);
  });

  it('restarts at the last frame and stops on explicit first/last seeks', () => {
    vi.useFakeTimers();
    const change = vi.fn();
    const { rerender } = render(<ResultPlayback count={21} index={20} ready onChange={change} />, {
      wrapper: IntlTestWrapper,
    });
    fireEvent.click(screen.getByRole('button', { name: 'Play' }));
    expect(change).toHaveBeenLastCalledWith(0);
    rerender(<ResultPlayback count={21} index={0} ready onChange={change} />);
    fireEvent.click(screen.getByRole('button', { name: 'Last frame' }));
    expect(change).toHaveBeenLastCalledWith(20);
    expect(screen.getByRole('button', { name: 'Play' })).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: 'First frame' }));
    expect(change).toHaveBeenLastCalledWith(0);
    act(() => vi.advanceTimersByTime(500));
    expect(change).toHaveBeenCalledTimes(3);
  });

  it('opens export settings and locks playback controls while exporting', async () => {
    const exportVideo = vi.fn(() => Promise.resolve());
    const { rerender } = render(
      <ResultPlayback count={3} index={0} ready onChange={vi.fn()} onExport={exportVideo} />,
      { wrapper: IntlTestWrapper }
    );
    fireEvent.click(screen.getByRole('button', { name: 'Export video' }));
    expect(screen.getByRole('dialog')).toBeVisible();
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Export' }));
    });
    expect(exportVideo).toHaveBeenCalledWith('webm', 1, 'source');
    rerender(
      <ResultPlayback
        count={3}
        index={0}
        ready
        onChange={vi.fn()}
        onExport={exportVideo}
        exporting
      />
    );
    expect(screen.getByRole('button', { name: 'Export video' })).toBeDisabled();
    expect(screen.getByRole('slider')).toBeDisabled();
  });

  it('accepts a manually entered export speed within the supported range', async () => {
    const exportVideo = vi.fn(() => Promise.resolve());
    render(<ResultPlayback count={3} index={0} ready onChange={vi.fn()} onExport={exportVideo} />, {
      wrapper: IntlTestWrapper,
    });
    fireEvent.click(screen.getByRole('button', { name: 'Export video' }));
    fireEvent.change(screen.getByRole('spinbutton', { name: 'Playback speed' }), {
      target: { value: '10' },
    });
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Export' }));
    });
    expect(exportVideo).toHaveBeenCalledWith('webm', 10, 'source');
  });

  it('passes the selected output resolution to the exporter', async () => {
    const exportVideo = vi.fn(() => Promise.resolve());
    render(<ResultPlayback count={3} index={0} ready onChange={vi.fn()} onExport={exportVideo} />, {
      wrapper: IntlTestWrapper,
    });
    fireEvent.click(screen.getByRole('button', { name: 'Export video' }));
    fireEvent.click(screen.getByRole('radio', { name: '720p' }));
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: 'Export' }));
    });
    expect(exportVideo).toHaveBeenCalledWith('webm', 1, '720');
  });

  it('calls the cancellation handler when the export dialog is closed while busy', () => {
    const cancel = vi.fn();
    const pending = vi.fn(() => new Promise<void>(() => undefined));
    render(
      <ResultPlayback
        count={3}
        index={0}
        ready
        onChange={vi.fn()}
        onExport={pending}
        onCancelExport={cancel}
      />,
      { wrapper: IntlTestWrapper }
    );
    fireEvent.click(screen.getByRole('button', { name: 'Export video' }));
    fireEvent.click(screen.getByRole('button', { name: 'Export' }));
    fireEvent.click(screen.getAllByRole('button', { name: 'Cancel' })[0]);
    expect(cancel).toHaveBeenCalledTimes(1);
  });

  it('supports stepping backward and forward one frame at a time with edge disabling', () => {
    const change = vi.fn();
    const { rerender } = render(
      <ResultPlayback embedded count={4} index={0} ready onChange={change} />,
      { wrapper: IntlTestWrapper }
    );
    expect(screen.getByRole('button', { name: 'Previous frame' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Next frame' })).not.toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Next frame' }));
    expect(change).toHaveBeenLastCalledWith(1);

    rerender(<ResultPlayback embedded count={4} index={3} ready onChange={change} />);
    expect(screen.getByRole('button', { name: 'Next frame' })).toBeDisabled();
    expect(screen.getByRole('button', { name: 'Previous frame' })).not.toBeDisabled();
    fireEvent.click(screen.getByRole('button', { name: 'Previous frame' }));
    expect(change).toHaveBeenLastCalledWith(2);
  });

  it('toggles play and pause via playToggleSignal and restarts when at the last frame', () => {
    const change = vi.fn();
    const { rerender } = render(
      <ResultPlayback embedded count={4} index={3} ready onChange={change} playToggleSignal={0} />,
      { wrapper: IntlTestWrapper }
    );
    expect(screen.getByRole('button', { name: 'Play' })).toBeInTheDocument();

    rerender(
      <ResultPlayback embedded count={4} index={3} ready onChange={change} playToggleSignal={1} />
    );
    expect(change).toHaveBeenLastCalledWith(0);
    expect(screen.getByRole('button', { name: 'Pause' })).toBeInTheDocument();

    rerender(
      <ResultPlayback embedded count={4} index={1} ready onChange={change} playToggleSignal={2} />
    );
    expect(screen.getByRole('button', { name: 'Play' })).toBeInTheDocument();
  });

  it('supports loop playback and categorized video export option controls', () => {
    vi.useFakeTimers();
    const change = vi.fn();
    const onOptions = vi.fn();
    const exportVideo = vi.fn(() => Promise.resolve());
    render(
      <ResultPlayback
        embedded
        count={4}
        index={3}
        ready
        onChange={change}
        onExport={exportVideo}
        onExportOptionsChange={onOptions}
      />,
      { wrapper: IntlTestWrapper }
    );

    const loopBtn = screen.getByRole('button', { name: 'Loop playback' });
    expect(loopBtn).toHaveAttribute('aria-pressed', 'false');
    fireEvent.click(loopBtn);
    expect(loopBtn).toHaveAttribute('aria-pressed', 'true');
    fireEvent.click(screen.getByRole('button', { name: 'Play' }));
    act(() => vi.advanceTimersByTime(180));
    expect(change).toHaveBeenLastCalledWith(0);

    fireEvent.click(screen.getByRole('button', { name: 'Export video' }));
    fireEvent.click(screen.getByRole('button', { name: 'Ping-pong' }));
    expect(onOptions).toHaveBeenLastCalledWith(expect.objectContaining({ sequenceMode: 'pingpong' }));
  });

  it('advances preview frames using the exact S2-GIF-TIMING-V1 delays matching GIF export', () => {
    vi.useFakeTimers();
    const frames = [0.0, 0.1, 0.2, 0.6, 1.0].map((time) => ({ time, time_unit: 's' }));
    const change = vi.fn();
    const view = (index: number) => (
      <ResultPlayback
        embedded
        count={frames.length}
        index={index}
        ready
        frames={frames}
        timeUnit="s"
        onChange={change}
      />
    );
    const { rerender } = render(view(0), { wrapper: IntlTestWrapper });
    fireEvent.click(screen.getByRole('button', { name: 'Loop playback' }));
    fireEvent.click(screen.getByRole('button', { name: 'Play' }));

    // Vector B: expected frame delays = [70, 70, 290, 290, 180] ms
    const expectedDelays = [70, 70, 290, 290, 180];
    expectedDelays.forEach((delay, stepIdx) => {
      act(() => vi.advanceTimersByTime(delay - 1));
      expect(change).toHaveBeenCalledTimes(stepIdx);
      act(() => vi.advanceTimersByTime(1));
      const nextFrame = (stepIdx + 1) % frames.length;
      expect(change).toHaveBeenLastCalledWith(nextFrame);
      rerender(view(nextFrame));
    });
  });
});
