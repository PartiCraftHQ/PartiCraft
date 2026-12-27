import { useContext, useEffect, useMemo, useRef, useState } from 'react';
import { defineMessages, useIntl } from '../i18n';
import { ProjectFileSessionVisibleContext } from '../projects/ProjectFileContext';

const i18n = defineMessages({
  label: { id: 'toolAudioResult.label', defaultMessage: 'Audio result' },
  unavailable: {
    id: 'toolAudioResult.unavailable',
    defaultMessage: 'This audio could not be played.',
  },
});

export default function ToolAudioResult({ data, mimeType }: { data: string; mimeType: string }) {
  const intl = useIntl();
  const visible = useContext(ProjectFileSessionVisibleContext);
  const audioRef = useRef<HTMLAudioElement>(null);
  const [unavailable, setUnavailable] = useState(false);
  const source = useMemo(() => `data:${mimeType};base64,${data}`, [data, mimeType]);

  useEffect(() => {
    const audio = audioRef.current;
    if (!audio) return;
    setUnavailable(false);
    // Set the next source after the previous effect releases its media. Removing
    // src in that cleanup must not erase React's already-updated next source.
    audio.setAttribute('src', source);
    return () => {
      audio.pause();
      audio.removeAttribute('src');
      audio.load();
    };
  }, [source]);

  useEffect(() => {
    if (!visible) audioRef.current?.pause();
  }, [visible]);

  return (
    <div className="space-y-2">
      <audio
        ref={audioRef}
        controls
        preload="none"
        aria-label={intl.formatMessage(i18n.label)}
        className="block w-full max-w-full rounded-md"
        onError={() => setUnavailable(true)}
      />
      {unavailable && (
        <p role="alert" className="text-xs text-text-secondary">
          {intl.formatMessage(i18n.unavailable)}
        </p>
      )}
    </div>
  );
}
