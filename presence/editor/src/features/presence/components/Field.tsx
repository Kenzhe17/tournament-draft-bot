import type { ReactNode } from "react";
import { cn } from "@/lib/utils";

export function Field({
  label,
  note,
  htmlFor,
  error,
  required,
  className,
  children,
}: {
  label: string;
  note?: string;
  htmlFor?: string;
  error?: string | undefined;
  required?: boolean;
  className?: string;
  children: ReactNode;
}) {
  return (
    <div className={cn("min-w-0 space-y-1.5", className)}>
      <label htmlFor={htmlFor} className="block text-[13px] font-medium text-muted-foreground">
        {label}
        {required ? <span className="text-primary"> *</span> : null}
        {note ? <span className="font-normal opacity-70"> {note}</span> : null}
      </label>
      {children}
      {error ? (
        <p role="alert" className="text-xs text-destructive">
          {error}
        </p>
      ) : null}
    </div>
  );
}

export function Panel({ className, children }: { className?: string; children: ReactNode }) {
  return (
    <section className={cn("rounded-xl border bg-card p-4 sm:p-5", className)}>{children}</section>
  );
}

export const selectTriggerClass =
  "h-10 w-full rounded-lg border-border bg-surface text-sm focus:border-primary focus:ring-primary";
