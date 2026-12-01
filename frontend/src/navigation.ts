import { useCallback, useEffect, useRef } from 'react';

const checks = new Set<() => string | null>();
const defaultMessage = '未保存の入力があります。変更を破棄して移動しますか？';

/** Register an editable task; the browser owns confirmation focus and keyboard handling. */
export function useUnsavedChanges(dirty: boolean, message = defaultMessage): () => boolean {
  const current = useRef({ dirty, message });
  current.current = { dirty, message };
  useEffect(() => {
    const check = () => current.current.dirty ? current.current.message : null;
    checks.add(check);
    return () => { checks.delete(check); };
  }, []);
  return useCallback(() => !current.current.dirty || window.confirm(current.current.message), []);
}

export function confirmNavigation(): boolean {
  const message = [...checks].map(check => check()).find(Boolean);
  return !message || window.confirm(message);
}

/** Internal navigation keeps the device's prepared model and settings in memory. */
export function navigateTo(destination: string): boolean {
  const url = new URL(destination, window.location.href);
  if (url.origin !== window.location.origin) return false;
  if (url.href === window.location.href) return true;
  if (!confirmNavigation()) return false;
  window.history.pushState(null, '', url);
  window.dispatchEvent(new Event('rdp:navigate'));
  return true;
}

export function installNavigationGuard(): () => void {
  let lastUrl = window.location.href;
  const replace = window.history.replaceState;
  const wrappedReplace: History['replaceState'] = function(data, unused, url) {
    replace.call(window.history, data, unused, url);
    lastUrl = window.location.href;
  };
  window.history.replaceState = wrappedReplace;
  const moved = () => { lastUrl = window.location.href; };
  const back = (event: PopStateEvent) => {
    if (!confirmNavigation()) {
      event.stopImmediatePropagation();
      window.history.pushState(null, '', lastUrl);
    } else moved();
  };
  const leave = (event: BeforeUnloadEvent) => {
    if ([...checks].some(check => !!check())) { event.preventDefault(); event.returnValue = ''; }
  };
  const link = (event: MouseEvent) => {
    if (event.defaultPrevented || event.button !== 0 || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    const anchor = (event.target as Element | null)?.closest?.('a[href]') as HTMLAnchorElement | null;
    if (!anchor || anchor.hasAttribute('download') || (anchor.target && anchor.target !== '_self') || anchor.getAttribute('href')?.startsWith('#')) return;
    const url = new URL(anchor.href, window.location.href);
    if (url.origin === window.location.origin && /^\/(admin|visit)(\/|$)/.test(url.pathname)) {
      event.preventDefault(); navigateTo(url.href);
    }
  };
  window.addEventListener('rdp:navigate', moved);
  window.addEventListener('popstate', back, true);
  window.addEventListener('beforeunload', leave);
  document.addEventListener('click', link);
  return () => {
    if (window.history.replaceState === wrappedReplace) window.history.replaceState = replace;
    window.removeEventListener('rdp:navigate', moved);
    window.removeEventListener('popstate', back, true);
    window.removeEventListener('beforeunload', leave);
    document.removeEventListener('click', link);
  };
}
