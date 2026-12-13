import { useId, useLayoutEffect, useRef, type ComponentProps, type ReactNode } from "react";
import { ChevronDown, Loader2 } from "lucide-react";
import { cn } from "../lib/utils";

export { cn };

/* --------------------------------------------------------------- Spinner */

type SpinnerSize = "xs" | "sm" | "md";

const SPINNER_SIZES: Record<SpinnerSize, string> = {
  xs: "h-3 w-3",
  sm: "h-3.5 w-3.5",
  md: "h-4 w-4",
};

export function Spinner({ size = "sm", className }: { size?: SpinnerSize; className?: string }) {
  return (
    <Loader2
      className={cn("shrink-0 animate-spin", SPINNER_SIZES[size], className)}
      aria-hidden="true"
    />
  );
}

export function LoadingLine({ children, className }: { children: ReactNode; className?: string }) {
  return (
    <p
      role="status"
      className={cn("m-0 flex items-center gap-2 text-[13px] text-muted-foreground", className)}
    >
      <Spinner />
      {children}
    </p>
  );
}

/* ---------------------------------------------------------------- Button */

type ButtonStyle = {
  variant?: "primary" | "ghost" | "outline" | "secondary" | "accent" | "danger" | "link";
  size?: "sm" | "md" | "icon";
  className?: string;
};

function buttonProps({ variant = "primary", size = "md", className }: ButtonStyle) {
  return {
    className: cn("btn touch-target", variant === "accent" && "text-primary", className),
    "data-variant": variant === "danger" ? "destructive" : variant === "accent" ? "outline" : variant,
    "data-size": size === "md" ? "default" : size,
  };
}

export function Button({
  variant,
  size,
  className,
  type = "button",
  ...props
}: ComponentProps<"button"> & ButtonStyle) {
  return <button type={type} {...buttonProps({ variant, size, className })} {...props} />;
}

export function AnchorButton({
  variant = "outline",
  size,
  className,
  ...props
}: ComponentProps<"a"> & ButtonStyle) {
  return <a {...buttonProps({ variant, size, className })} {...props} />;
}

type ControlSize = { controlSize?: "md" | "sm" };

export function Input({ controlSize, className, ...props }: ComponentProps<"input"> & ControlSize) {
  return (
    <input
      className={cn("input bg-background", controlSize === "sm" && "h-8 text-xs", className)}
      {...props}
    />
  );
}

export function Textarea({ className, ...props }: ComponentProps<"textarea">) {
  return <textarea className={cn("textarea", className)} {...props} />;
}

export function Label({ className, ...props }: ComponentProps<"label">) {
  return <label className={cn("label", className)} {...props} />;
}

export function Table({ className, ...props }: ComponentProps<"table">) {
  return <table className={cn("table", className)} {...props} />;
}

type SelectProps = {
  value: string | number;
  options: readonly [string, string][];
  onValueChange: (value: string) => void;
  "aria-label": string;
  className?: string;
  disabled?: boolean;
};

