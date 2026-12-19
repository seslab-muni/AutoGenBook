import { Languages } from 'lucide-react';
import { toast } from 'sonner';

import { ApiError } from '@/api/client';
import { useUpdateProjectMutation } from '@/api/queries/projects';
import type { LanguageCode } from '@/api/types';
import { Button } from '@/components/ui/button';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuRadioGroup,
  DropdownMenuRadioItem,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { LANGUAGE_CODES, languageName } from '@/features/projects/lib/languages';

/**
 * The book's output language, one click from the project header (issue #185): most books here are
 * written in Czech from English sources, so it must never hide behind the settings.
 */
export function LanguageMenu({
  projectId,
  language,
}: {
  projectId: string;
  language: LanguageCode | null;
}) {
  const updateMutation = useUpdateProjectMutation(projectId);
  const name = language ? languageName(language) : null;
  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button
          variant="ghost"
          size="xs"
          aria-label={language && name ? `${language} ${name}` : 'Language'}
          title={name ?? undefined}
          className="h-5 gap-1 px-1.5 font-mono text-[11px] uppercase"
        >
          {language ?? <Languages className="size-3" />}
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="start">
        <DropdownMenuRadioGroup
          value={language ?? ''}
          onValueChange={(value) =>
            updateMutation.mutate(
              { language: value as LanguageCode },
              {
                onError: (error) => {
                  const problem = error instanceof ApiError ? error.problem : undefined;
                  toast.error(problem?.detail ?? problem?.title ?? 'Could not change the language');
                },
              },
            )
          }
        >
          {LANGUAGE_CODES.map((code) => (
            <DropdownMenuRadioItem key={code} value={code}>
              {languageName(code)}
            </DropdownMenuRadioItem>
          ))}
        </DropdownMenuRadioGroup>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
