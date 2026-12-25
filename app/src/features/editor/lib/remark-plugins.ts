import { toString as mdastToString } from 'mdast-util-to-string';
import type { Blockquote, Image, Paragraph, PhrasingContent, Root, Text } from 'mdast';
import { visit } from 'unist-util-visit';

import { clusterSignature, findCitations, mergeAdjacent } from './citation-keys';
import {
  figureKeyOfUrl,
  findFigureReferences,
  isLoneReferences,
  lonePlacement,
  paragraphAround,
  referenceForm,
  startsSentence,
} from './figures';
import { alignValueToSource } from './source-map';

/**
 * Remark plugin: turns every citation cluster (`findCitations` + `mergeAdjacent`: the engine's
 * `[kb_…]`-style keys, pandoc-style `[@key]` and legacy `\cite{key}`) into a `span` carrying a
 * plain `citekey` attribute, the cluster's signature (its keys `|`-joined), rendered as a `<CitationChip>` by `MarkdownView`'s `span` component override (a real
 * `citekey`-less `span` stays a plain `<span>` — this reuses the tag rather than inventing one so
 * `react-markdown`'s `Components` type, keyed by `JSX.IntrinsicElements`, stays satisfied). Runs
 * on plain `text` nodes only, so it never touches math nodes (`remark-math` has already split
 * those into `math`/`inlineMath` node types by the time this plugin sees the tree), links or
 * footnote references.
 */
export function remarkCitations() {
  return (tree: Root, file: { value?: unknown }) => {
    const source = typeof file.value === 'string' ? file.value : '';
    visit(tree, 'text', (node: Text, index, parent) => {
      if (!parent || index === undefined) return;
      const value = node.value;
      if (findCitations(value).length === 0) return;

      // Source offsets of each piece, by aligning the text with its source slice (escapes,
      // entities and block-quote prefixes make them differ); pieces stay unpositioned only when
      // the alignment fails, and are then skipped by highlights and selection mapping.
      const origin = node.position?.start.offset;
      const endOffset = node.position?.end.offset;
      const map =
        origin != null && endOffset != null && source
          ? alignValueToSource(value, source.slice(origin, endOffset))
          : null;
      // `\[kb_…]`: the escape is gone from the text, the source still has it.
      const citations = mergeAdjacent(
        value,
        findCitations(
          value,
          (i) => map != null && origin != null && source.charCodeAt(origin + map[i]! - 1) === 92,
        ),
      );
      if (citations.length === 0) return;
      const placed = <T extends PhrasingContent>(piece: T, from: number, to: number): T => {
        if (!map || origin == null || !node.position || to <= from) return piece;
        const { start, end } = node.position;
        const startOffset = origin + map[from]!;
        const endOfPiece = origin + map[to - 1]! + 1;
        return {
          ...piece,
          position: {
            start: { line: start.line, column: start.column, offset: startOffset },
            end: { line: end.line, column: end.column, offset: endOfPiece },
          },
        };
      };
      const replacement: PhrasingContent[] = [];
      let lastEnd = 0;
      for (const match of citations) {
        if (match.index > lastEnd) {
          replacement.push(
            placed(
              { type: 'text', value: value.slice(lastEnd, match.index) },
              lastEnd,
              match.index,
            ),
          );
        }
        // One span per cluster (`[a] [b]` and `[a; b]` alike), as the engine renders one citation.
        replacement.push(
          placed(
            {
              type: 'text',
              value: match.keys.map((key) => `@${key}`).join(' '),
              data: {
                hName: 'span',
                hProperties: { citekey: clusterSignature(match.keys) },
              },
            } as unknown as PhrasingContent,
            match.index,
            match.index + match.length,
          ),
        );
        lastEnd = match.index + match.length;
      }
      if (lastEnd < value.length) {
        replacement.push(
          placed({ type: 'text', value: value.slice(lastEnd) }, lastEnd, value.length),
        );
      }

      const siblings = parent.children as PhrasingContent[];
      siblings.splice(index, 1, ...replacement);
      return index + replacement.length;
    });
  };
}

