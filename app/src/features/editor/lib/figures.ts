import { figureImageUrl } from '@/api/queries/figures';
import type { OutlineNode, Project, SourceFigure } from '@/api/types';

/**
 * Figures in section Markdown (issue #187), as the engine stores them (`engine/figures/markers.py`):
 * a figure is placed by a paragraph of its own, `![<caption>](fig:<key>)`, and referred to in the
 * prose by `[fig:<key>]`. Numbers, label words and the source credit are not stored; the engine adds
 * them at assembly (`engine/assemble/figures.py`) and the editor here, by the same rules.
 */

const ID = '[A-Za-z0-9_]+';
/** A paragraph that is one placement and nothing else. */
const LONE_PLACEMENT = new RegExp(
  `^!\\[((?:[^\\[\\]\\n]|\\[[^\\[\\]\\n]*\\])*)\\]\\(fig:(${ID})\\)$`,
);
/** An in-text reference (`[fig:key]`, not an image and not a link). */
const REFERENCE_PATTERN = new RegExp(`(?<![!\\w])\\[fig:(${ID})\\](?!\\()`, 'g');
const SENTENCE_START = /(?:^|[.!?]\s+|\n\s*|^\s*[-*+]\s+)$/;
const FIG_URL = new RegExp(`^fig:(${ID})$`);

/** An image of an exported Markdown file: `](figures/<key>.<ext>)` (the bundle's `figures/` folder). */
const EXPORTED_FIGURE = new RegExp(`\\]\\(figures/(${ID})\\.(?:png|jpe?g|webp|gif)\\)`, 'g');

/**
 * Exported Markdown with its `figures/...` images pointing at the project's figure thumbnails, so a
 * preview shows the pictures the bundle carries (the files themselves are only in the zip).
 */
export function withFigureThumbnails(markdown: string, projectId: string): string {
  return markdown.replace(
    EXPORTED_FIGURE,
    (_match, key: string) => `](${figureImageUrl(projectId, key, 'thumb')})`,
  );
}

/** The figure key of a `fig:<key>` image URL, or null. */
export function figureKeyOfUrl(url: string): string | null {
  return FIG_URL.exec(url)?.[1] ?? null;
}

/** `{ caption, key }` of a block whose source is one placement, or null. */
export function lonePlacement(source: string): { caption: string; key: string } | null {
  const match = LONE_PLACEMENT.exec(source.trim());
  return match ? { caption: match[1]!, key: match[2]! } : null;
}

export interface FigureReferenceMatch {
  index: number;
  length: number;
  key: string;
}

/** Every `[fig:key]` reference in `value`. */
export function findFigureReferences(value: string): FigureReferenceMatch[] {
  const out: FigureReferenceMatch[] = [];
  for (const match of value.matchAll(REFERENCE_PATTERN)) {
    out.push({ index: match.index, length: match[0].length, key: match[1]! });
  }
  return out;
}

/** Whether a reference preceded by `before` starts a sentence (its abbreviation is capitalised). */
export function startsSentence(before: string): boolean {
  return SENTENCE_START.test(before);
}

const MAX_CAPTION = 200;

/**
 * A caption as the engine prints and stores it (`engine/figures/markers.py:clean_caption`): one
 * line of plain text without bracketed parts (citation keys - the credit line cites the source -
 * or anything that would end the marker), no emphasis around it, at most 200 characters.
 */
export function cleanCaption(caption: string): string {
  let text = caption.replace(/\[[^\]]*\]/g, '').replace(/[[\]\r\n]+/g, ' ');
  text = text
    .replace(/\s+/g, ' ')
    .trim()
    .replace(/^[*_ ]+|[*_ ]+$/g, '')
    .trim();
  text = text.replace(/\s+([.,;:])/g, '$1');
  if (text.length > MAX_CAPTION) {
    const cut = text.slice(0, MAX_CAPTION);
    const space = cut.lastIndexOf(' ');
    text = `${(space >= 0 ? cut.slice(0, space) : cut).replace(/[,;:]+$/, '')}…`;
  }
  return text;
}

/**
 * The caption a placed figure is printed with (`engine/assemble/figures.py:_caption`): the written
 * one, else the figure's own, else its label - ending in one full stop (empty when there is none).
 */
export function printedCaption(written: string, own: string, label: string): string {
  const text = (cleanCaption(written) || cleanCaption(own) || label).replace(/\.+$/, '');
  return text ? `${text}.` : '';
}

