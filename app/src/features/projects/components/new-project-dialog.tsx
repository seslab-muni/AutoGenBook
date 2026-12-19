import { useState, type FormEvent } from 'react';
import { useNavigate } from '@tanstack/react-router';

import { useCreateProjectMutation } from '@/api/queries/projects';
import { Button } from '@/components/ui/button';
import {
  Dialog,
  DialogContent,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog';
import { Input } from '@/components/ui/input';
import { Textarea } from '@/components/ui/textarea';
import { useUiStore } from '@/stores/ui-store';

/**
 * Mounted once at the root layout (reachable from the projects hub and from `AppHeader`). A
 * project needs only a title and a topic (issue #185): authors default to the creator, the
 * language to the creator's last project's (else the language the title and topic are written
 * in), everything else to the deployment's defaults - all of it editable in Settings. The project
 * opens on the outline composer.
 */
export function NewProjectDialog() {
  const activeModal = useUiStore((state) => state.activeModal);
  const closeModal = useUiStore((state) => state.closeModal);
  const open = activeModal === 'new-project';
  const navigate = useNavigate();
  const [title, setTitle] = useState('');
  const [topic, setTopic] = useState('');
  const createMutation = useCreateProjectMutation();

  // Reset every time the dialog opens (state adjusted during render, not in an effect).
  const [wasOpen, setWasOpen] = useState(open);
  if (open !== wasOpen) {
    setWasOpen(open);
    if (open) {
      setTitle('');
      setTopic('');
    }
  }

  const valid = title.trim() !== '' && topic.trim() !== '';

  function handleSubmit(event: FormEvent) {
    event.preventDefault();
    if (!valid) return;
    createMutation.mutate(
      { title: title.trim(), topic: topic.trim() },
      {
        onSuccess: (project) => {
          closeModal();
          void navigate({ to: '/p/$projectId', params: { projectId: project.id } });
        },
      },
    );
  }

  return (
    <Dialog open={open} onOpenChange={(next) => !next && closeModal()}>
      <DialogContent className="sm:max-w-lg">
        <DialogHeader>
          <DialogTitle>New project</DialogTitle>
        </DialogHeader>
        <form id="new-project-form" onSubmit={handleSubmit} className="space-y-3">
          <Input
            autoFocus
            aria-label="Title"
            placeholder="Title"
            value={title}
            onChange={(event) => setTitle(event.target.value)}
            required
          />
          <Textarea
            aria-label="Topic"
            placeholder="Topic"
            rows={4}
            value={topic}
            onChange={(event) => setTopic(event.target.value)}
            onKeyDown={(event) => {
              if (event.key === 'Enter' && (event.metaKey || event.ctrlKey)) {
                event.currentTarget.form?.requestSubmit();
              }
            }}
            required
          />
        </form>
        <DialogFooter>
          <Button
            type="submit"
            form="new-project-form"
            disabled={!valid || createMutation.isPending}
          >
            Create project
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  );
}
