import React from 'react';

export const MainPanelLayout: React.FC<{
  children: React.ReactNode;
  removeTopPadding?: boolean;
  backgroundColor?: string;
}> = ({ children, removeTopPadding = false, backgroundColor = 'bg-transparent' }) => {
  return (
    // Fill the content area below the native title bar; h-dvh overflowed it
    // by the title-bar height and clipped the bottom composer.
    <div className="h-full min-h-0">
      {/* Padding top matches the app toolbar drag area height - can be removed for full bleed */}
      <div
        className={`flex flex-col ${backgroundColor} flex-1 min-w-0 h-full min-h-0 ${removeTopPadding ? '' : 'pt-[32px]'}`}
      >
        {children}
      </div>
    </div>
  );
};
