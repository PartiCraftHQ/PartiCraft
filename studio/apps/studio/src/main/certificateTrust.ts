import { app, session } from 'electron';
import { Buffer } from 'node:buffer';
import { installBackendCertificateVerifiers } from '../backendCertificateVerifier';
import { appConfig } from './configuration';
import { getConfiguredPartiCraftLocale } from './settings';

// Certificate trust for active backend leases. Renderer requests and
// main-process net.fetch both pin to the exact cert fingerprint. Each backend
// lease owns a trust record so old windows keep working after settings change.
interface BackendCertificateTrust {
  hostname: string;
  fingerprint: string | null;
}

export interface BackendCertificateTrustRegistration {
  trust: BackendCertificateTrust;
  release: () => void;
}

const trustedBackendCertificates = new Set<BackendCertificateTrust>();

function normalizeHostname(hostname: string): string {
  return hostname.toLowerCase();
}

export function normalizeFingerprint(fp: string): string {
  if (fp.startsWith('sha256/')) {
    const b64 = fp.slice('sha256/'.length);
    const buf = Buffer.from(b64, 'base64');
    return Array.from(buf)
      .map((b) => b.toString(16).padStart(2, '0'))
      .join(':')
      .toUpperCase();
  }
  return fp.toUpperCase();
}

export function trustBackendCertificate(
  hostname: string,
  fingerprint: string | null
): BackendCertificateTrustRegistration {
  const trust: BackendCertificateTrust = {
    hostname: normalizeHostname(hostname),
    fingerprint: fingerprint ? normalizeFingerprint(fingerprint) : null,
  };
  trustedBackendCertificates.add(trust);
  return {
    trust,
    release: () => {
      trustedBackendCertificates.delete(trust);
    },
  };
}

function getBackendCertificateTrusts(hostname: string): BackendCertificateTrust[] {
  const normalizedHostname = normalizeHostname(hostname);
  return [...trustedBackendCertificates].filter((trust) => trust.hostname === normalizedHostname);
}

function verifyBackendCertificate(hostname: string, fingerprint: string): boolean {
  const normalizedFingerprint = normalizeFingerprint(fingerprint);
  const trusts = getBackendCertificateTrusts(hostname);
  if (trusts.length === 0) {
    return false;
  }

  if (trusts.some((trust) => trust.fingerprint === normalizedFingerprint)) {
    return true;
  }

  const tofuTrust = trusts.find((trust) => trust.fingerprint === null);
  if (tofuTrust) {
    // TOFU: pin the certificate from the first successful handshake.
    tofuTrust.fingerprint = normalizedFingerprint;
    return true;
  }

  return false;
}

function isTrustedHost(hostname: string): boolean {
  return getBackendCertificateTrusts(hostname).length > 0;
}

export function registerCertificateHandlers() {
  // Renderer requests: pin to the exact cert once known.
  app.on('certificate-error', (event, _webContents, url, _error, certificate, callback) => {
    const parsed = new URL(url);
    if (!isTrustedHost(parsed.hostname)) {
      callback(false);
      return;
    }

    event.preventDefault();
    callback(verifyBackendCertificate(parsed.hostname, certificate.fingerprint));
  });

  app.whenReady().then(() => {
    const configuredLocale = getConfiguredPartiCraftLocale();
    appConfig.PARTICRAFT_LOCALE = configuredLocale;
  });

  // Main-process net.fetch and renderer WebSockets: pin to the exact cert once known.
  app.whenReady().then(() => {
    installBackendCertificateVerifiers(
      [session.defaultSession, session.fromPartition('persist:particraft')],
      {
        has: isTrustedHost,
        verify: verifyBackendCertificate,
      }
    );
  });
}
