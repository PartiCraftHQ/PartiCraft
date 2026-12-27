const storageKey = (provider: string) => `particraft.hiddenModels.${provider}`;

export function hiddenModels(provider: string): Set<string> {
  try {
    const list: unknown = JSON.parse(localStorage.getItem(storageKey(provider)) || '[]');
    return new Set(
      Array.isArray(list) ? list.filter((v): v is string => typeof v === 'string') : []
    );
  } catch {
    return new Set();
  }
}

export function setModelVisible(provider: string, model: string, visible: boolean) {
  const hidden = hiddenModels(provider);
  if (visible) hidden.delete(model);
  else hidden.add(model);
  localStorage.setItem(storageKey(provider), JSON.stringify([...hidden]));
  return hidden;
}
