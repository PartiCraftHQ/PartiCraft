import { app, BrowserWindow, ipcMain, Menu, MenuItem } from 'electron';
import { loadRecentDirs } from '../utils/recentDirs';
import type { Settings } from '../utils/settings';
import { getKeyboardShortcuts } from '../utils/settings';
import { getConfiguredPartiCraftLocale } from './settings';
import { createChat, createLauncher, focusWindow } from './windows';
import { quitCoordinator } from './lifecycle';

// =======================================================================
// Native menu localization
// -----------------------------------------------------------------------
// Electron's main process can't use react-intl (which runs in the renderer),
// so the native menu bar is translated here with a small hand-maintained
// dictionary. Use the English label for untranslated menu items.
// =======================================================================

const MENU_TRANSLATIONS_ZH_CN: Record<string, string> = {
  // Top-level
  File: '文件',
  Edit: '编辑',
  View: '视图',
  Window: '窗口',
  Help: '帮助',
  // Context menu
  'Add to dictionary': '添加到词典',
  Cut: '剪切',
  Copy: '复制',
  Paste: '粘贴',
  // Application menu items
  'New Window': '新建窗口',
  Settings: '设置',
  'Find…': '查找…',
  'Find Next': '查找下一个',
  'Find Previous': '查找上一个',
  Find: '查找',
  'New Chat': '新建聊天',
  'New Chat Window': '新建聊天窗口',
  'Open Directory...': '打开目录…',
  'Import Project…': '导入项目…',
  'Import Conversation…': '导入对话…',
  'Export Project…': '导出项目…',
  'Export Conversation…': '导出对话…',
  'Save Project': '保存项目',
  'Recent Directories': '最近的目录',
  'Focus Tianix Window': '聚焦 PartiCraft 窗口',
  'Quick Launcher': '快速启动器',
  'Show Window': '显示窗口',
  'Always on Top': '窗口置顶',
  'Toggle Navigation': '切换导航',
  'About Tianix': '关于 PartiCraft',
  // Electron's default role-based labels we want to translate as well.
  // (The menu role itself still provides the correct behaviour; only the
  // display string is overridden.)
  Undo: '撤销',
  Redo: '重做',
  'Select All': '全选',
  Delete: '删除',
  Speech: '语音',
  Reload: '重新加载',
  'Force Reload': '强制重新加载',
  'Actual Size': '实际大小',
  'Reset Zoom': '重置缩放',
  'Zoom In': '放大',
  'Zoom Out': '缩小',
  'Toggle Full Screen': '切换全屏',
  'Toggle Fullscreen': '切换全屏',
  Minimize: '最小化',
  Close: '关闭',
  'Close Window': '关闭窗口',
  Quit: '退出',
  'Restart PartiCraft': '重启 PartiCraft',
  Exit: '退出',
  'Bring All to Front': '全部置于最前',
  'Emoji & Symbols': '表情符号',
  'Start Dictation…': '开始听写…',
  'Hide Tianix': '隐藏 PartiCraft',
  'Hide Others': '隐藏其他',
  'Show All': '全部显示',
  Services: '服务',
};

const archiveLabels = [
  'Import Project…', 'Import Conversation…', 'Export Project…', 'Export Conversation…',
] as const;
const archiveTranslations: Record<string, [string, string, string, string]> = {
  de: ['Projekt importieren…', 'Chat importieren…', 'Projekt exportieren…', 'Chat exportieren…'],
  es: ['Importar proyecto…', 'Importar conversación…', 'Exportar proyecto…', 'Exportar conversación…'],
  fr: ['Importer un projet…', 'Importer une conversation…', 'Exporter le projet…', 'Exporter la conversation…'],
  hi: ['प्रोजेक्ट आयात करें…', 'चैट आयात करें…', 'प्रोजेक्ट निर्यात करें…', 'चैट निर्यात करें…'],
  id: ['Impor proyek…', 'Impor percakapan…', 'Ekspor proyek…', 'Ekspor percakapan…'],
  it: ['Importa progetto…', 'Importa chat…', 'Esporta progetto…', 'Esporta chat…'],
  ja: ['プロジェクトを読み込む…', '会話を読み込む…', 'プロジェクトを書き出す…', '会話を書き出す…'],
  ko: ['프로젝트 가져오기…', '대화 가져오기…', '프로젝트 내보내기…', '대화 내보내기…'],
  ms: ['Import projek…', 'Import perbualan…', 'Eksport projek…', 'Eksport perbualan…'],
  pt: ['Importar projeto…', 'Importar conversa…', 'Exportar projeto…', 'Exportar conversa…'],
  ru: ['Импорт проекта…', 'Импорт чата…', 'Экспорт проекта…', 'Экспорт чата…'],
  tr: ['Proje içe aktar…', 'Sohbet içe aktar…', 'Projeyi dışa aktar…', 'Sohbeti dışa aktar…'],
  vi: ['Nhập dự án…', 'Nhập cuộc trò chuyện…', 'Xuất dự án…', 'Xuất cuộc trò chuyện…'],
  'zh-tw': ['匯入專案…', '匯入對話…', '匯出專案…', '匯出對話…'],
};

