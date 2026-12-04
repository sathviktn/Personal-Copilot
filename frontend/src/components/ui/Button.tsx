/**
 * Button primitives: `Button` (text, optional leading icon) and
 * `IconButton` (icon only, label required).
 *
 * Both are thin wrappers over a native `<button>` that default `type` to
 * `"button"` (so nothing submits a surrounding form by accident) and take
 * their look from `styles.ts`. Every other prop, ref-free, passes through,
 * so they drop in wherever a plain `<button>` was used.
 */
import type { ButtonHTMLAttributes, ReactNode } from "react";

import { buttonClass, cx, iconButtonClass, type ButtonSize, type ButtonVariant } from "./styles";

/** Props for {@link Button}. */
export interface ButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  /** Visual weight; `primary` is the one main action in a view. */
  variant?: ButtonVariant;
  /** `sm` for dense rows and panels, `md` everywhere else. */
  size?: ButtonSize;
  /** Optional icon shown before the label (decorative). */
  icon?: ReactNode;
}

/** A text button with an optional leading icon. */
export function Button({ variant = "secondary", size = "md", icon, className, type = "button", children, ...rest }: ButtonProps) {
  return (
    <button type={type} className={cx(buttonClass(variant, size), className)} {...rest}>
      {icon}
      {children}
    </button>
  );
}

/** Props for {@link IconButton}: `aria-label` is mandatory, since there is no visible text. */
export interface IconButtonProps extends ButtonHTMLAttributes<HTMLButtonElement> {
  "aria-label": string;
  size?: ButtonSize;
}

/** A square icon-only button. Its label is also shown as the native tooltip. */
export function IconButton({ size = "md", className, type = "button", title, ...rest }: IconButtonProps) {
  return (
    <button
      type={type}
      title={title ?? rest["aria-label"]}
      className={cx(iconButtonClass(size), className)}
      {...rest}
    />
  );
}
