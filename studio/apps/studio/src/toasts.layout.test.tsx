import fs from 'node:fs';
import path from 'node:path';
import { act, cleanup, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ToastContainer, toast } from 'react-toastify';
import { IntlTestWrapper } from './i18n/test-utils';
import { ToastCloseButton, toastError, toastLoading, toastSuccess } from './toasts';

vi.mock('./hooks/useNavigation', () => ({
  useNavigation: () => vi.fn(),
}));

afterEach(() => {
  act(() => {
    toast.dismiss();
  });
  cleanup();
});

function renderToastHost() {
  return render(
    <IntlTestWrapper>
      <ToastContainer
        aria-label="Toast notifications"
        closeButton={ToastCloseButton}
        toastClassName={(context) =>
          `Toastify__toast pc-native-occluding-toast pc-toast pc-toast--${context?.type ?? 'default'}`
        }
        className="pc-toast-container mt-6"
        position="top-right"
        autoClose={false}
        closeOnClick
        pauseOnHover
      />
    </IntlTestWrapper>
  );
}

describe('Toast layout, static non-overlapping close column, and msg-only display', () => {
  it('renders single-line, msg-only (no title), multiline Chinese, and 200-char error toasts with static close column', async () => {
    const { container } = renderToastHost();

    // 1. Msg-only toast (no title) must display msg (regression for swallowed msg bug)
    act(() => {
      toastSuccess({ msg: '仅正文提示未丢失' });
      toastLoading({ msg: '正在加载无标题进度' });
    });

    await waitFor(() => {
      expect(screen.getByText('仅正文提示未丢失')).toBeTruthy();
      expect(screen.getByText('正在加载无标题进度')).toBeTruthy();
    });

    // 2. Long unbroken 200-char error path + copy button
    const longUnbroken =
      'C:\\Fixtures\\PartiCraft\\Workspaces\\' + 'A'.repeat(200) + '\\solver_exit_code_0xC0000005.log';
    act(() => {
      toastError({
        title: '求解器执行异常中断',
        msg: longUnbroken,
        traceback: `ERR_SOLVER_CRASH: ${longUnbroken}`,
      });
    });

    await waitFor(() => {
      expect(screen.getByText('求解器执行异常中断')).toBeTruthy();
      expect(screen.getByText(longUnbroken)).toBeTruthy();
      expect(screen.getByText('复制错误')).toBeTruthy();
    });

    // Preserve .pc-native-occluding-toast class for NativeGeometryPanel occlusion avoidance
    const toastEls = container.querySelectorAll('.pc-native-occluding-toast');
    expect(toastEls.length).toBeGreaterThanOrEqual(3);

    // Every toast has an independent close button sibling outside .pc-toast-content and no pr-8 hack
    toastEls.forEach((toastEl) => {
      const closeBtn = toastEl.querySelector('button.Toastify__close-button.pc-toast-close');
      const content = toastEl.querySelector('.pc-toast-content');
      expect(closeBtn).not.toBeNull();
      expect(content).not.toBeNull();
      expect(content!.contains(closeBtn!)).toBe(false);
      expect(content!.className).not.toContain('pr-8');
    });

    // Clicking the custom close button transitions the toast to exit state without propagating
    const firstToast = toastEls[0] as HTMLElement;
    const firstCloseBtn = firstToast.querySelector(
      'button.Toastify__close-button.pc-toast-close'
    ) as HTMLButtonElement;
    fireEvent.click(firstCloseBtn);
    await waitFor(() => {
      expect(firstToast.getAttribute('data-in')).toBe('false');
    });

    // Standalone ToastCloseButton calls closeToast and stops propagation
    const closeSpy = vi.fn();
    const parentClick = vi.fn();
    const { getByRole } = render(
      <div onClick={parentClick}>
        <ToastCloseButton
          closeToast={closeSpy}
          type="error"
          theme="dark"
          ariaLabel="Close error"
        />
      </div>
    );
    fireEvent.click(getByRole('button', { name: 'Close error' }));
    expect(closeSpy).toHaveBeenCalledTimes(1);
    expect(parentClick).not.toHaveBeenCalled();
  });

  it('enforces static flex close button and lazy-CSS-immune container width in main.css and removes duplicate ReactToastify.css import from Hub.tsx', () => {
    const mainCss = fs.readFileSync(path.resolve(__dirname, 'styles/main.css'), 'utf8');
    expect(mainCss).toContain('position: static !important;');
    expect(mainCss).toContain('flex: 0 0 24px !important;');
    expect(mainCss).toContain('overflow-wrap: anywhere !important;');
    expect(mainCss).toContain('.Toastify__toast.pc-native-occluding-toast');

    const containerRuleMatch = mainCss.match(
      /\.Toastify__toast-container\.pc-toast-container\s*\{([\s\S]*?)\}/
    );
    expect(containerRuleMatch).not.toBeNull();
    const containerBody = containerRuleMatch![1]!;
    expect(containerBody).toContain('--toastify-toast-width: min(400px, calc(100vw - 32px));');
    expect(containerBody).toContain('width: min(400px, calc(100vw - 32px)) !important;');
    expect(containerBody).toContain('max-width: calc(100vw - 32px) !important;');

    const hubSrc = fs.readFileSync(path.resolve(__dirname, 'components/Hub.tsx'), 'utf8');
    expect(hubSrc).not.toContain('ReactToastify.css');
  });
});
