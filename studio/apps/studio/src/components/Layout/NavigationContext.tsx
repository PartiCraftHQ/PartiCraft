import React, {
  createContext,
  ReactNode,
  useCallback,
  useContext,
  useEffect,
  useState,
} from 'react';
import { NAV_DIMENSIONS } from './constants';

/**
 * When the window is narrower than this many CSS pixels, we auto-collapse
 * the sidebar. The user can re-expand it via the menu button; it will only
 * auto-collapse again if they go below the threshold from above.
 */
const NARROW_WINDOW_THRESHOLD = 700;

export const MIN_NAV_WIDTH = 160;
export const MAX_NAV_WIDTH = 400;

export interface NavigationContextValue {
  isNavExpanded: boolean;
  setIsNavExpanded: (expanded: boolean) => void;
  navWidth: number;
  setNavWidth: (width: number) => void;
}

const NavigationContext = createContext<NavigationContextValue | null>(null);

export const useNavigationContext = () => {
  const context = useContext(NavigationContext);
  if (!context) {
    throw new Error('useNavigationContext must be used within NavigationProvider');
  }
  return context;
};

export const useNavigationContextSafe = () => {
  return useContext(NavigationContext);
};

interface NavigationProviderProps {
  children: ReactNode;
}

export const NavigationProvider: React.FC<NavigationProviderProps> = ({ children }) => {
  // Start expanded on the first paint. Only the width persists across launches.
  const [isNavExpanded, setIsNavExpanded] = useState(true);

  const [navWidth, setNavWidthState] = useState<number>(() => {
    const stored = localStorage.getItem('navigation_width');
    if (stored) {
      const parsed = parseInt(stored, 10);
      if (!isNaN(parsed) && parsed >= MIN_NAV_WIDTH && parsed <= MAX_NAV_WIDTH) {
        return parsed;
      }
    }
    return NAV_DIMENSIONS.NAV_WIDTH;
  });

  const setNavWidth = useCallback((width: number) => {
    const clamped = Math.min(MAX_NAV_WIDTH, Math.max(MIN_NAV_WIDTH, width));
    setNavWidthState(clamped);
    localStorage.setItem('navigation_width', String(clamped));
  }, []);

  useEffect(() => {
    const handleToggleNavigation = () => {
      setIsNavExpanded((expanded) => !expanded);
    };
    window.electron.on('toggle-navigation', handleToggleNavigation);
    return () => {
      window.electron.off('toggle-navigation', handleToggleNavigation);
    };
  }, []);

  // Auto-collapse the sidebar when the window becomes narrow. Track the
  // previous width so we only fire on the downward crossing — the user can
  // re-expand it manually without us fighting them on the next resize.
  useEffect(() => {
    let lastWidth = window.innerWidth;
    const onResize = () => {
      const width = window.innerWidth;
      if (width < NARROW_WINDOW_THRESHOLD && lastWidth >= NARROW_WINDOW_THRESHOLD) {
        setIsNavExpanded(false);
      }
      lastWidth = width;
    };
    window.addEventListener('resize', onResize);
    return () => window.removeEventListener('resize', onResize);
  }, []);

  const value: NavigationContextValue = {
    isNavExpanded,
    setIsNavExpanded,
    navWidth,
    setNavWidth,
  };

  return <NavigationContext.Provider value={value}>{children}</NavigationContext.Provider>;
};
