import { useEffect, useRef, useState } from 'react';
import { Check, Copy } from 'lucide-react';
import { toast } from 'sonner';

import { joinUrl } from '@/api/queries/accounts';
import { Button } from '@/components/ui/button';
import { Input } from '@/components/ui/input';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { untilText } from '@/lib/until-text';

/**
 * A one-time link (issue #348), shown this once: there is no mail, so whoever made it hands it
 * over. Selected on focus so it can also be copied by hand.
 */
export function OneTimeLink({
  token,
  expiresAt,
  label,
}: {
  token: string;
  expiresAt: string;
  label: string;
}) {
  const url = joinUrl(token);
  const [copied, setCopied] = useState(false);
  // A new link takes the focus (announcing its name and value), ready to copy (WCAG 2.4.3).
  const field = useRef<HTMLInputElement>(null);
  useEffect(() => field.current?.focus(), []);

  function copy() {
    navigator.clipboard
      .writeText(url)
      .then(() => setCopied(true))
      .catch(() => toast.error('Could not copy: select the link and copy it by hand.'));
  }

  return (
    <div className="flex flex-col gap-1.5 rounded-lg border bg-muted/30 p-3">
      <div className="flex items-center gap-2">
        <Input
          ref={field}
          readOnly
          value={url}
          aria-label={label}
          onFocus={(event) => event.currentTarget.select()}
          className="min-w-0 flex-1 font-mono text-xs"
        />
        <Tooltip>
          <TooltipTrigger asChild>
            <Button
              type="button"
              size="icon"
              variant="outline"
              aria-label="Copy link"
              onClick={copy}
            >
              {copied ? <Check /> : <Copy />}
            </Button>
          </TooltipTrigger>
          <TooltipContent>{copied ? 'Copied' : 'Copy link'}</TooltipContent>
        </Tooltip>
      </div>
      <p className="text-xs text-muted-foreground">
        Works once, until {untilText(expiresAt)}. It is not shown again.
      </p>
      <span role="status" className="sr-only">
        {copied ? 'Link copied' : ''}
      </span>
    </div>
  );
}
