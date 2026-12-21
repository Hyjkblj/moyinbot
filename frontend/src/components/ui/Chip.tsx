import type { HTMLAttributes, Ref } from "react";
import { cn } from "../../lib/utils";
import "./chip.css";

type ChipVariant = "bold" | "subtle" | "caption";
export type ChipColor = "orange" | "lime" | "rose" | "yellow" | "cyan" | "blue" | "purple" | "neutral" | "gray" | "soft";

export const CHIP_COLORS: Record<ChipColor, string> = {
  orange: "bg-[#fff4ed] text-[#c4320a]",
  lime: "bg-[#ecfdf3] text-[#067647]",
  rose: "bg-[#fef3f2] text-[#b42318]",
  yellow: "bg-[#fffaeb] text-[#b54708]",
  cyan: "bg-[#ecfdff] text-[#0e7090]",
  blue: "bg-[#eff8ff] text-[#175cd3]",
  purple: "bg-[#f3edff] text-[#6941c6]",
  neutral: "bg-[#f2f4f7] text-[#475467]",
  gray: "bg-[#eaecf0] text-[#344054]",
  soft: "bg-[#f9fafb] text-[#667085]",
};

const VARIANTS: Record<ChipVariant, string> = {
  bold: "ui-chip--bold py-0.5 text-sm font-medium",
  subtle: "ui-chip--subtle py-1 text-sm font-medium",
  caption: "ui-chip--caption py-1 text-xs font-medium",
};

export interface ChipProps extends HTMLAttributes<HTMLSpanElement> {
  variant?: ChipVariant;
  color?: ChipColor;
  ref?: Ref<HTMLSpanElement>;
}

export function Chip({ variant = "bold", color = "neutral", className, ref, ...props }: ChipProps) {
  return (
    <span
      ref={ref}
      className={cn(
        "ui-chip inline-flex items-center justify-center rounded-md px-1.5 whitespace-nowrap transition-[padding,font-size] duration-200 ease",
        VARIANTS[variant],
        CHIP_COLORS[color],
        className,
      )}
      {...props}
    />
  );
}
