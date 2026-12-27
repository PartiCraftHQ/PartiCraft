import { describe, expect, it } from 'vitest';
import { TaskbarCompletions } from './taskbarState';

describe('unreviewed completed tasks', () => {
  it('counts distinct completions and clears only the viewed conversation', () => {
    const state = new TaskbarCompletions();
    state.view(1, 'A', true);
    state.complete(1, 'A', 'run-a', true);
    expect(state.count).toBe(0);
    state.complete(1, 'B', 'run-b', true);
    state.complete(1, 'B', 'run-b', true);
    state.complete(2, 'C', 'run-c', false);
    expect(state.count).toBe(2);
    state.view(1, 'B', true);
    expect(state.count).toBe(1);
    state.focus(2);
    expect(state.count).toBe(1);
    state.view(2, 'C', true);
    expect(state.count).toBe(0);
    state.complete(2, 'C', 'run-c', false);
    expect(state.count).toBe(0);
  });
  it('keeps background completions until their conversation is focused', () => {
    const state = new TaskbarCompletions();
    state.view(1, 'A', false);
    state.complete(1, 'A', 'first', false);
    state.complete(1, 'A', 'second', false);
    expect(state.count).toBe(2);
    state.view(1, null, true);
    state.focus(1);
    expect(state.count).toBe(2);
    state.view(1, 'A', false);
    state.focus(1);
    expect(state.count).toBe(0);
  });
});
