import type {
  AudienceLevel,
  LanguageCode,
  OutputFormat,
  Project,
  ProjectUpdate,
} from '@/api/types';

/** Editable project metadata, as controlled form state (`authors` is a raw comma-separated string). */
export interface ProjectFormValues {
  title: string;
  subtitle: string;
  topic: string;
  authors: string;
  targetAudience: AudienceLevel;
  outputFormat: OutputFormat;
  totalPagesBudget: number;
  equationFrequencyLevel: number;
  maxOutlineLevels: number;
  doConsiderOutline: boolean;
  doConsiderPreviousSections: boolean;
  llmModel: string;
  /** Null only on a project from before issue #185 (the engine then detects the language). */
  language: LanguageCode | null;
  /** Issue #249: a second revision round for every major issue still open after the first. */
  extendedReviews: boolean;
  /** Issue #449: a summary and key terms close each chapter, a glossary the book. */
  chapterDigests: boolean;
}

export function projectToFormValues(project: Project): ProjectFormValues {
  return {
    title: project.title,
    subtitle: project.subtitle,
    topic: project.topic,
    authors: project.authors.join(', '),
    targetAudience: project.targetAudience,
    outputFormat: project.outputFormat,
    totalPagesBudget: project.totalPagesBudget,
    equationFrequencyLevel: project.equationFrequencyLevel,
    maxOutlineLevels: project.maxOutlineLevels,
    doConsiderOutline: project.doConsiderOutline,
    doConsiderPreviousSections: project.doConsiderPreviousSections,
    llmModel: project.llmModel,
    language: project.language ?? null,
    extendedReviews: project.extendedReviews ?? false,
    chapterDigests: project.chapterDigests ?? false,
  };
}

function splitAuthors(raw: string): string[] {
  return raw
    .split(',')
    .map((author) => author.trim())
    .filter(Boolean);
}

/** `title` and `topic` non-empty and at least one author (creation fills one in; Settings keeps it). */
export function isProjectFormValid(values: ProjectFormValues): boolean {
  return (
    values.title.trim() !== '' &&
    values.topic.trim() !== '' &&
    splitAuthors(values.authors).length > 0
  );
}

function sharedFields(values: ProjectFormValues) {
  return {
    title: values.title.trim(),
    subtitle: values.subtitle.trim(),
    topic: values.topic.trim(),
    authors: splitAuthors(values.authors),
    targetAudience: values.targetAudience,
    outputFormat: values.outputFormat,
    totalPagesBudget: values.totalPagesBudget,
    equationFrequencyLevel: values.equationFrequencyLevel,
    maxOutlineLevels: values.maxOutlineLevels,
    doConsiderOutline: values.doConsiderOutline,
    doConsiderPreviousSections: values.doConsiderPreviousSections,
    // Omitted (not sent as `""`) when blank — the server rejects a blank `llmModel`.
    ...(values.llmModel.trim() ? { llmModel: values.llmModel.trim() } : {}),
    ...(values.language ? { language: values.language } : {}),
    extendedReviews: values.extendedReviews,
    chapterDigests: values.chapterDigests,
  };
}

export function formValuesToUpdate(values: ProjectFormValues): ProjectUpdate {
  return sharedFields(values);
}
