import type { SourceType } from '@/api/types';

/** Mirrors the API's `KB_ELIGIBLE_EXTENSIONS` (`api/application/files.py`) / `EXTENSION_KB_ELIGIBLE`
 * in `src/mocks/handlers.ts` — documents the knowledge base indexes, and pictures (one figure
 * each). Used to warn *before* upload; the server's `kbEligible` on the returned `File` is still
 * the source of truth. */
export const KB_ELIGIBLE_EXTENSIONS = new Set([
  'pdf',
  'docx',
  'pptx',
  'md',
  'txt',
  'png',
  'jpg',
  'jpeg',
  'webp',
  'gif',
]);

const EXTENSION_SOURCE_TYPE: Record<string, SourceType> = {
  pdf: 'pdf',
  docx: 'doc',
  pptx: 'ppt',
  md: 'md',
  txt: 'txt',
  png: 'image',
  jpg: 'image',
  jpeg: 'image',
  webp: 'image',
  gif: 'image',
};

export const SOURCE_TYPE_LABELS: Record<SourceType, string> = {
  pdf: 'PDF',
  doc: 'Doc',
  ppt: 'Slides',
  md: 'Markdown',
  txt: 'Text',
  slides: 'Slides',
  arxiv: 'arXiv',
  notes: 'Notes',
  bibtex: 'BibTeX',
  latex: 'LaTeX',
  url: 'Web URL',
  book: 'Book',
  dataset: 'Dataset',
  image: 'Image',
};

export function extensionOf(filename: string): string {
  return filename.slice(filename.lastIndexOf('.') + 1).toLowerCase();
}

export function isKbEligibleFilename(filename: string): boolean {
  return KB_ELIGIBLE_EXTENSIONS.has(extensionOf(filename));
}

export function inferSourceType(filename: string): SourceType {
  return EXTENSION_SOURCE_TYPE[extensionOf(filename)] ?? 'notes';
}

export function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const units = ['KB', 'MB', 'GB'];
  let value = bytes / 1024;
  let unitIndex = 0;
  while (value >= 1024 && unitIndex < units.length - 1) {
    value /= 1024;
    unitIndex += 1;
  }
  return `${value.toFixed(1)} ${units[unitIndex]}`;
}

export function formatDate(iso: string): string {
  return new Date(iso).toLocaleDateString(undefined, {
    year: 'numeric',
    month: 'short',
    day: 'numeric',
  });
}
