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

/**
 * How a reference prints (`engine/figures/markers.py:tidy_references`, the same rules): `paren`
 * - a bare reference closing a clause with no carrier word before it ("... improvement
 * [fig:x].") goes into parentheses; `drop` - a reference standing as a paragraph of its own, or
 * a second one to the same figure in a paragraph that stands alone in parentheses or would go
 * into them, is not printed; `keep` otherwise. `before`/`after`: the source text of its
 * paragraph before and after the marker.
 */
export type ReferenceForm = 'keep' | 'paren' | 'drop';

// Right before the marker / up to three words before it (`CARRIER_WORDS`, `CLAUSE_CARRIERS`).
const CARRIER_WORDS = new Set(
  (
    'see in on as from of and or with cf to by at under per like than ' +
    'for into between unlike versus vs is are was were be namely compare ' +
    'viz v ve na z ze a i s se podle dle jak do k ke o než nebo srov ' +
    'od u pro při po mezi za před oproti je jsou byl byla bylo tj shrnuje ' +
    'ukazuje zachycuje znázorňuje uvádí popisuje shows summarises summarizes illustrates depicts'
  ).split(' '),
);
const CLAUSE_CARRIERS = new Set(['as', 'see', 'cf', 'like', 'jak', 'viz', 'srov', 'podle', 'dle']);
// Only a sentence's end: before a comma the clause may go on with the reference as its subject.
const TRAILING = /^[ \t]*(?:[.!?…]|$)/;
// The clause before a marker (a soft line break is a space in Markdown).
const CLAUSE = /[^,;:.!?()]*$/;
const CODE =
  /```[\s\S]*?```|~~~[\s\S]*?~~~|`[^`\n]+`|\$\$[\s\S]*?\$\$|(?<![\\$])\$(?=\S)[^$\n]*?(?<=\S)\$(?!\d)/g;
const HEADING_LINE = /^#{1,6}[ \t][^\n]*$/;
const LONE_REFERENCES = /^[ \t]*(?:\(?\[fig:[A-Za-z0-9_]+\]\)?[ \t.,;]*)+[ \t]*$/;

/** A paragraph that is nothing but references: a placement the writer botched, never printed. */
export function isLoneReferences(paragraph: string): boolean {
  return LONE_REFERENCES.test(paragraph);
}

export function referenceForm(before: string, after: string, key: string): ReferenceForm {
  if (LONE_REFERENCES.test(before + `[fig:${key}]` + after)) return 'drop';
  const alone = before.endsWith('(') && after.startsWith(')');
  const clause = (CLAUSE.exec(before)?.[0] ?? '').match(/[\p{L}\p{N}_]+/gu) ?? [];
  const last = clause.at(-1)?.toLocaleLowerCase();
  const opened = (before.match(/\(/g) ?? []).length - (before.match(/\)/g) ?? []).length;
  const bare =
    !alone &&
    !before.endsWith('(') &&
    opened <= 0 &&
    last !== undefined &&
    !CARRIER_WORDS.has(last) &&
    !clause.slice(-3).some((word) => CLAUSE_CARRIERS.has(word.toLocaleLowerCase())) &&
    TRAILING.test(after);
  // Code and math hold no references (the engine's `CODE_RE` protects them).
  const seen = findFigureReferences(before.replace(CODE, '')).some((ref) => ref.key === key);
  if (seen && (alone || bare)) return 'drop';
  return bare ? 'paren' : 'keep';
}

/**
 * The paragraph around source offset `index` of `text`: its text before and after `index`.
 * Blank lines end a paragraph, and so does a heading line, a block of its own (the engine's
 * `markers._blocks`).
 */
export function paragraphAround(text: string, index: number, end = index): [string, string] {
  const gap = /\n[ \t]*\n/g;
  let start = 0;
  let stop = text.length;
  for (const match of text.matchAll(gap)) {
    if (match.index + match[0].length <= index) start = match.index + match[0].length;
    else if (match.index >= end) {
      stop = match.index;
      break;
    }
  }
  let at = start;
  for (const line of text.slice(start, index).split('\n')) {
    const next = at + line.length + 1;
    if (next <= index && HEADING_LINE.test(line)) start = next;
    at = next;
  }
  at = end;
  for (const line of text.slice(end, stop).split('\n')) {
    if (at > end && HEADING_LINE.test(line)) {
      stop = at - 1;
      break;
    }
    at += line.length + 1;
  }
  return [text.slice(start, index), text.slice(end, stop)];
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

/**
 * The label of a reference atom: its key, marked when the reference starts a sentence (`^`), is
 * printed in parentheses (`(`) or is not printed (`~`) - see `referenceForm`.
 */
export function figrefLabel(
  key: string,
  sentenceStart: boolean,
  form: ReferenceForm = 'keep',
): string {
  const mark = form === 'paren' ? '(' : form === 'drop' ? '~' : '';
  return `${mark}${sentenceStart ? '^' : ''}${key}`;
}

export function parseFigrefLabel(label: string): {
  key: string;
  sentenceStart: boolean;
  form: ReferenceForm;
} {
  const form: ReferenceForm = label.startsWith('(')
    ? 'paren'
    : label.startsWith('~')
      ? 'drop'
      : 'keep';
  const rest = form === 'keep' ? label : label.slice(1);
  return rest.startsWith('^')
    ? { key: rest.slice(1), sentenceStart: true, form }
    : { key: rest, sentenceStart: false, form };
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