/** One match in a text node: its extent in the node's value and what replaces it. */
interface TextToken {
  index: number;
  length: number;
  pieces: PhrasingContent[];
}

/**
 * Replaces tokens in every `text` node of `tree` with other phrasing content, keeping source
 * positions: each piece is positioned on its token's source range (escapes, entities and
 * block-quote prefixes make a text differ from its source slice; pieces stay unpositioned only
 * when the alignment fails, and are then skipped by highlights and selection mapping).
 * `tokensOf` gets the node's value and, per value index, its offset in `source` (null when the
 * text cannot be aligned).
 */
function replaceInTextNodes(
  tree: Root,
  source: string,
  tokensOf: (value: string, offsetOf: (index: number) => number | null) => TextToken[],
) {
  visit(tree, 'text', (node: Text, index, parent) => {
    if (!parent || index === undefined) return;
    const value = node.value;
    const origin = node.position?.start.offset;
    const endOffset = node.position?.end.offset;
    let map: Int32Array | null | undefined;
    const alignment = () => {
      if (map === undefined) {
        map =
          origin != null && endOffset != null && source
            ? alignValueToSource(value, source.slice(origin, endOffset))
            : null;
      }
      return map;
    };
    const offsetOf = (at: number) => {
      const aligned = alignment();
      return aligned && origin != null ? origin + aligned[at]! : null;
    };
    const tokens = tokensOf(value, offsetOf);
    if (tokens.length === 0) return;

    const placed = <T extends PhrasingContent>(piece: T, from: number, to: number): T => {
      const aligned = alignment();
      if (!aligned || origin == null || !node.position || to <= from) return piece;
      const { start, end } = node.position;
      return {
        ...piece,
        position: {
          start: { line: start.line, column: start.column, offset: origin + aligned[from]! },
          end: { line: end.line, column: end.column, offset: origin + aligned[to - 1]! + 1 },
        },
      };
    };
    const replacement: PhrasingContent[] = [];
    let lastEnd = 0;
    for (const token of tokens) {
      if (token.index > lastEnd) {
        replacement.push(
          placed({ type: 'text', value: value.slice(lastEnd, token.index) }, lastEnd, token.index),
        );
      }
      for (const piece of token.pieces) {
        replacement.push(placed(piece, token.index, token.index + token.length));
      }
      lastEnd = token.index + token.length;
    }
    if (lastEnd < value.length) {
      replacement.push(
        placed({ type: 'text', value: value.slice(lastEnd) }, lastEnd, value.length),
      );
    }

    const siblings = parent.children as PhrasingContent[];
    siblings.splice(index, 1, ...replacement);
    return index + replacement.length;
  });
}

/** A text node rendered as a `span` with plain attributes (see `remarkCitations`). */
function spanPiece(value: string, properties: Record<string, string>): PhrasingContent {
  return {
    type: 'text',
    value,
    data: { hName: 'span', hProperties: properties },
  } as unknown as PhrasingContent;
}

type Marked = { data?: { hProperties?: Record<string, string> } };
const propsOf = (node: unknown): Record<string, string> | undefined =>
  (node as Marked).data?.hProperties;
