import type Model from '../components/settings/models/modelInterface';

const STORAGE_KEY = 'particraft.window-model-selection';

function parseSelection(raw: string | null): Model | null {
  try {
    const value = JSON.parse(raw ?? 'null');
    return value &&
      typeof value.name === 'string' &&
      value.name &&
      typeof value.provider === 'string' &&
      value.provider
      ? {
          name: value.name,
          provider: value.provider,
          ...(typeof value.reasoning === 'boolean' ? { reasoning: value.reasoning } : {}),
          ...(typeof value.request_params?.thinking_effort === 'string'
            ? { request_params: { thinking_effort: value.request_params.thinking_effort } }
            : {}),
        }
      : null;
  } catch {
    return null;
  }
}

function restoredSelection(): Model | null {
  try {
    const windowSelection = parseSelection(globalThis.sessionStorage.getItem(STORAGE_KEY));
    if (windowSelection) return windowSelection;
  } catch {
    // Fall back to persisted localStorage when sessionStorage is unavailable.
  }
  try {
    return parseSelection(globalThis.localStorage.getItem(STORAGE_KEY));
  } catch {
    return null;
  }
}

// Keep the last explicit choice in this window across new conversations and
// renderer reloads, while also backing it up to localStorage so a freshly
// launched window after app restart inherits the user's latest choice.
let selection: Model | null = restoredSelection();
const listeners = new Set<() => void>();

export const getNewChatModel = () => selection;
export const subscribeNewChatModel = (listener: () => void) => {
  listeners.add(listener);
  return () => {
    listeners.delete(listener);
  };
};

export function setNewChatModel(model: Model | null) {
  selection = model;
  const serialized = model
    ? JSON.stringify({
        name: model.name,
        provider: model.provider,
        ...(model.reasoning !== undefined ? { reasoning: model.reasoning } : {}),
        ...(model.request_params?.thinking_effort
          ? { request_params: { thinking_effort: model.request_params.thinking_effort } }
          : {}),
      })
    : null;
  try {
    if (serialized) globalThis.sessionStorage.setItem(STORAGE_KEY, serialized);
    else globalThis.sessionStorage.removeItem(STORAGE_KEY);
  } catch {
    // Storage availability must not undo a successful provider/model switch.
  }
  try {
    if (serialized) globalThis.localStorage.setItem(STORAGE_KEY, serialized);
    else globalThis.localStorage.removeItem(STORAGE_KEY);
  } catch {
    // Storage availability must not undo a successful provider/model switch.
  }
  listeners.forEach((listener) => listener());
}
