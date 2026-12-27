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
/** What "Chapter summaries and glossary" does (issue #449). */
export const CHAPTER_DIGESTS_HINT =
  "Runs end each chapter with a summary and key terms taken only from the chapter's text; exports add a glossary.";

export const EXTENDED_REVIEWS_HINT =
  'Revises a section a second time whenever a major issue is still open after the first revision; runs take longer.';
