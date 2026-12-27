import { expect, it } from 'vitest';
import { SUPPORTED_LOCALES } from '../i18n';
import { projectMessages } from './messages';

it.each(SUPPORTED_LOCALES)('localizes project dialogs and navigation in %s', async (locale) => {
  const catalog = (await import(`../i18n/messages/${locale}.json`)).default;
  for (const { id, defaultMessage } of Object.values(projectMessages)) {
    const label = catalog[id]?.defaultMessage;
    expect(label, id).toBeTruthy();
    if (locale === 'en') expect(label).toBe(defaultMessage);
    else if (locale === 'zh-TW') expect(label).not.toMatch(/[项称选夹对话径开无临导输请]/);
    else if (locale !== 'zh-CN') {
      expect(label).not.toMatch(/项目|文件夹|工作路径|取消|对话|打开|请输入/);
      if (locale !== 'ja') expect(label).not.toMatch(/\p{Script=Han}/u);
    }
  }
});
