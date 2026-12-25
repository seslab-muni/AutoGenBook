import { describe, expect, it } from 'vitest';

import { admitsEmail, domainList } from './email-domains';

const MUNI = [
  { domain: 'muni.cz', subdomains: true },
  { domain: 'mail.example.net', subdomains: false },
];

describe('admitsEmail', () => {
  it.each(['x@muni.cz', 'X@FI.MUNI.CZ', '  x@mail.muni.cz ', 'x@mail.example.net'])(
    'admits %s',
    (address) => expect(admitsEmail(address, MUNI)).toBe(true),
  );

  it.each([
    'x@evilmuni.cz',
    'x@muni.cz.example.org',
    'x@sub.mail.example.net',
    'x@.muni.cz',
    'x@muni.cz.',
    'x@munі.cz',
    'x@muni.cz@evil.org',
    'x@\uff4d\uff55\uff4e\uff49.cz',
    'x@-muni.cz',
    'x@fi..muni.cz',
    '"a@evil.org"@muni.cz',
    'muni.cz',
    '',
  ])('refuses %s', (address) => expect(admitsEmail(address, MUNI)).toBe(false));

  it('admits every address without domains', () => {
    expect(admitsEmail('anyone@example.org', [])).toBe(true);
  });
});

describe('domainList', () => {
  it('joins the names', () => {
    expect(domainList(MUNI)).toBe('muni.cz or mail.example.net');
    expect(domainList([...MUNI, { domain: 'a.cz', subdomains: true }])).toBe(
      'muni.cz, mail.example.net or a.cz',
    );
    expect(domainList(MUNI.slice(0, 1))).toBe('muni.cz');
  });
});
