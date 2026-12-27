import React from 'react';
import { cn } from '../utils';

/**
 * Shared visual wrapper for the ChatInput.
 *
 * Both the Hub (empty-chat landing) and the BaseChat (active session)
 * present ChatInput as a floating rounded outlined card on the canvas.
 * Centralizing it here keeps the look in sync and gives a single place
 * to tweak the recipe.
 */
export const ChatInputCard: React.FC<{
  className?: string;
  welcomeDemo?: boolean;
  children: React.ReactNode;
}> = ({ className, welcomeDemo = false, children }) => (
  <div
    data-welcome-demo={welcomeDemo ? 'true' : undefined}
    className={cn(
      // Popovers in the bottom action row open above the card. Let them escape
      // the visual wrapper instead of clipping them at the input's top edge.
      'pc-composer relative rounded-[22px] overflow-visible',
      welcomeDemo && 'pc-composer-welcome',
      className
    )}
  >
    {welcomeDemo ? (
      <>
        <div aria-hidden="true" className="pc-composer-glass-tray" />
        <div aria-hidden="true" className="pc-composer-core-surface" />
        <div className="relative z-[2]">{children}</div>
        <div aria-hidden="true" className="pc-composer-ring" />
      </>
    ) : (
      children
    )}
  </div>
);
