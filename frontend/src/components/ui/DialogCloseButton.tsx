import type { ComponentPropsWithRef } from "react";
import { X } from "lucide-react";

export function DialogCloseIcon() {
  return <X className="dialog-close-icon" aria-hidden="true" />;
}

export function DialogCloseButton({
  className,
  "aria-label": label = "关闭",
  ...props
}: Omit<ComponentPropsWithRef<"button">, "children">) {
  return (
    <button
      {...props}
      type="button"
      aria-label={label}
      className={className ? `dialog-close-button ${className}` : "dialog-close-button"}
    >
      <DialogCloseIcon />
    </button>
  );
}