export function detectMenuLocale(): string {
  return getConfiguredPartiCraftLocale() ?? 'en';
}

export function menuT(label: string): string {
  // Normalize underscores to hyphens so POSIX-style tags like "zh_CN" work.
  const lower = detectMenuLocale().replace(/_/g, '-').toLowerCase();
  const isTraditional = /^zh-(hant|tw|hk|mo)\b/.test(lower);
  const isSimplifiedChinese = !isTraditional && (lower === 'zh' || lower.startsWith('zh-'));
  if (isSimplifiedChinese) {
    return (MENU_TRANSLATIONS_ZH_CN[label] ?? label).replace(/\bTianix\b/g, 'PartiCraft');
  }
  const command = archiveLabels.findIndex((entry) => entry === label);
  if (command >= 0) {
    const language = isTraditional ? 'zh-tw' : lower.split('-')[0];
    return archiveTranslations[language]?.[command] ?? label;
  }
  return label.replace(/\bTianix\b/g, 'PartiCraft');
}

/**
 * Recursively translate `label` on every item in the given menu, including nested submenus.
 * Electron's default application menu comes with English labels that are not otherwise
 * configurable, so we post-process them here before calling `Menu.setApplicationMenu`.
 */
function translateMenuLabels(items: MenuItem[]): void {
  for (const item of items) {
    if (item.label) {
      const translated = menuT(item.label);
      if (translated !== item.label) {
        // MenuItem.label is a writable property on the main-process side, even though
        // the TS type sometimes claims otherwise. Cast through unknown for safety.
        (item as unknown as { label: string }).label = translated;
      }
    }
    if (item.submenu && item.submenu.items) {
      translateMenuLabels(item.submenu.items);
    }
  }
}

const buildRecentFilesMenu = () => {
  const recentDirs = loadRecentDirs();
  return recentDirs.map((dir) => ({
    label: dir,
    click: async () => {
      await createChat(app, { dir });
    },
  }));
};

