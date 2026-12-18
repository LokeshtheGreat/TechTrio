import React, { useEffect } from 'react';
import type { PaginationMeta } from '../api/types';

type ButtonVariant = 'primary' | 'secondary' | 'danger' | 'ghost';

interface ButtonProps extends React.ButtonHTMLAttributes<HTMLButtonElement> {
  variant?: ButtonVariant;
  size?: 'sm' | 'md';
  icon?: string;
}

export function Button({
  variant = 'primary',
  size = 'md',
  icon,
  children,
  className = '',
  type = 'button',
  ...rest
}: ButtonProps) {
  const base =
    'inline-flex items-center justify-center gap-1.5 rounded font-label transition-colors duration-state-change cursor-pointer disabled:opacity-50 disabled:cursor-not-allowed';
  const sizes = size === 'sm' ? 'px-3 py-1.5 text-label-sm' : 'px-3.5 py-2 text-label-lg';
  const variants: Record<ButtonVariant, string> = {
    primary: 'bg-light-primary text-light-on-primary hover:bg-light-primary-container',
    secondary:
      'bg-light-surface-container-lowest text-light-on-surface border border-light-outline-variant hover:bg-light-surface-container-low',
    danger: 'bg-light-error text-light-on-error hover:opacity-90',
    ghost: 'text-light-on-surface-variant hover:bg-light-surface-container-low',
  };

  return (
    <button type={type} className={`${base} ${sizes} ${variants[variant]} ${className}`} {...rest}>
      {icon && (
        <span className="material-symbols-outlined text-[18px]" aria-hidden="true">
          {icon}
        </span>
      )}
      {children}
    </button>
  );
}

type BadgeVariant = 'success' | 'warning' | 'error' | 'info' | 'neutral';

export function Badge({
  variant = 'neutral',
  dot = true,
  children,
  className = '',
}: {
  variant?: BadgeVariant;
  dot?: boolean;
  children: React.ReactNode;
  className?: string;
}) {
  const styles: Record<BadgeVariant, string> = {
    success: 'bg-success-container text-on-success-container',
    warning: 'bg-warning-container text-on-warning-container',
    error: 'bg-light-error-container text-light-on-error-container',
    info: 'bg-light-surface-variant text-light-primary',
    neutral: 'bg-light-surface-container text-light-on-surface-variant',
  };
  const dotColors: Record<BadgeVariant, string> = {
    success: 'bg-success',
    warning: 'bg-warning',
    error: 'bg-light-error',
    info: 'bg-light-primary',
    neutral: 'bg-light-outline',
  };

  return (
    <span
      role="status"
      className={`inline-flex items-center gap-1.5 px-2.5 py-0.5 rounded-full font-label text-label-sm whitespace-nowrap ${styles[variant]} ${className}`}
    >
      {dot && <span className={`w-1.5 h-1.5 rounded-full shrink-0 ${dotColors[variant]}`} aria-hidden="true" />}
      {children}
    </span>
  );
}

type AlertVariant = 'info' | 'success' | 'warning' | 'error';

export function Alert({
  variant = 'info',
  children,
  onDismiss,
  className = '',
}: {
  variant?: AlertVariant;
  children: React.ReactNode;
  onDismiss?: () => void;
  className?: string;
}) {
  const styles: Record<AlertVariant, { wrap: string; icon: string; iconColor: string }> = {
    info: {
      wrap: 'bg-light-surface-variant text-light-on-surface border-light-outline-variant',
      icon: 'info',
      iconColor: 'text-light-primary',
    },
    success: {
      wrap: 'bg-success-container text-on-success-container border-success/30',
      icon: 'check_circle',
      iconColor: 'text-success',
    },
    warning: {
      wrap: 'bg-warning-container text-on-warning-container border-warning/30',
      icon: 'warning',
      iconColor: 'text-warning',
    },
    error: {
      wrap: 'bg-light-error-container text-light-on-error-container border-light-error/30',
      icon: 'error',
      iconColor: 'text-light-error',
    },
  };
  const cfg = styles[variant];

  return (
    <div
      role="alert"
      className={`flex items-start gap-3 p-3 rounded-md border font-body text-body-md ${cfg.wrap} ${className}`}
    >
      <span className={`material-symbols-outlined text-[20px] shrink-0 mt-0.5 ${cfg.iconColor}`} aria-hidden="true">
        {cfg.icon}
      </span>
      <div className="flex-1 min-w-0">{children}</div>
      {onDismiss && (
        <button
          type="button"
          onClick={onDismiss}
          aria-label="Dismiss alert"
          className="text-current opacity-70 hover:opacity-100 p-0.5 rounded"
        >
          <span className="material-symbols-outlined text-[18px]">close</span>
        </button>
      )}
    </div>
  );
}

