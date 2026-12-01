import { useEffect, useState, type ComponentPropsWithRef } from "react";

type StaffRailButtonProps = ComponentPropsWithRef<"button"> & {
  label: string;
  tooltipLabel?: string;
  showTooltip?: boolean;
};

export default function StaffRailButton({
  label, tooltipLabel = label, showTooltip = true, className, children, disabled, ...props
}: StaffRailButtonProps) {
  const [hovered, setHovered] = useState(false);
  const [focused, setFocused] = useState(false);
  const [dismissed, setDismissed] = useState(false);
  const visible = showTooltip && !disabled && !dismissed && (hovered || focused);

  useEffect(() => {
    if (!visible) return;
    function dismiss(event: KeyboardEvent) {
      if (event.key === "Escape") setDismissed(true);
    }
    document.addEventListener("keydown", dismiss);
    return () => document.removeEventListener("keydown", dismiss);
  }, [visible]);

  return <div className="staff-rail-control"
    onPointerEnter={event => {
      if (event.pointerType !== "mouse") return;
      setHovered(true);
      setDismissed(false);
    }}
    onPointerLeave={() => setHovered(false)}>
    <button {...props} className={className} type="button" aria-label={label} disabled={disabled}
      onFocus={event => {
        setFocused(event.currentTarget.matches(":focus-visible"));
        setDismissed(false);
      }}
      onBlur={() => setFocused(false)}>
      {children}
    </button>
    {visible && <span className="staff-rail-tooltip" aria-hidden="true">{tooltipLabel}</span>}
  </div>;
}
