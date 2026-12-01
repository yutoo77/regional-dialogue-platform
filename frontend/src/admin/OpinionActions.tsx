import { useEffect, useId, useRef, useState } from 'react';
import { Ellipsis } from 'lucide-react';
import { StaffToolButton } from './StaffToolButton';

export function OpinionActions({ editUrl, editId, recordUrl, onAddCase, onMove, onEditTopic }: {
  editUrl: string; editId: string; recordUrl: string; onAddCase?: () => void; onMove?: () => void;
  onEditTopic?: () => void;
}) {
  const [open, setOpen] = useState(false);
  const area = useRef<HTMLDivElement>(null);
  const trigger = useRef<HTMLButtonElement>(null);
  const menuId = useId();
  useEffect(() => {
    if (!open) return;
    const outside = (event: PointerEvent) => {
      if (event.target instanceof Node && !area.current?.contains(event.target)) setOpen(false);
    };
    document.addEventListener('pointerdown', outside);
    return () => document.removeEventListener('pointerdown', outside);
  }, [open]);
  function close() {
    setOpen(false);
    trigger.current?.focus();
  }
  return <div className="opinion-row-menu" ref={area} onBlur={event => {
    if (event.relatedTarget && !event.currentTarget.contains(event.relatedTarget)) setOpen(false);
  }} onKeyDown={event => {
    if (open && event.key === 'Escape') { event.preventDefault(); close(); }
  }}>
    <StaffToolButton ref={trigger} icon={Ellipsis} label="その他の操作" aria-expanded={open}
      aria-controls={open ? menuId : undefined} onClick={() => setOpen(value => !value)}/>
    {open && <div id={menuId} className="opinion-row-menu-items">
      <a className="opinion-text" id={editId} href={editUrl}>意見を修正</a>
      {onAddCase && <button type="button" className="opinion-text" onClick={() => { close(); onAddCase(); }}>対応に追加</button>}
      {onMove && <button type="button" className="opinion-text" onClick={() => { close(); onMove(); }}>分類・話題を変更</button>}
      {onEditTopic && <button type="button" className="opinion-text" onClick={() => { close(); onEditTopic(); }}>話題を編集</button>}
      <a className="opinion-text" href={recordUrl}>意見の記録</a>
    </div>}
  </div>;
}
