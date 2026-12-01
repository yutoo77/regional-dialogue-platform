import { useEffect, useState, type ReactNode } from 'react';

export function VisitorIconControl({
  label, children, align = 'start', className = '',
}: {
  label: string;
  children: ReactNode;
  align?: 'start' | 'end';
  className?: string;
}) {
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const [dismissed, setDismissed] = useState(false);
  const visible = !dismissed && (hovered || focused);

  useEffect(() => {
    if (!visible) return;
    const dismiss = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setDismissed(true);
    };
    document.addEventListener('keydown', dismiss);
    return () => document.removeEventListener('keydown', dismiss);
  }, [visible]);

  return <div className={`visitor-icon-control ${className}`} data-align={align}
    onPointerEnter={event => {
      if (event.pointerType !== 'mouse') return;
      setHovered(true);
      setDismissed(false);
    }}
    onPointerLeave={() => setHovered(false)}
    onFocus={event => {
      if (!event.target.matches('.visitor-icon-button:focus-visible')) return;
      setFocused(true);
      setDismissed(false);
    }}
    onBlur={() => setFocused(false)}>
    {children}
    {visible && <span className="visitor-icon-tooltip" aria-hidden="true"><span>{label}</span></span>}
  </div>;
}
