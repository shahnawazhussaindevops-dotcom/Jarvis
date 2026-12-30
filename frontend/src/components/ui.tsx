import { forwardRef, type ButtonHTMLAttributes, type ReactNode } from "react";
import { classNames } from "@/lib/format";

/** Shared primitives. Every control is at least 44px tall, has a visible focus ring, and transitions in 180ms. */

type ButtonVariant = "primary" | "secondary" | "outline" | "ghost" | "danger";

const VARIANTS: Record<ButtonVariant, string> = {
  primary: "bg-primary text-primary-foreground hover:bg-primary/90 shadow-card",
  secondary: "bg-secondary text-secondary-foreground hover:bg-secondary/90",
  outline: "border border-border bg-card text-foreground hover:bg-muted",
  ghost: "text-foreground hover:bg-muted",
  danger: "bg-destructive text-destructive-foreground hover:bg-destructive/90",
};

export const Button = forwardRef<HTMLButtonElement, ButtonHTMLAttributes<HTMLButtonElement> & { variant?: ButtonVariant }>(
  function Button({ variant = "primary", className, type = "button", ...rest }, ref) {
    return (
      <button
        ref={ref}
        type={type}
        className={classNames(
          "focus-ring hit inline-flex items-center justify-center gap-2 rounded-xl px-4 py-2 font-display text-[15px] font-semibold transition-[background-color,color,box-shadow,transform] duration-200 active:scale-[0.99] disabled:opacity-50",
          VARIANTS[variant],
          className
        )}
        {...rest}
      />
    );
  }
);

export function Card({ children, className, as: Tag = "section" }: { children: ReactNode; className?: string; as?: "section" | "div" | "article" }) {
  return <Tag className={classNames("rounded-2xl border border-border bg-card p-5 shadow-card md:p-6", className)}>{children}</Tag>;
}

export type Tone = "neutral" | "success" | "warn" | "danger" | "info" | "brand";

const TONES: Record<Tone, string> = {
  neutral: "border-border bg-muted text-muted-foreground",
  success: "border-accent/30 bg-accent/10 text-accent",
  warn: "border-amber-500/30 bg-amber-500/10 text-amber-700 dark:text-amber-300",
  danger: "border-destructive/30 bg-destructive/10 text-destructive",
  info: "border-secondary/30 bg-secondary/10 text-secondary",
  brand: "border-primary/30 bg-primary/10 text-primary",
};

export function Badge({ tone = "neutral", children, className }: { tone?: Tone; children: ReactNode; className?: string }) {
  return (
    <span
      className={classNames(
        "inline-flex items-center gap-1.5 rounded-full border px-2.5 py-0.5 font-display text-xs font-semibold tracking-wide",
        TONES[tone],
        className
      )}
    >
      {children}
    </span>
  );
}

export function Field({
  label,
  hint,
  error,
  htmlFor,
  children,
}: {
  label: string;
  hint?: string;
  error?: string;
  htmlFor: string;
  children: ReactNode;
}) {
  return (
    <div className="flex flex-col gap-1.5">
      <label htmlFor={htmlFor} className="font-display text-sm font-semibold text-foreground">
        {label}
      </label>
      {children}
      {error ? (
        <p id={`${htmlFor}-error`} className="text-sm text-destructive" role="alert">
          {error}
        </p>
      ) : hint ? (
        <p id={`${htmlFor}-hint`} className="text-sm text-muted-foreground">
          {hint}
        </p>
      ) : null}
    </div>
  );
}

export function Notice({ tone = "info", title, children }: { tone?: Tone; title?: string; children: ReactNode }) {
  return (
    <div role={tone === "danger" ? "alert" : "status"} className={classNames("rounded-xl border px-4 py-3 text-[15px] leading-6", TONES[tone])}>
      {title ? <p className="mb-0.5 font-display font-semibold">{title}</p> : null}
      <div className="text-foreground/90 dark:text-foreground/90">{children}</div>
    </div>
  );
}

export function PageHeader({ eyebrow, title, description, actions }: { eyebrow: string; title: string; description: string; actions?: ReactNode }) {
  return (
    <header className="animate-enter flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
      <div className="min-w-0">
        <p className="eyebrow">{eyebrow}</p>
        <h1 className="mt-1 font-display text-[28px] font-semibold leading-tight tracking-tight text-foreground md:text-[32px]">{title}</h1>
        <p className="mt-2 max-w-2xl text-[16px] text-muted-foreground">{description}</p>
      </div>
      {actions ? <div className="flex shrink-0 flex-wrap items-center gap-2">{actions}</div> : null}
    </header>
  );
}

export function Switch({
  checked,
  onChange,
  label,
  description,
  disabled,
}: {
  checked: boolean;
  onChange: (next: boolean) => void;
  label: string;
  description?: string;
  disabled?: boolean;
}) {
  return (
    <button
      type="button"
      role="switch"
      aria-checked={checked}
      disabled={disabled}
      onClick={() => onChange(!checked)}
      className="focus-ring hit flex w-full items-center justify-between gap-4 rounded-xl border border-border bg-card px-4 py-3 text-left transition-colors duration-200 hover:bg-muted disabled:opacity-60"
    >
      <span className="min-w-0">
        <span className="block font-display text-sm font-semibold text-foreground">{label}</span>
        {description ? <span className="block text-sm text-muted-foreground">{description}</span> : null}
      </span>
      <span
        aria-hidden="true"
        className={classNames(
          "relative inline-flex h-6 w-11 shrink-0 items-center rounded-full transition-colors duration-200",
          checked ? "bg-accent" : "bg-border"
        )}
      >
        <span
          className={classNames(
            "inline-block h-5 w-5 rounded-full bg-white shadow transition-transform duration-200",
            checked ? "translate-x-[22px]" : "translate-x-0.5"
          )}
        />
      </span>
    </button>
  );
}

export function Spinner({ label }: { label: string }) {
  return (
    <span role="status" className="inline-flex items-center gap-2 text-sm text-muted-foreground">
      <span aria-hidden="true" className="inline-block h-3.5 w-3.5 animate-spin rounded-full border-2 border-current border-t-transparent" />
      {label}
    </span>
  );
}

export function EmptyState({ title, children }: { title: string; children: ReactNode }) {
  return (
    <div className="rounded-xl border border-dashed border-border bg-card/60 px-5 py-8 text-center">
      <p className="font-display font-semibold text-foreground">{title}</p>
      <div className="mt-1 text-[15px] text-muted-foreground">{children}</div>
    </div>
  );
}
