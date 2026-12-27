import React, { Suspense, lazy } from 'react';
import ReactDOM from 'react-dom/client';
import { IntlProvider } from 'react-intl';
import { ConfigProvider } from './components/ConfigContext';
import { ErrorBoundary } from './components/ErrorBoundary';
import SuspenseLoader from './suspense-loader';
import { applyThemeTokens } from './theme/theme-tokens';
import { currentLocale, currentMessageLocale, loadMessages } from './i18n';
import { installReactTimingCleanup } from './utils/reactTimingCleanup';

// Apply theme tokens to :root before first paint.
applyThemeTokens();

const App = lazy(() => import('./App'));

// Vite re-evaluates this module during development HMR. Reusing the root
// prevents a second createRoot call from corrupting React's ownership of the
// existing DOM container and avoids the renderer crash seen during long Agent
// regression runs.
type RendererWindow = Window & {
  __particraftReactRoot?: ReturnType<typeof ReactDOM.createRoot>;
  __particraftReactTimingCleanup?: () => void;
};

if (import.meta.env.DEV) {
  const rendererWindow = window as RendererWindow;
  rendererWindow.__particraftReactTimingCleanup?.();
  rendererWindow.__particraftReactTimingCleanup = installReactTimingCleanup(
    performance,
    typeof PerformanceObserver === 'undefined' ? undefined : PerformanceObserver
  );
}

let warnedFallbackLocale = false;
function handleIntlError(err: { code: string; message?: string }) {
  if (err.code === 'MISSING_TRANSLATION' && currentLocale !== currentMessageLocale) {
    if (!warnedFallbackLocale) {
      warnedFallbackLocale = true;
      console.warn(
        `[i18n] Locale "${currentLocale}" has no translations; falling back to "${currentMessageLocale}".`
      );
    }
    return;
  }
  console.error(err);
}

(async () => {
  const messages = await loadMessages(currentMessageLocale);

  const rendererWindow = window as RendererWindow;
  const root =
    rendererWindow.__particraftReactRoot ?? ReactDOM.createRoot(document.getElementById('root')!);
  rendererWindow.__particraftReactRoot = root;
  root.render(
    <React.StrictMode>
      <IntlProvider
        locale={currentLocale}
        defaultLocale="en"
        messages={messages}
        onError={handleIntlError}
      >
        <Suspense fallback={SuspenseLoader()}>
          <ConfigProvider>
            <ErrorBoundary>
              <App />
            </ErrorBoundary>
          </ConfigProvider>
        </Suspense>
      </IntlProvider>
    </React.StrictMode>
  );
})();
