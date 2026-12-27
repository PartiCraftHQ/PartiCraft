import type { View } from '../../../utils/navigationUtils';
import { ProviderList } from '../providers/ProviderSettingsPage';
import ResetProviderSection from '../reset_provider/ResetProviderSection';

export default function ModelsSection({ setView }: { setView: (view: View) => void }) {
  return (
    <section id="models" className="space-y-4">
      <ProviderList />
      <ResetProviderSection setView={setView} />
    </section>
  );
}
