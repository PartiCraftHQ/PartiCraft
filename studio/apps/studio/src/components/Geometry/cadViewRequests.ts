import type { CadDocument, CadViewRequest, CadViewTarget } from '../../geometry/precisionCad';

export const VIEW_REQUEST_COLD_START_GRACE_MS = 5000;
const viewKey = (sessionId: string) => 'particraft.cad-view-request.' + sessionId;

// Persist the watermark across tab switches, unmounts and renderer reloads.
// A manual action supersedes all commands already written by the host.
export function markCadInteraction(sessionId: string) {
  try {
    const key = viewKey(sessionId);
    const last = Number(window.sessionStorage.getItem(key));
    window.sessionStorage.setItem(key, String(Math.max(last, Date.now())));
  } catch {
    // Storage may be blocked. Explicit navigation must still work.
  }
}

export function takeCadViewRequest(
  sessionId: string,
  request: CadViewRequest | null | undefined,
  documents: CadDocument[]
): CadViewTarget | null {
  const mode = request?.render_mode;
  const time = request?.created_at_ms;
  if (
    typeof request?.nonce !== 'string' ||
    !request.nonce.trim() ||
    typeof time !== 'number' ||
    !Number.isSafeInteger(time) ||
    Math.abs(Date.now() - time) > VIEW_REQUEST_COLD_START_GRACE_MS ||
    (mode !== 'solid' && mode !== 'wireframe' && mode !== 'section')
  )
    return null;
  const { document_id: documentId, revision } = request;
  if (
    !documents.some(
      (doc) =>
        (documentId === undefined || doc.id === documentId) &&
        (revision === undefined ||
          (Number.isSafeInteger(revision) && revision > 0 && doc.revision >= revision))
    )
  )
    return null;
  try {
    const key = viewKey(sessionId);
    if (
      time <= Number(window.sessionStorage.getItem(key)) ||
      window.sessionStorage.getItem(key + '.nonce') === request.nonce
    )
      return null;
    window.sessionStorage.setItem(key, String(time));
    window.sessionStorage.setItem(key + '.nonce', request.nonce);
  } catch {
    // Without a watermark a refresh could replay the same command.
    return null;
  }
  return { mode, documentId, revision };
}

export function resolveCadTarget(
  documents: CadDocument[],
  target: CadViewTarget,
  currentId?: string
) {
  if (target.documentId) return documents.find((doc) => doc.id === target.documentId);
  if (target.name) {
    const matches = documents.filter((doc) =>
      [doc.name, doc.label, doc.id].some(
        (name) => name?.toLowerCase() === target.name?.toLowerCase()
      )
    );
    if (matches.length === 1) return matches[0];
    if (documents.length !== 1) return undefined;
  }
  return documents.find((doc) => doc.id === currentId) ?? documents.at(-1);
}