export function Select({
  value,
  options,
  onValueChange,
  className,
  disabled,
  "aria-label": label,
}: SelectProps) {
  const id = useId();
  const root = useRef<HTMLDivElement & { refresh?: () => void }>(null);
  const input = useRef<HTMLInputElement>(null);

  const optionsKey = options.map(([key, text]) => `${key}:${text}`).join("\n");

  // Basecoat owns the trigger text and listbox. Sync external changes (e.g. history replay)
  // without sending a second change event back to React. Depend on the
  // options too: a value chosen before its option existed must show the
  // new label once the option arrives, not the old label.
  useLayoutEffect(() => {
    const element = root.current!;
    input.current!.value = String(value);
    element.refresh?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [value, optionsKey]);

  useLayoutEffect(() => {
    const element = root.current!;
    const change = (event: Event) => {
      if (event.target === element && event instanceof CustomEvent) onValueChange(event.detail.value);
    };
    element.addEventListener("change", change);
    return () => element.removeEventListener("change", change);
  }, [onValueChange]);

  function positionMenu() {
    const container = root.current!;
    const menu = container.querySelector<HTMLElement>("[data-popover]")!;
    const rect = container.getBoundingClientRect();
    const available = window.innerHeight - rect.bottom;
    menu.dataset.side = available < menu.offsetHeight + 8 && rect.top > available ? "top" : "bottom";
    menu.dataset.align = rect.left + menu.offsetWidth > window.innerWidth - 8 ? "end" : "start";
  }

  return (
    <div ref={root} className={cn("select min-w-0", className)}>
      <button
        type="button"
        role="combobox"
        onClickCapture={positionMenu}
        onKeyDownCapture={positionMenu}
        aria-label={label}
        aria-controls={id}
        aria-expanded="false"
        disabled={disabled}
        className="h-8 w-full bg-background text-xs"
      >
        <span />
        <ChevronDown aria-hidden="true" />
      </button>
      <div data-popover="" aria-hidden="true">
        <div id={id} className="max-h-60 overflow-y-auto" role="listbox" aria-label={label}>
          {options.map(([key, text]) => (
            <div key={key} role="option" data-value={key} data-label={text}>
              {text}
            </div>
          ))}
        </div>
      </div>
      <input ref={input} type="hidden" defaultValue={value} />
    </div>
  );
}

export function Modal({
  children,
  onDismiss,
  side,
  ...props
}: {
  children: ReactNode;
  onDismiss: () => void;
  side?: "left" | "right";
  id?: string;
  "aria-label": string;
}) {
  const ref = useRef<HTMLDialogElement>(null);
  useLayoutEffect(() => {
    const dialog = ref.current!;
    dialog.showModal();
    return () => dialog.close();
  }, []);

  return (
    <dialog
      {...props}
      ref={ref}
      className={side ? "sheet" : "dialog"}
      data-side={side}
      onCancel={onDismiss}
      onClick={(event) => {
        if (event.target === event.currentTarget) onDismiss();
      }}
    >
      {children}
    </dialog>
  );
}

export function Checkbox({ className, ...props }: Omit<ComponentProps<"input">, "type">) {
  return <input type="checkbox" className={cn("input shrink-0", className)} {...props} />;
}

export function RadioGroup<T extends string>({
  label,
  value,
  onChange,
  options,
}: {
  label: string;
  value: T;
  onChange: (value: T) => void;
  options: readonly [T, string][];
}) {
  const name = useId();
  return (
    <fieldset className="flex flex-wrap gap-1">
      <legend className="sr-only">{label}</legend>
      {options.map(([id, title]) => (
        <label key={id} className="btn" data-size="sm" data-variant="outline">
          <input
            type="radio"
            name={name}
            value={id}
            checked={value === id}
            onChange={() => onChange(id)}
          />
          {title}
        </label>
      ))}
    </fieldset>
  );
}

export function Card({ className, ...props }: ComponentProps<"div">) {
  return (
    <div className={cn("card scout-card min-w-0 overflow-visible gap-0 p-4", className)} {...props} />
  );
}

export function Panel({ className, ...props }: ComponentProps<"div">) {
  return <Card className={cn("bg-muted p-3", className)} {...props} />;
}

export function Chip({
  className,
  variant = "secondary",
  ...props
}: ComponentProps<"span"> & {
  variant?: "secondary" | "outline";
}) {
  return (
    <span
      data-variant={variant}
      className={cn("badge h-auto max-w-full whitespace-normal break-words", className)}
      {...props}
    />
  );
}

/* Wave 10 W3 helpers (additive aliases over Button/AnchorButton) */

export function TextButton({
  variant = "link",
  ...props
}: ComponentProps<"button"> & ButtonStyle) {
  return <Button variant={variant} {...props} />;
}

export function LinkButton({
  to,
  variant = "link",
  ...props
}: { to: string } & ComponentProps<"a"> & ButtonStyle) {
  return <AnchorButton href={to} variant={variant} {...props} />;
}

/* -------------------------------------------------------------- Page head */

export interface PageHeaderProps {
  title: string;
  description?: ReactNode;
  className?: string;
}

export function PageHeader({ title, description, className }: PageHeaderProps) {
  return (
    <section className={cn("space-y-1.5", className)}>
      <h1 className="m-0 text-2xl font-bold sm:text-[28px] tracking-tight text-foreground">{title}</h1>
      {description && (
        <p className="m-0 text-[13px] leading-relaxed text-muted-foreground">{description}</p>
      )}
    </section>
  );
}

/* ---------------------------------------------------------------- Alerts */

type AlertTone = "error" | "warn" | "ok" | "info";

const ALERT_TONES: Record<AlertTone, string> = {
  error: "border-red-500/40 bg-red-500/10 text-red-800",
  warn: "border-amber-500/40 bg-amber-500/10 text-amber-800",
  ok: "border-emerald-500/40 bg-emerald-500/10 text-emerald-800",
  info: "border-primary/40 bg-primary/10 text-primary",
};

export interface AlertProps extends ComponentProps<"div"> {
  tone?: AlertTone;
}

export function Alert({ tone = "error", className, ...props }: AlertProps) {
  return (
    <div
      role={tone === "error" ? "alert" : "status"}
      className={cn("alert px-3 py-2 text-[13px]", ALERT_TONES[tone], className)}
      {...props}
    />
  );
}

export function AlertTitle({ className, ...props }: ComponentProps<"div">) {
  return <div className={cn("mb-0.5 font-semibold", className)} {...props} />;
}

export function AlertDescription({ className, ...props }: ComponentProps<"div">) {
  return <div className={cn("text-[12.5px] leading-relaxed", className)} {...props} />;
}

/* ----------------------------------------------------------------- Field */

export interface FieldProps {
  label: string;
  hint?: string;
  className?: string;
  children: ReactNode;
}

export function Field({ label, hint, className, children }: FieldProps) {
  return (
    <Label className={cn("flex flex-col gap-1 text-xs text-muted-foreground", className)}>
      {label}
      {children}
      {hint && <span className="text-xs text-muted-foreground">{hint}</span>}
    </Label>
  );
}

/* ------------------------------------------------------------ Navigation */

export const LINK_CLASS =
  "btn inline h-auto whitespace-normal p-0 text-left text-primary hover:underline";
