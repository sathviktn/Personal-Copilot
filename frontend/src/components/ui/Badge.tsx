/**
 * Badge and relevance-meter primitives.
 *
 * `Badge` is a small status pill coloured by meaning (see `BadgeTone`).
 * `RelevanceMeter` is the five-step bar beside each citation's "N% match":
 * decorative (`aria-hidden`), because the percentage next to it already says
 * the same thing in text.
 */
import type { HTMLAttributes } from "react";

import { badgeClass, cx, relevanceSegments, type BadgeTone } from "./styles";

/** Props for {@link Badge}. */
export interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  /** What the badge means: drives its colour. */
  tone?: BadgeTone;
}

/** A small pill stating a status or a count. */
export function Badge({ tone = "neutral", className, ...rest }: BadgeProps) {
  return <span className={cx(badgeClass(tone), className)} {...rest} />;
}

/** Five-step bar for a citation's similarity score. */
export function RelevanceMeter({ score }: { score: number }) {
  const lit = relevanceSegments(score);
  return (
    <span className="flex shrink-0 gap-0.5" aria-hidden="true" data-testid="relevance-meter" data-lit={lit}>
      {[1, 2, 3, 4, 5].map((step) => (
        <span key={step} className={cx("h-2.5 w-1.5 rounded-[1px]", step <= lit ? "bg-accent" : "bg-border")} />
      ))}
    </span>
  );
}