export function installApplicationMenu(settings: Settings) {
  const menu = Menu.getApplicationMenu();

  const shortcuts = getKeyboardShortcuts(settings);

  const appMenu = menu?.items.find((item) => ['Tianix', 'PartiCraft'].includes(item.label));
  if (appMenu?.submenu) {
    appMenu.submenu.insert(1, new MenuItem({ type: 'separator' }));
    if (shortcuts.settings) {
      appMenu.submenu.insert(
        1,
        new MenuItem({
          label: menuT('Settings'),
          accelerator: shortcuts.settings,
          click() {
            const focusedWindow = BrowserWindow.getFocusedWindow();
            if (focusedWindow) focusedWindow.webContents.send('set-view', 'settings');
          },
        })
      );
    }
    appMenu.submenu.insert(1, new MenuItem({ type: 'separator' }));
  }

  const editMenu = menu?.items.find((item) => item.label === 'Edit');
  if (editMenu?.submenu) {
    const selectAllIndex = editMenu.submenu.items.findIndex((item) => item.label === 'Select All');

    const findSubmenu = Menu.buildFromTemplate([
      {
        label: menuT('Find…'),
        accelerator: shortcuts.find || undefined,
        click() {
          const focusedWindow = BrowserWindow.getFocusedWindow();
          if (focusedWindow) focusedWindow.webContents.send('find-command');
        },
      },
      {
        label: menuT('Find Next'),
        accelerator: shortcuts.findNext || undefined,
        click() {
          const focusedWindow = BrowserWindow.getFocusedWindow();
          if (focusedWindow) focusedWindow.webContents.send('find-next');
        },
      },
      {
        label: menuT('Find Previous'),
        accelerator: shortcuts.findPrevious || undefined,
        click() {
          const focusedWindow = BrowserWindow.getFocusedWindow();
          if (focusedWindow) focusedWindow.webContents.send('find-previous');
        },
      },
    ]);

    editMenu.submenu.insert(
      selectAllIndex + 1,
      new MenuItem({
        label: menuT('Find'),
        submenu: findSubmenu,
      })
    );
  }

  const fileMenu = menu?.items.find((item) => item.label === 'File');

  if (fileMenu?.submenu) {
    const quitIndex = fileMenu.submenu.items.findIndex(
      (item) => String(item.role).toLowerCase() === 'quit'
    );
    fileMenu.submenu.insert(
      quitIndex < 0 ? fileMenu.submenu.items.length : quitIndex,
      new MenuItem({
        id: 'particraft-restart',
        label: menuT('Restart PartiCraft'),
        click: () => {
          void quitCoordinator.request('restart');
        },
      })
    );
    // Use a counter to track the actual insertion index
    let menuIndex = 0;

    if (shortcuts.newChat) {
      fileMenu.submenu.insert(
        menuIndex++,
        new MenuItem({
          label: menuT('New Chat'),
          accelerator: shortcuts.newChat,
          click() {
            const focusedWindow = BrowserWindow.getFocusedWindow();
            if (focusedWindow) focusedWindow.webContents.send('set-view', '');
          },
        })
      );
    }

    if (shortcuts.newChatWindow) {
      fileMenu.submenu.insert(
        menuIndex++,
        new MenuItem({
          label: menuT('New Chat Window'),
          accelerator: shortcuts.newChatWindow,
          click() {
            ipcMain.emit('create-chat-window');
          },
        })
      );
    }

    fileMenu.submenu.insert(
      menuIndex++,
      new MenuItem({
        label: menuT('Import Project…'),
        accelerator: shortcuts.openDirectory ?? undefined,
        click: () => BrowserWindow.getFocusedWindow()?.webContents.send('mpm-open-project'),
      })
    );
    fileMenu.submenu.insert(
      menuIndex++,
      new MenuItem({
        label: menuT('Save Project'),
        accelerator: 'CmdOrCtrl+S',
        click: () => BrowserWindow.getFocusedWindow()?.webContents.send('particraft-save-project'),
      })
    );

    for (const [label, action] of [
      ['Import Conversation…', 'importConversation'],
      ['Export Project…', 'exportProject'],
      ['Export Conversation…', 'exportConversation'],
    ] as const) {
      fileMenu.submenu.insert(menuIndex++, new MenuItem({
        label: menuT(label),
        click: () => BrowserWindow.getFocusedWindow()?.webContents.send('particraft-archive', action),
      }));
    }
    const recentFilesSubmenu = buildRecentFilesMenu();
    if (recentFilesSubmenu.length > 0) {
      fileMenu.submenu.insert(
        menuIndex++,
        new MenuItem({
          label: menuT('Recent Directories'),
          submenu: recentFilesSubmenu,
        })
      );
    }

    fileMenu.submenu.insert(menuIndex, new MenuItem({ type: 'separator' }));

    if (shortcuts.focusWindow) {
      fileMenu.submenu.append(
        new MenuItem({
          label: menuT('Focus Tianix Window'),
          accelerator: shortcuts.focusWindow,
          click() {
            focusWindow();
          },
        })
      );
    }

    if (shortcuts.quickLauncher) {
      fileMenu.submenu.append(
        new MenuItem({
          label: menuT('Quick Launcher'),
          accelerator: shortcuts.quickLauncher,
          click() {
            createLauncher();
          },
        })
      );
    }
  }

  if (menu) {
    let windowMenu = menu.items.find((item) => item.label === 'Window');

    if (!windowMenu) {
      windowMenu = new MenuItem({
        label: menuT('Window'),
        submenu: Menu.buildFromTemplate([]),
      });

      const helpMenuIndex = menu.items.findIndex((item) => item.label === 'Help');
      if (helpMenuIndex >= 0) {
        menu.items.splice(helpMenuIndex, 0, windowMenu);
      } else {
        menu.items.push(windowMenu);
      }
    }

    if (windowMenu.submenu) {
      if (shortcuts.alwaysOnTop) {
        windowMenu.submenu.append(
          new MenuItem({
            label: menuT('Always on Top'),
            type: 'checkbox',
            accelerator: shortcuts.alwaysOnTop,
            click(menuItem) {
              const focusedWindow = BrowserWindow.getFocusedWindow();
              if (focusedWindow) {
                const isAlwaysOnTop = menuItem.checked;

                focusedWindow.setAlwaysOnTop(isAlwaysOnTop);

                console.log(
                  `[Main] Set always-on-top to ${isAlwaysOnTop} for window ${focusedWindow.id}`
                );
              }
            },
          })
        );
      }
    }

    const viewMenu = menu.items.find((item) => item.label === 'View');
    if (viewMenu?.submenu && shortcuts.toggleNavigation) {
      viewMenu.submenu.append(new MenuItem({ type: 'separator' }));
      viewMenu.submenu.append(
        new MenuItem({
          label: menuT('Toggle Navigation'),
          accelerator: shortcuts.toggleNavigation,
          click() {
            const focusedWindow = BrowserWindow.getFocusedWindow();
            if (focusedWindow) {
              focusedWindow.webContents.send('toggle-navigation');
            }
          },
        })
      );
    }
  }

  if (menu) {
    let helpMenu = menu.items.find((item) => item.label === 'Help');

    // If Help menu doesn't exist, create it and add it to the menu
    if (!helpMenu) {
      helpMenu = new MenuItem({
        label: menuT('Help'),
        submenu: Menu.buildFromTemplate([]), // Start with an empty submenu
      });
      // Find a reasonable place to insert the Help menu, usually near the end
      const insertIndex = menu.items.length > 0 ? menu.items.length - 1 : 0;
      menu.items.splice(insertIndex, 0, helpMenu);
    }

    // Ensure the Help menu has a submenu before appending
    if (helpMenu.submenu) {
      // Add a separator before the About item if the submenu is not empty
      if (helpMenu.submenu.items.length > 0) {
        helpMenu.submenu.append(new MenuItem({ type: 'separator' }));
      }

      // Create the About PartiCraft menu item with a submenu
      const aboutPartiCraftMenuItem = new MenuItem({
        label: menuT('About Tianix'),
        submenu: Menu.buildFromTemplate([]), // Start with an empty submenu for About
      });

      // Add the Version menu item (display only) to the About PartiCraft submenu
      if (aboutPartiCraftMenuItem.submenu) {
        aboutPartiCraftMenuItem.submenu.append(
          new MenuItem({
            label: `版本 ${app.getVersion()}`,
            enabled: false,
          })
        );
      }

      helpMenu.submenu.append(aboutPartiCraftMenuItem);
    }
  }

  if (menu) {
    // Translate labels (including Electron's default top-level entries
    // File/Edit/View/Window/Help and submenu items populated by roles) before
    // installing the menu. Called last so the lookups above that match on the
    // English labels still succeed.
    translateMenuLabels(menu.items);
    // MenuItem.submenu cannot be replaced in place. Recreate parent items so
    // Electron's default viewMenu cannot restore its developer-tools entry.
    const productMenuItems = (items: MenuItem[]): MenuItem[] =>
      items
        .filter((item) => String(item.role).toLowerCase() !== 'toggledevtools')
        .map((item) =>
          item.submenu
            ? new MenuItem({
                label: item.label,
                type: item.type,
                role: String(item.role).toLowerCase() === 'viewmenu' ? undefined : item.role,
                enabled: item.enabled,
                visible: item.visible,
                submenu: Menu.buildFromTemplate(productMenuItems(item.submenu.items)),
              })
            : item
        );
    Menu.setApplicationMenu(
      Menu.buildFromTemplate(
        productMenuItems(menu.items).filter(
          (item) => item.role !== 'editMenu' && !['Edit', '编辑'].includes(item.label)
        )
      )
    );
  }
}
