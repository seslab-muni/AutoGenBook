import type { ReactNode } from 'react';

// Pandoc's Markdown for one rendered reference: `*emphasis*`, `**strong**`, `<url>` autolinks,
// `[text](url)` links and backslash escapes. Anything else is text; no HTML is ever injected.
const INLINE = /\\(.)|\*\*(.+?)\*\*|\*(.+?)\*|_(.+?)_|<(https?:[^>\s]+)>|\[([^\]]+)\]\([^)\s]+\)/g;

function inline(markdown: string, keyPrefix: string): ReactNode[] {
  const out: ReactNode[] = [];
  let last = 0;
  let n = 0;
  for (const match of markdown.matchAll(INLINE)) {
    if (match.index > last) out.push(markdown.slice(last, match.index));
    const [, escaped, strong, em, emUnderscore, url, linkText] = match;
    const key = `${keyPrefix}${n++}`;
    if (escaped !== undefined) out.push(escaped);
    else if (strong !== undefined) out.push(<strong key={key}>{inline(strong, `${key}.`)}</strong>);
    else if ((em ?? emUnderscore) !== undefined)
      out.push(<em key={key}>{inline((em ?? emUnderscore)!, `${key}.`)}</em>);
    else if (url !== undefined)
      out.push(
        <span key={key} className="break-all">
          {url}
        </span>,
      );
    else if (linkText !== undefined) out.push(linkText);
    last = match.index + match[0].length;
  }
  if (last < markdown.length) out.push(markdown.slice(last));
  return out;
}

/** A bibliography entry or citation as the API rendered it (pandoc Markdown), as text with emphasis. */
export function ReferenceText({ markdown }: { markdown: string }) {
  return <>{inline(markdown, 'r')}</>;
}