export function SSEStatusPill({
  status,
}: {
  status: 'connected' | 'reconnecting' | 'disconnected' | 'revoked';
  lastOutboxId?: number | null;
}) {
  const map = {
    connected: { variant: 'success' as const, label: 'Live Updates On' },
    reconnecting: { variant: 'warning' as const, label: 'Reconnecting...' },
    disconnected: { variant: 'neutral' as const, label: 'Updates Paused' },
    revoked: { variant: 'error' as const, label: 'Access Changed' },
  };
  const cfg = map[status];

  return (
    <div className="flex items-center gap-2 shrink-0">
      <Badge variant={cfg.variant}>{cfg.label}</Badge>
    </div>
  );
}

export function Modal({
  open,
  title,
  onClose,
  children,
}: {
  open: boolean;
  title: string;
  onClose: () => void;
  children: React.ReactNode;
}) {
  useEffect(() => {
    if (!open) return;
    const onKeyDown = (event: KeyboardEvent) => {
      if (event.key === 'Escape') {
        onClose();
      }
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [open, onClose]);

  if (!open) return null;

  return (
    <div className="fixed inset-0 z-50 flex items-center justify-center bg-light-on-surface/40 p-4" role="dialog" aria-modal="true">
      <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md max-w-lg w-full max-h-[90vh] flex flex-col shadow-lg overflow-hidden">
        <div className="px-5 py-3.5 border-b border-light-outline-variant flex items-center justify-between gap-3 shrink-0">
          <h2 className="font-headline text-headline-md text-light-on-surface">{title}</h2>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close dialog"
            className="p-1 rounded text-light-on-surface-variant hover:bg-light-surface-container-low shrink-0"
          >
            <span className="material-symbols-outlined text-[20px]">close</span>
          </button>
        </div>
        <div className="p-5 overflow-y-auto">{children}</div>
      </div>
    </div>
  );
}

export function PaginationBar({
  pagination,
  onPageChange,
}: {
  pagination?: PaginationMeta | null;
  onPageChange: (nextPage: number) => void;
}) {
  if (!pagination || pagination.total_pages <= 1) return null;

  return (
    <div className="flex items-center justify-between gap-3 pt-3 border-t border-light-outline-variant text-body-sm text-light-on-surface-variant">
      <span className="tabular-nums">
        Page {pagination.page} of {pagination.total_pages} ({pagination.total} total)
      </span>
      <div className="flex items-center gap-2">
        <Button
          size="sm"
          variant="secondary"
          disabled={pagination.page <= 1}
          onClick={() => onPageChange(pagination.page - 1)}
        >
          Previous
        </Button>
        <Button
          size="sm"
          variant="secondary"
          disabled={pagination.page >= pagination.total_pages}
          onClick={() => onPageChange(pagination.page + 1)}
        >
          Next
        </Button>
      </div>
    </div>
  );
}

export function EmptyState({
  icon = 'inbox',
  title,
  description,
  action,
}: {
  icon?: string;
  title: string;
  description: string;
  action?: React.ReactNode;
}) {
  return (
    <div className="bg-light-surface-container-lowest border border-light-outline-variant rounded-md p-8 text-center flex flex-col items-center gap-3">
      <span className="w-11 h-11 rounded-full bg-light-surface-container flex items-center justify-center text-light-on-surface-variant">
        <span className="material-symbols-outlined text-[24px]" aria-hidden="true">
          {icon}
        </span>
      </span>
      <div className="max-w-md flex flex-col gap-1">
        <h3 className="font-title text-title-md text-light-on-surface">{title}</h3>
        <p className="font-body text-body-md text-light-on-surface-variant">{description}</p>
      </div>
      {action && <div className="mt-1">{action}</div>}
    </div>
  );
}
