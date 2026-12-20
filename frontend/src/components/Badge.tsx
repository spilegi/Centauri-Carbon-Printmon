import type { ReactNode } from 'react';
import type { Tone } from '../health';

export interface BadgeProps {
  tone?: Tone;
  title?: string;
  children: ReactNode;
  className?: string;
}

export function Badge({ tone = 'muted', title, children, className }: BadgeProps) {
  const cls = ['badge', `badge-${tone}`, className ?? ''].filter(Boolean).join(' ');
  return (
    <span className={cls} title={title}>
      {children}
    </span>
  );
}
