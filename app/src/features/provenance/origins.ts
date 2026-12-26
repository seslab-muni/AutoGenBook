import { Bot, CircleHelp, UserRound, type LucideIcon } from 'lucide-react';

import type { SectionProvenance } from '@/api/types';

/** Each origin's icon and name (issue #384). */
export const ORIGINS: Record<SectionProvenance['origin'], { icon: LucideIcon; label: string }> = {
  system: { icon: Bot, label: 'Drafted by the system' },
  people: { icon: UserRound, label: 'Written by people' },
  unknown: { icon: CircleHelp, label: 'From before the record' },
};
