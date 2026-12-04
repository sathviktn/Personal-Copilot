/**
 * Small "More options" popup menu: a trigger button plus a list of actions (#186).
 *
 * First used by the sidebar's chat rows (one item, Delete). Items are data
 * (`ActionMenuItem[]`), so adding Rename or Pin later is one more array entry.
 *
 * Load-bearing decisions:
 *
 * - **Controlled.** `open` / `onOpenChange` come from the parent, which is how
 *   the sidebar keeps only one row's menu open at a time.
 * - **Portal + `position: fixed`.** The chat list scrolls (`overflow-y-auto`)
 *   and the collapsible sidebar clips (`overflow-hidden`), so an absolutely
 *   positioned menu under the last row would be cut off. The menu is rendered
 *   into `document.body` and placed from the trigger's bounding box: directly
 *   below it, right edges aligned, flipped above when there is no room below.
 *   A fixed menu would drift if its row moved, so any scroll outside the menu
 *   or a resize closes it, as native menus do.
 * - **WAI-ARIA menu button pattern.** Trigger has `aria-haspopup="menu"`,
 *   `aria-expanded` and `aria-controls`; the menu is labelled by the trigger.
 *   Opening focuses the first item; ArrowUp/ArrowDown/Home/End move between
 *   items; Escape and Tab close and return focus to the trigger; a click
 *   outside closes without moving focus. Escape stops propagating so the
 *   small-screen drawer (#159) behind the menu stays open.
 */
import { useEffect, useId, useLayoutEffect, useRef } from "react";
import type { KeyboardEvent } from "react";
import { createPortal } from "react-dom";
import type { LucideIcon } from "lucide-react";
import { cx } from "./ui/styles";

/** Gap in px between the trigger and the menu, and the menu and the viewport edge. */
const GAP_PX = 4;

/** One action in an {@link ActionMenu}. */
export interface ActionMenuItem {
  /** Visible text and accessible name of the item. */
  label: string;
  /** Lucide icon drawn before the label. */
  icon: LucideIcon;
  /** Runs after the menu has closed. */
  onSelect: () => void;
  /** Destructive action: shown red on hover and focus. */
  danger?: boolean;
}

/** Props for {@link ActionMenu}. */
export interface ActionMenuProps {
  /** Accessible name of the trigger, reused as the menu's label. */
  label: string;
  /** Icon drawn inside the trigger button. */
  icon: LucideIcon;
  /** Actions, in display order. */
  items: ActionMenuItem[];
  /** Whether the menu is showing. */
  open: boolean;
  /** Ask the parent to open or close the menu. */
  onOpenChange: (open: boolean) => void;
  /** Classes for the trigger: colours and when it is visible are the caller's call. */
  triggerClassName: string;
}

/** Place `menu` below `trigger` (or above when it would overflow the viewport). */
function positionMenu(trigger: HTMLElement, menu: HTMLElement) {
  const box = trigger.getBoundingClientRect();
  const left = Math.max(GAP_PX, box.right - menu.offsetWidth);
  const below = box.bottom + GAP_PX;
  const fitsBelow = below + menu.offsetHeight <= window.innerHeight - GAP_PX;
  const top = fitsBelow ? below : Math.max(GAP_PX, box.top - GAP_PX - menu.offsetHeight);
  menu.style.left = `${left}px`;
  menu.style.top = `${top}px`;
}