export function placementSource(key: string, caption: string): string {
  return `![${cleanCaption(caption)}](fig:${key})`;
}

export function referenceSource(key: string): string {
  return `[fig:${key}]`;
}

// ---- language -------------------------------------------------------------------------------

const FIGURE_LABEL: Record<string, string> = {
  cs: 'Obrázek',
  sk: 'Obrázok',
  de: 'Abbildung',
  pl: 'Rysunek',
  fr: 'Figure',
  es: 'Figura',
  it: 'Figura',
  pt: 'Figura',
  nl: 'Figuur',
  hu: 'ábra',
  uk: 'Рисунок',
};
const FIGURE_REF: Record<string, string> = {
  cs: 'obr.',
  sk: 'obr.',
  de: 'Abb.',
  pl: 'rys.',
  fr: 'fig.',
  es: 'fig.',
  it: 'fig.',
  pt: 'fig.',
  nl: 'fig.',
  hu: 'ábra',
  uk: 'рис.',
};
const TABLE_LABEL: Record<string, string> = {
  cs: 'Tabulka',
  sk: 'Tabuľka',
  de: 'Tabelle',
  pl: 'Tabela',
  fr: 'Tableau',
  es: 'Tabla',
  it: 'Tabella',
  pt: 'Tabela',
  nl: 'Tabel',
  hu: 'táblázat',
  uk: 'Таблиця',
};
const TABLE_REF: Record<string, string> = {
  cs: 'tab.',
  sk: 'tab.',
  de: 'Tab.',
  pl: 'tab.',
  fr: 'tabl.',
  es: 'tabla',
  it: 'tab.',
  pt: 'tab.',
  nl: 'tab.',
  hu: 'táblázat',
  uk: 'табл.',
};
const SOURCE_WORD: Record<string, string> = {
  cs: 'Zdroj:',
  sk: 'Zdroj:',
  de: 'Quelle:',
  pl: 'Źródło:',
  fr: 'Source :',
  es: 'Fuente:',
  it: 'Fonte:',
  pt: 'Fonte:',
  nl: 'Bron:',
  hu: 'Forrás:',
  uk: 'Джерело:',
};

export interface FigureWords {
  /** "Obrázek", "Figure". */
  label: string;
  /** "obr.", "Fig.". */
  reference: string;
  /** "Zdroj:", "Source:". */
  source: string;
  /** A rebuilt table's: "Tabulka", "Table". */
  tableLabel: string;
  /** "tab.", "Tab.". */
  tableReference: string;
}

export function figureWords(language: string): FigureWords {
  return {
    label: FIGURE_LABEL[language] ?? 'Figure',
    reference: FIGURE_REF[language] ?? 'Fig.',
    source: SOURCE_WORD[language] ?? 'Source:',
    tableLabel: TABLE_LABEL[language] ?? 'Table',
    tableReference: TABLE_REF[language] ?? 'Tab.',
  };
}

/**
 * "obr. 3.2", "Obr. 3.2" at the start of a sentence (a no-break space before the number, as
 * printed); "tab. 1.1" for a rebuilt table.
 */
export function referenceText(
  words: FigureWords,
  number: string,
  sentenceStart: boolean,
  table = false,
): string {
  const word = table ? words.tableReference : words.reference;
  const short = sentenceStart ? word.slice(0, 1).toUpperCase() + word.slice(1) : word;
  return `${short}\u00a0${number}`;
}

// The engine's stopword profiles (`engine/spec/language.py`): the book's language is detected from
// the spec text the same way, so the editor labels figures as the assembled book will.
const PROFILES: Record<string, Set<string>> = {
  cs: new Set(
    'a se na je že v ve to pro s z do jako ale jsou by k o které který která nebo při jak také tak jeho není být jsme byl'.split(
      ' ',
    ),
  ),
  sk: new Set(
    'a sa na je že v vo to pre s z do ako ale sú by k o ktoré ktorý ktorá alebo pri aj tak jeho nie byť sme bol'.split(
      ' ',
    ),
  ),
  en: new Set(
    'the and of to in is that for it with as on are be this by an or from which not at was were'.split(
      ' ',
    ),
  ),
  de: new Set(
    'der die und in den von zu das mit sich des auf für ist im dem nicht ein eine als auch es an'.split(
      ' ',
    ),
  ),
  pl: new Set('i w na z się do nie to że jest o jak po co ale od za dla przez są być'.split(' ')),
  fr: new Set(
    'le la les de des et en un une du est que pour dans qui par pas sur au avec ce'.split(' '),
  ),
  es: new Set('el la de que y en los del se las por un para con una es al lo como más'.split(' ')),
  it: new Set(
    'il di che la e per un in una non sono del della le si con da come al dei'.split(' '),
  ),
};
const CS_ONLY = /[ěřů]/;
const SK_ONLY = /[äôľĺŕ]/;

