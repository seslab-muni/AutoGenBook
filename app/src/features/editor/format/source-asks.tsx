import { useEffect, useState } from 'react';
import { createPortal } from 'react-dom';

import { CitationPicker, type CitableSource } from '@/features/editor/wysiwyg/citation-picker';
import { LinkPopover } from '@/features/editor/wysiwyg/link-popover';

import type { AskAnchor, SourceFormatBridge } from './source-bridge';

type Ask =
  | {
      kind: 'link';
      current: string | null;
      anchor: AskAnchor;
      resolve: (value: string | null) => void;
    }
  | { kind: 'cite'; anchor: AskAnchor; resolve: (value: string | null) => void };

/**
 * The Source view's prompts for its formatting commands (issue #487): the Write view's own link form
 * and citation picker, opened by the selection. Registers itself on the bridge while mounted.
 */
export function SourceAsks({
  bridge,
  citableSources,
  citableSourcesLoading = false,
}: {
  bridge: SourceFormatBridge;
  citableSources: readonly CitableSource[];
  citableSourcesLoading?: boolean;
}) {
  const [ask, setAsk] = useState<Ask | null>(null);

  useEffect(() => {
    // The prompt that is open: a new one, or this host going away (a run starts writing the
    // section), settles it as cancelled, so no command waits on it for ever.
    let open: ((value: string | null) => void) | null = null;
    const settleOpen = () => {
      const resolve = open;
      open = null;
      resolve?.(null);
    };
    const start = (resolve: (value: string | null) => void): ((value: string | null) => void) => {
      settleOpen();
      open = resolve;
      return (value) => {
        if (open !== resolve) return;
        open = null;
        setAsk(null);
        resolve(value);
      };
    };
    bridge.setAsker({
      link: (current, anchor) =>
        new Promise((resolve) =>
          setAsk({ kind: 'link', current, anchor, resolve: start(resolve) }),
        ),
      cite: (anchor) =>
        new Promise((resolve) => setAsk({ kind: 'cite', anchor, resolve: start(resolve) })),
    });
    return () => {
      bridge.setAsker(null);
      settleOpen();
    };
  }, [bridge]);

  if (!ask) return null;
  return createPortal(
    ask.kind === 'link' ? (
      <LinkPopover
        request={{ current: ask.current, x: ask.anchor.x, y: ask.anchor.y, resolve: ask.resolve }}
      />
    ) : (
      <CitationPicker
        request={{ x: ask.anchor.x, y: ask.anchor.y, resolve: ask.resolve }}
        sources={citableSources}
        loading={citableSourcesLoading}
      />
    ),
    document.body,
  );
}
