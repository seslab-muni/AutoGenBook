import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { BookOpen, Download, FileText } from 'lucide-react';

import { citations as citationQueries } from '@/api/queries/citations';
import { useUpdateProjectMutation } from '@/api/queries/projects';
import type { BibliographyEntry, CitationStyle } from '@/api/types';
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from '@/components/ui/select';
import { ToggleGroup, ToggleGroupItem } from '@/components/ui/toggle-group';
import { Tooltip, TooltipContent, TooltipTrigger } from '@/components/ui/tooltip';
import { ReferenceText } from '@/features/editor/components/reference-text';
import { StateIcon } from '@/features/sources/components/source-status-icons';
import { RECORD_STATE_PRESENTATION } from '@/features/sources/lib/source-status';
import { useUiStore } from '@/stores/ui-store';
import { useProjectAccess } from '@/features/projects/access';

type Scope = 'section' | 'book';

interface BibliographyPanelProps {
  projectId: string;
  /** The style the entries are rendered in (`ProjectCitations.style`); undefined while loading. */
  style: CitationStyle | undefined;
  sectionEntries: readonly BibliographyEntry[];
  bookEntries: readonly BibliographyEntry[];
  loading: boolean;
}

function IconTip({ label, children }: { label: string; children: React.ReactElement }) {
  return (
    <Tooltip>
      <TooltipTrigger asChild>{children}</TooltipTrigger>
      <TooltipContent>{label}</TooltipContent>
    </Tooltip>
  );
}

/**
 * The sources drawer's bibliography (issue #176): the works this section (or the whole book) cites,
 * as the project's citation style renders them, in the style's order. A work whose source still
 * has no confirmed record links to that source's record editor. The style picker re-renders every
 * citation at once; a PDF takes it from the next run.
 */
export function BibliographyPanel({
  projectId,
  style,
  sectionEntries,
  bookEntries,
  loading,
}: BibliographyPanelProps) {
  const [scope, setScope] = useState<Scope>('section');
  const { data: styles } = useQuery(citationQueries.styles());
  const updateProject = useUpdateProjectMutation(projectId);
  const openSourceRecord = useUiStore((state) => state.openSourceRecord);
  const entries = scope === 'section' ? sectionEntries : bookEntries;
  // Issue #341: the style is a project setting, the record belongs to the source.
  const { can } = useProjectAccess();

  return (
    <div className="flex min-h-0 flex-col gap-2">
      <div className="flex items-center gap-2">
        <Select
          value={style?.id ?? ''}
          onValueChange={(citationStyle) => updateProject.mutate({ citationStyle })}
          disabled={!styles || !style || !can.settings}
        >
          <SelectTrigger size="sm" aria-label="Citation style" className="h-7 w-64 text-xs">
            <SelectValue />
          </SelectTrigger>
          <SelectContent>
            {(styles ?? []).map((option) => (
              <SelectItem key={option.id} value={option.id} className="text-xs">
                {option.title}
              </SelectItem>
            ))}
          </SelectContent>
        </Select>
        <IconTip label="PDF and exports take the style from the next run">
          <span tabIndex={0} className="inline-flex rounded-sm text-muted-foreground">
            <Download
              className="size-3.5"
              role="img"
              aria-label="PDF and exports take the style from the next run"
            />
          </span>
        </IconTip>
        <ToggleGroup
          aria-label="Bibliography of"
          value={scope}
          onValueChange={(next) => setScope(next as Scope)}
          className="ml-auto h-7"
        >
          <IconTip label="This section">
            <ToggleGroupItem value="section" aria-label="This section" className="px-2">
              <FileText className="size-3.5" />
            </ToggleGroupItem>
          </IconTip>
          <IconTip label="Whole book">
            <ToggleGroupItem value="book" aria-label="Whole book" className="px-2">
              <BookOpen className="size-3.5" />
            </ToggleGroupItem>
          </IconTip>
        </ToggleGroup>
      </div>
      {loading && entries.length === 0 ? (
        <p className="text-muted-foreground">Loading…</p>
      ) : (
        <ol
          aria-label="Bibliography"
          tabIndex={0}
          className="custom-scrollbar min-h-0 space-y-1.5 overflow-y-auto font-serif text-[13px] leading-snug"
        >
          {entries.map((entry) => {
            const needsRecord =
              entry.sourceId && (entry.status === 'missing' || entry.status === 'suggested');
            const presentation = needsRecord ? RECORD_STATE_PRESENTATION[entry.status!] : null;
            return (
              <li key={entry.kbSourceId} className="flex items-start gap-2">
                {entry.label ? (
                  <span className="shrink-0 font-sans text-xs font-semibold text-muted-foreground">
                    {entry.label}
                  </span>
                ) : null}
                <span className="min-w-0 flex-1">
                  <ReferenceText markdown={entry.markdown} />
                </span>
                {presentation && entry.sourceId ? (
                  <IconTip label={presentation.label}>
                    {can.sources ? (
                      <button
                        type="button"
                        aria-label={presentation.label}
                        onClick={() => openSourceRecord(entry.sourceId!)}
                        className="shrink-0 rounded-sm"
                      >
                        <StateIcon presentation={presentation} />
                      </button>
                    ) : (
                      <span
                        role="img"
                        tabIndex={0}
                        aria-label={presentation.label}
                        className="shrink-0 rounded-sm"
                      >
                        <StateIcon presentation={presentation} />
                      </span>
                    )}
                  </IconTip>
                ) : null}
              </li>
            );
          })}
        </ol>
      )}
    </div>
  );
}
