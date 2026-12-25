import type { InviteDomain } from '@/api/types';

const LABEL = /^[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?$/;

/**
 * Whether `address` is at one of `domains` (issue #355), as the API decides it
 * (`api/domain/email_domains.py`): the domain itself, or with `subdomains` any domain under it -
 * `muni.cz` admits `fi.muni.cz`, not `evilmuni.cz`. Only an ASCII domain name matches. No domains
 * admit every address. The API has the last word; this only says it before sending.
 */
export function admitsEmail(address: string, domains: readonly InviteDomain[]): boolean {
  if (domains.length === 0) return true;
  const normalised = address.trim().toLowerCase();
  const at = normalised.indexOf('@');
  if (at < 0) return false;
  const labels = normalised.slice(at + 1).split('.');
  if (labels.length < 2 || !labels.every((label) => LABEL.test(label))) return false;
  return domains.some(({ domain, subdomains }) => {
    const own = domain.split('.');
    if (labels.length < own.length || (labels.length > own.length && !subdomains)) return false;
    return own.every((label, index) => labels[labels.length - own.length + index] === label);
  });
}

/** "muni.cz or mail.muni.cz". */
export function domainList(domains: readonly InviteDomain[]): string {
  const names = domains.map((entry) => entry.domain);
  return names.length > 1
    ? `${names.slice(0, -1).join(', ')} or ${names.at(-1)}`
    : (names[0] ?? '');
}