export function detectLanguage(text: string, fallback = 'en'): string {
  const sample = text.slice(0, 20000);
  const tokens = sample.toLocaleLowerCase().match(/[\p{L}\p{N}_]+/gu) ?? [];
  if (tokens.length < 3) return fallback;
  let best = fallback;
  let bestScore = -1;
  for (const [language, words] of Object.entries(PROFILES)) {
    const score = tokens.filter((token) => words.has(token)).length / tokens.length;
    if (score > bestScore) {
      best = language;
      bestScore = score;
    }
  }
  if (best === 'cs' || best === 'sk') {
    const lower = sample.toLocaleLowerCase();
    const cs = CS_ONLY.test(lower);
    const sk = SK_ONLY.test(lower);
    if (cs && !sk) best = 'cs';
    else if (sk && !cs) best = 'sk';
  }
  return bestScore >= 0.05 ? best : fallback;
}

const LANGUAGE_ALIASES: Record<string, string> = {
  czech: 'cs',
  čeština: 'cs',
  cestina: 'cs',
  cz: 'cs',
  česky: 'cs',
  slovak: 'sk',
  slovenčina: 'sk',
  slovencina: 'sk',
  english: 'en',
  angličtina: 'en',
  anglictina: 'en',
  german: 'de',
  deutsch: 'de',
  němčina: 'de',
  polish: 'pl',
  french: 'fr',
  spanish: 'es',
  italian: 'it',
  portuguese: 'pt',
  dutch: 'nl',
  hungarian: 'hu',
  ukrainian: 'uk',
};
const LANGUAGE_LABEL = /(?:^|\n)\s*(?:language|jazyk)\s*:\s*([^\n]+)/i;

function normalizeLanguage(value: string): string | null {
  const lowered = value.trim().toLocaleLowerCase();
  const word = lowered.split(/[\s_(,;.-]/)[0] ?? '';
  const alias = LANGUAGE_ALIASES[lowered] ?? LANGUAGE_ALIASES[word];
  if (alias) return alias;
  return /^[a-z]{2}$/.test(word) ? word : null;
}

/**
 * The book's language, as the engine resolves it from the spec the API writes: a `Language:` line,
 * else detection over the spec's text (title, topic, requirements, the outline's titles and briefs).
 */
export function documentLanguage(
  project: Pick<Project, 'title' | 'subtitle' | 'topic' | 'additionalRequirements'> | undefined,
  nodes: readonly Pick<OutlineNode, 'title' | 'summary'>[],
): string {
  if (!project) return 'en';
  const requirements = project.additionalRequirements ?? '';
  for (const text of [requirements, project.topic]) {
    const label = LANGUAGE_LABEL.exec(text)?.[1];
    const language = label ? normalizeLanguage(label) : null;
    if (language) return language;
  }
  const spec = [
    project.title,
    project.subtitle,
    project.topic,
    requirements,
    ...nodes.flatMap((node) => [node.title, node.summary]),
  ].join('\n');
  return detectLanguage(spec);
}

// ---- the Write view's reference atoms ------------------------------------------------------

/** The label of a reference atom: its key, marked when the reference starts a sentence. */
export function figrefLabel(key: string, sentenceStart: boolean): string {
  return sentenceStart ? `^${key}` : key;
}

export function parseFigrefLabel(label: string): { key: string; sentenceStart: boolean } {
  return label.startsWith('^')
    ? { key: label.slice(1), sentenceStart: true }
    : { key: label, sentenceStart: false };
}

/** Whether a `[fig:key]` reference starts at `index` of `text` (the serializer keeps its `[`). */
export function figureReferenceAt(text: string, index: number): boolean {
  const match = findFigureReferences(text.slice(Math.max(0, index - 1)));
  return match.some((ref) => ref.index === (index > 0 ? 1 : 0));
}

/** A table picture the engine rebuilt as a table (its cells confirmed): printed as a table. */
export function isRebuiltTable(figure: SourceFigure | undefined): boolean {
  return figure?.kind === 'table' && (figure.table?.length ?? 0) > 0;
}
