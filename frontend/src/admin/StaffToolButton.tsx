import { useEffect, useLayoutEffect, useRef, useState, type ComponentPropsWithRef, type ReactNode } from 'react';
import { createPortal } from 'react-dom';
import type { LucideIcon } from 'lucide-react';
import './staff-tools.css';

type Side = 'top' | 'bottom' | 'left' | 'right';
type ToolProps = { label: string; icon: LucideIcon; tooltipSide?: Side };

function StaffHint({ label, side, children }: { label: string; side: Side; children: ReactNode }) {
  const anchor = useRef<HTMLSpanElement>(null);
  const hint = useRef<HTMLSpanElement>(null);
  const [visible, setVisible] = useState(false);
  const leaveTimer = useRef<number | undefined>(undefined);
  const cancelLeave = () => window.clearTimeout(leaveTimer.current);
  function leave() {
    cancelLeave();
    leaveTimer.current = window.setTimeout(() => {
      if (!anchor.current?.querySelector(':focus-visible')) setVisible(false);
    }, 120);
  }
  useEffect(() => () => window.clearTimeout(leaveTimer.current), []);

  useLayoutEffect(() => {
    if (!visible || !anchor.current || !hint.current) return;
    function place() {
      if (!anchor.current || !hint.current) return;
      const r = anchor.current.getBoundingClientRect();
      const { width, height } = hint.current.getBoundingClientRect();
      const margin = 6;
      let x = r.left + (r.width - width) / 2;
      let y = r.top + (r.height - height) / 2;
      if (side === 'top' || side === 'bottom') {
        const below = side === 'bottom' ? r.bottom + margin + height <= innerHeight : r.top < height + margin;
        y = below ? r.bottom + margin : r.top - height - margin;
      } else {
        const right = side === 'right' ? r.right + margin + width <= innerWidth : r.left < width + margin;
        x = right ? r.right + margin : r.left - width - margin;
      }
      hint.current.style.left = Math.max(margin, Math.min(x, innerWidth - width - margin)) + 'px';
      hint.current.style.top = Math.max(margin, Math.min(y, innerHeight - height - margin)) + 'px';
    }
    place();
    window.addEventListener('resize', place);
    document.addEventListener('scroll', place, true);
    return () => {
      window.removeEventListener('resize', place);
      document.removeEventListener('scroll', place, true);
    };
  }, [visible, label, side]);
  useEffect(() => {
    if (!visible) return;
    const close = (event: KeyboardEvent) => { if (event.key === 'Escape') setVisible(false); };
    document.addEventListener('keydown', close);
    return () => document.removeEventListener('keydown', close);
  }, [visible]);

  return <span className="staff-tool-wrap" ref={anchor}
    onPointerEnter={event => { if (event.pointerType === 'mouse') { cancelLeave(); setVisible(true); } }}
    onPointerLeave={leave}
    onFocus={event => { if (event.target.matches(':focus-visible')) setVisible(true); }}
    onBlur={() => setVisible(false)} onClickCapture={() => setVisible(false)}>
    {children}
    {visible && createPortal(<span ref={hint} className="staff-tool-hint" aria-hidden="true" onPointerEnter={cancelLeave} onPointerLeave={leave}>{label}</span>,
      anchor.current?.closest('dialog[open]') ?? document.body)}
  </span>;
}
export function StaffToolButton({ label, icon: Icon, tooltipSide = 'top', className = '', type = 'button', ...props }:
  ToolProps & ComponentPropsWithRef<'button'>) {
  return <StaffHint label={label} side={tooltipSide}>
    <button type={type} aria-label={label} {...props} className={'staff-tool ' + className}>
      <Icon size={19} strokeWidth={1.7} aria-hidden="true"/>
    </button>
  </StaffHint>;
}

export function StaffToolLink({ label, icon: Icon, tooltipSide = 'top', className = '', ...props }:
  ToolProps & ComponentPropsWithRef<'a'>) {
  return <StaffHint label={label} side={tooltipSide}>
    <a aria-label={label} {...props} className={'staff-tool ' + className}>
      <Icon size={19} strokeWidth={1.7} aria-hidden="true"/>
    </a>
  </StaffHint>;
}
