import type { AudienceLevel, OutputFormat } from '@/api/types';

export const AUDIENCE_LABELS: Record<AudienceLevel, string> = {
  undergraduate: 'Undergraduate',
  graduate: 'Graduate',
  phd_researcher: 'PhD / researcher',
  industry_practitioner: 'Industry practitioner',
};

export const OUTPUT_FORMAT_LABELS: Record<OutputFormat, string> = {
  markdown: 'Markdown',
  latex: 'LaTeX',
  pdf: 'PDF',
};

/** The one sentence the owner asked for (issue #249): what "Extended reviews" does and what it costs. */
export const EXTENDED_REVIEWS_HINT =
  'Revises a section a second time whenever a major issue is still open after the first revision; runs take longer.';