/** Trigger button plus a popup list of actions. */
export function ActionMenu({
  label,
  icon: TriggerIcon,
  items,
  open,
  onOpenChange,
  triggerClassName,
}: ActionMenuProps) {
  const triggerId = useId();
  const menuId = useId();
  const triggerRef = useRef<HTMLButtonElement>(null);
  const menuRef = useRef<HTMLDivElement>(null);

  // Before paint: place the menu, then move focus to its first item.
  useLayoutEffect(() => {
    const trigger = triggerRef.current;
    const menu = menuRef.current;
    if (!open || !trigger || !menu) return;
    positionMenu(trigger, menu);
    menu.querySelector<HTMLElement>('[role="menuitem"]')?.focus({ preventScroll: true });
  }, [open]);

  // While open: outside pointer, outside scroll, or resize closes the menu.
  useEffect(() => {
    if (!open) return;
    const inside = (target: EventTarget | null) =>
      target instanceof Node &&
      (menuRef.current?.contains(target) === true || triggerRef.current?.contains(target) === true);
    const onPointerDown = (event: PointerEvent) => {
      if (!inside(event.target)) onOpenChange(false);
    };
    const onScroll = (event: Event) => {
      if (!inside(event.target)) onOpenChange(false);
    };
    const onResize = () => onOpenChange(false);
    document.addEventListener("pointerdown", onPointerDown, true);
    window.addEventListener("scroll", onScroll, true);
    window.addEventListener("resize", onResize);
    return () => {
      document.removeEventListener("pointerdown", onPointerDown, true);
      window.removeEventListener("scroll", onScroll, true);
      window.removeEventListener("resize", onResize);
    };
  }, [open, onOpenChange]);

  /** Close and hand focus back to the trigger (Escape / Tab). */
  function closeToTrigger() {
    onOpenChange(false);
    triggerRef.current?.focus();
  }

  function onMenuKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    const menuItems = Array.from(
      menuRef.current?.querySelectorAll<HTMLElement>('[role="menuitem"]') ?? [],
    );
    const current = menuItems.indexOf(document.activeElement as HTMLElement);
    const last = menuItems.length - 1;
    const moves: Record<string, number> = {
      ArrowDown: current >= last ? 0 : current + 1,
      ArrowUp: current <= 0 ? last : current - 1,
      Home: 0,
      End: last,
    };
    if (event.key in moves) {
      event.preventDefault();
      menuItems[moves[event.key]!]?.focus();
    } else if (event.key === "Escape" || event.key === "Tab") {
      event.preventDefault();
      // Keep the shell's Escape-closes-drawer listener from also firing.
      event.stopPropagation();
      closeToTrigger();
    }
  }

  return (
    <>
      <button
        ref={triggerRef}
        id={triggerId}
        type="button"
        aria-label={label}
        title={label}
        aria-haspopup="menu"
        aria-expanded={open}
        aria-controls={open ? menuId : undefined}
        onClick={() => onOpenChange(!open)}
        className={triggerClassName}
      >
        <TriggerIcon size={14} aria-hidden="true" />
      </button>
      {open &&
        createPortal(
          <div
            ref={menuRef}
            id={menuId}
            role="menu"
            aria-labelledby={triggerId}
            onKeyDown={onMenuKeyDown}
            // Fixed (see module docs); left/top are set before paint.
            // Tokens follow the theme via <html data-theme>, which the portal
            // still sits under, so no theme prop is needed for colours.
            className="fixed top-0 left-0 z-50 min-w-36 animate-panel-in rounded-lg border border-border bg-surface-raised p-1 text-text shadow-overlay"
          >
            {items.map(({ label: itemLabel, icon: ItemIcon, onSelect, danger }) => (
              <button
                key={itemLabel}
                type="button"
                role="menuitem"
                // Roving focus: arrows move it, so items leave the Tab order.
                tabIndex={-1}
                onClick={() => {
                  onOpenChange(false);
                  onSelect();
                }}
                className={cx(
                  "flex w-full items-center gap-2 rounded-md px-2 py-1.5 text-left text-sm transition-colors duration-150 focus:outline-none",
                  itemColours(danger === true),
                )}
              >
                <ItemIcon size={14} aria-hidden="true" />
                {itemLabel}
              </button>
            ))}
          </div>,
          document.body,
        )}
    </>
  );
}

/** Hover/focus colours for one item; destructive items turn the danger colour. */
function itemColours(danger: boolean): string {
  if (danger) {
    return "hover:bg-danger-soft hover:text-danger focus:bg-danger-soft focus:text-danger";
  }
  return "hover:bg-surface-hover focus:bg-surface-hover";
}
