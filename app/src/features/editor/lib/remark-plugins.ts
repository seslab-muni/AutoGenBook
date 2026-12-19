import { toString as mdastToString } from 'mdast-util-to-string';
import type { Blockquote, Paragraph, PhrasingContent, Root, Text } from 'mdast';
import { visit } from 'unist-util-visit';

import { clusterSignature, findCitations, mergeAdjacent } from './citation-keys';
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