// What may stand between a citation and a figure reference in its own parentheses: the opening
// parenthesis and a short carrier ("viz ", "see "), as the engine's `_OWN_PARENS_RE` reads it.
const OPENING = /^[ \t]*\(((?:[^()[\]\n]{0,12}[ \t])?)$/;

/**
 * Remark plugin (after `remarkFigures` and `remarkCitations`, issue #337): a citation cluster
 * followed by a figure reference in parentheses of its own ("[kb_…] ([fig:x])", or a bare one the
 * engine puts into parentheses) is marked so the view prints them as the book does: the citation
 * span gets `citejoin`, and the text between them becomes a `span` with `citesep` (the cluster's
 * signature) and `citeprefix` (the carrier word). Whether they join depends on how the style
 * renders the cluster (`parentheticalInner`), which only the view knows; unjoined, the separator
 * prints its own text.
 */
export function remarkJoinedReferences() {
  return (tree: Root) => {
    visit(tree, (node) => {
      const children = (node as { children?: PhrasingContent[] }).children;
      if (!Array.isArray(children)) return;
      for (let i = 0; i < children.length; i++) {
        const signature = propsOf(children[i])?.['citekey'];
        if (signature === undefined) continue;
        let j = i + 1;
        let between = '';
        while (j < children.length && children[j]!.type === 'text' && !propsOf(children[j])) {
          between += (children[j] as Text).value;
          j++;
        }
        const reference = children[j];
        const after = children[j + 1];
        const opening = OPENING.exec(between);
        if (
          !opening ||
          j === i + 1 ||
          propsOf(reference)?.['figref'] === undefined ||
          after?.type !== 'text' ||
          propsOf(after) ||
          !(after as Text).value.startsWith(')')
        ) {
          continue;
        }
        propsOf(children[i])!['citejoin'] = 'true';
        const first = children[i + 1]!;
        const last = children[j - 1]!;
        const separator = spanPiece(between, { citesep: signature, citeprefix: opening[1]! });
        if (first.position && last.position) {
          separator.position = { start: first.position.start, end: last.position.end };
        }
        children.splice(i + 1, j - i - 1, separator);
        i += 2;
      }
    });
  };
}

/** The `fig:` image of a paragraph that holds nothing else (a figure placement), or null. */
export function loneFigureImage(node: Paragraph): Image | null {
  const meaningful = node.children.filter(
    (child) => child.type !== 'text' || child.value.trim() !== '',
  );
  const only = meaningful.length === 1 ? meaningful[0] : undefined;
  return only?.type === 'image' && figureKeyOfUrl(only.url) !== null ? only : null;
}

/**
 * Remark plugin for figures (issue #187, `lib/figures.ts`): a top-level paragraph that is one
 * `![caption](fig:<key>)` becomes a `figure` element carrying `figurekey`/`figurecaption` (and no
 * children: `MarkdownView`'s `figure` override draws it), a `fig:` image anywhere else a `span`
 * with `figurekey` (drawn as an inline picture), and every `[fig:<key>]` in the text a `span` with
 * `figref` (and `figstart` when it begins a sentence, where its abbreviation is capitalised).
 */
export function remarkFigures() {
  return (tree: Root, file: { value?: unknown }) => {
    const source = typeof file.value === 'string' ? file.value : '';
    // Top-level paragraphs only: what the Write view shows as a figure block and what is numbered.
    // A figure placed again is marked: the assembly prints it once, at the first placement.
    const placed = new Set<string>();
    for (const node of tree.children) {
      if (node.type !== 'paragraph') continue;
      const from = node.position?.start.offset;
      const to = node.position?.end.offset;
      if (from != null && to != null && isLoneReferences(source.slice(from, to))) {
        // Not printed (`referenceForm`): hidden, its source offsets kept for selection mapping.
        node.data = { hProperties: { hidden: true } };
        continue;
      }
      const image = loneFigureImage(node);
      if (!image) continue;
      // The caption as written (the engine cleans the source text, not Markdown's plain alt).
      const start = image.position?.start.offset;
      const end = image.position?.end.offset;
      const written =
        start != null && end != null ? lonePlacement(source.slice(start, end))?.caption : undefined;
      const key = figureKeyOfUrl(image.url)!;
      node.children = [];
      node.data = {
        hName: 'figure',
        hProperties: {
          figurekey: key,
          figurecaption: written ?? image.alt ?? '',
          ...(placed.has(key) ? { figurerepeat: 'true' } : {}),
        },
      };
      placed.add(key);
    }
    visit(tree, 'image', (node: Image) => {
      const key = figureKeyOfUrl(node.url);
      if (key === null) return;
      node.data = {
        hName: 'span',
        hProperties: { figurekey: key, figurecaption: node.alt ?? '' },
      };
    });
    replaceInTextNodes(tree, source, (value, offsetOf) =>
      findFigureReferences(value).map((ref) => {
        const at = offsetOf(ref.index);
        const before = at === null ? value.slice(0, ref.index) : source.slice(0, at);
        const [paragraph, rest] =
          at === null
            ? [value.slice(0, ref.index), value.slice(ref.index + ref.length)]
            : paragraphAround(source, at, at + ref.length);
        const form = referenceForm(paragraph, rest, ref.key);
        const span = spanPiece(
          value.slice(ref.index, ref.index + ref.length),
          startsSentence(before) ? { figref: ref.key, figstart: 'true' } : { figref: ref.key },
        );
        if (form === 'paren') {
          return {
            index: ref.index,
            length: ref.length,
            pieces: [
              { type: 'text', value: '(' } as PhrasingContent,
              span,
              { type: 'text', value: ')' } as PhrasingContent,
            ],
          };
        }
        if (form === 'drop') {
          // Not printed, with its parentheses when it stood alone in them and the space before.
          let start = ref.index;
          let end = ref.index + ref.length;
          if (value[start - 1] === '(' && value[end] === ')') {
            start -= 1;
            end += 1;
          }
          while (start > 0 && /[ \t]/.test(value[start - 1]!)) start -= 1;
          return { index: start, length: end - start, pieces: [] };
        }
        return { index: ref.index, length: ref.length, pieces: [span] };
      }),
    );
  };
}

const CALLOUT_KEYWORDS = ['Theorem', 'Lemma', 'Definition', 'Proof', 'Example'] as const;
export type CalloutKind = (typeof CALLOUT_KEYWORDS)[number];

const CALLOUT_PATTERN = new RegExp(`^(${CALLOUT_KEYWORDS.join('|')})\\b`);

/**
 * Remark plugin: a blockquote whose first paragraph starts with
 * `**Theorem**`/`**Lemma**`/`**Definition**`/`**Proof**`/`**Example**`
 * (optionally followed by punctuation, e.g. `**Theorem 1.1**:`) gets
 * `calloutkind`/`calloutlabel` attributes attached to its (still plain
 * `<blockquote>`) hast node, so `MarkdownView`'s `blockquote` component
 * override can render it as a `<Callout>` card instead — no new tag name,
 * for the same `Components`-typing reason as `remarkCitations`.
 */
export function calloutOf(node: Blockquote): { kind: CalloutKind; label: string } | null {
  const firstParagraph = node.children[0];
  if (!firstParagraph || firstParagraph.type !== 'paragraph') return null;
  const firstChild = firstParagraph.children[0];
  if (!firstChild || firstChild.type !== 'strong') return null;
  const label = mdastToString(firstChild).trim();
  const kindMatch = CALLOUT_PATTERN.exec(label);
  return kindMatch ? { kind: kindMatch[1] as CalloutKind, label } : null;
}

export function remarkCallouts() {
  return (tree: Root) => {
    visit(tree, 'blockquote', (node: Blockquote) => {
      const callout = calloutOf(node);
      if (!callout) return;
      const firstParagraph = node.children[0] as Paragraph;

      // Drop the leading `**Theorem 1.1**` (and any immediately-following
      // punctuation like `:`/`—`) from the visible body — it's shown as the
      // card's header instead (see `Callout`).
      const rest = firstParagraph.children.slice(1);
      const next = rest[0];
      if (next?.type === 'text') {
        next.value = next.value.replace(/^[\s:.–—-]+/, '');
      }
      firstParagraph.children = rest;

      (node as Blockquote & { data?: Record<string, unknown> }).data = {
        hProperties: { calloutkind: callout.kind, calloutlabel: callout.label },
      };
    });
  };
}
