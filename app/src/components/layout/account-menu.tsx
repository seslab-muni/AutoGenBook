import { useQuery } from '@tanstack/react-query';
import { useNavigate } from '@tanstack/react-router';
import { KeyRound, LogOut, UserRound, UsersRound } from 'lucide-react';

import { auth } from '@/api/queries/auth';
import { signOut } from '@/auth/session';
import { Button } from '@/components/ui/button';
import {
  DropdownMenu,
  DropdownMenuContent,
  DropdownMenuItem,
  DropdownMenuLabel,
  DropdownMenuSeparator,
  DropdownMenuTrigger,
} from '@/components/ui/dropdown-menu';
import { useNewAccessRequests } from '@/features/accounts/new-access-requests';
import { useUiStore } from '@/stores/ui-store';

/** The signed-in person's menu (account settings, administrators' Accounts, sign out): the same on
 * the projects hub and in the studio. Its Account settings item opens `AccountDialog`, which each
 * of the two screens mounts. */
export function AccountMenu() {
  const navigate = useNavigate();
  const openModal = useUiStore((state) => state.openModal);
  // `requireAuth`'s `beforeLoad` has already populated this cache, so this reads it without
  // another round trip rather than re-deriving it from route context.
  const { data: currentUser } = useQuery(auth.me());
  // Issue #355: administrators see how many requests for an account wait (on the Accounts item;
  // the bell carries the same number on the header, issue #383).
  const newRequests = useNewAccessRequests();
  if (!currentUser) return null;

  return (
    <DropdownMenu>
      <DropdownMenuTrigger asChild>
        <Button variant="ghost" size="icon-sm" aria-label="Account menu">
          <UserRound />
        </Button>
      </DropdownMenuTrigger>
      <DropdownMenuContent align="end">
        <DropdownMenuLabel className="flex flex-col">
          <span className="font-semibold text-foreground">{currentUser.displayName}</span>
          <span className="font-normal text-muted-foreground">{currentUser.email}</span>
        </DropdownMenuLabel>
        <DropdownMenuSeparator />
        <DropdownMenuItem onSelect={() => openModal('account')}>
          <KeyRound />
          Account settings
        </DropdownMenuItem>
        {currentUser.isAdmin ? (
          <DropdownMenuItem onSelect={() => void navigate({ to: '/accounts' })}>
            <UsersRound />
            Accounts
            {newRequests > 0 ? (
              <span
                aria-label={`${newRequests} new access request${newRequests === 1 ? '' : 's'}`}
                className="ml-auto rounded-full bg-primary px-1.5 text-[11px] leading-5 font-semibold text-primary-foreground"
              >
                {newRequests}
              </span>
            ) : null}
          </DropdownMenuItem>
        ) : null}
        <DropdownMenuItem onSelect={() => signOut()}>
          <LogOut />
          Sign out
        </DropdownMenuItem>
      </DropdownMenuContent>
    </DropdownMenu>
  );
}
