import { useState } from 'react';
import { useIntl } from '../../i18n';
import { isDefaultField, type Phase } from '../../geometry/nativeFields';
import { AppSelect, type AppSelectOption, type AppSelectProps } from '../ui/AppSelect';

type Props = Omit<AppSelectProps, 'options'> & {
  phase?: Phase;
  options: (AppSelectOption & { fieldKey?: string; showByDefault?: boolean })[];
};

export function ResultFieldSelect({ phase, options, onValueChange, ...props }: Props) {
  const intl = useIntl();
  const [expanded, setExpanded] = useState(false);
  const visible = options.filter(({ value, fieldKey, showByDefault }) =>
    expanded || value === props.value || (showByDefault ?? (!phase || !fieldKey || isDefaultField(phase, fieldKey)))
  );
  if (visible.length < options.length) {
    visible.push({
      value: '__show_all__',
      label: intl.formatMessage({ id: 'mpm.viewer.showAllPhases', defaultMessage: 'Show all' }),
    });
  }
  return <AppSelect {...props} options={visible} onValueChange={(value) => {
    if (value === '__show_all__') setExpanded(true);
    else onValueChange?.(value);
  }} />;
}
