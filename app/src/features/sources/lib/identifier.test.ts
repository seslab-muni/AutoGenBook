import { describe, expect, it } from 'vitest';

import { detectIdentifier, lookupBody } from './identifier';

describe('detectIdentifier', () => {
  it.each([
    ['10.1145/357172.357176', '10.1145/357172.357176'],
    ['doi:10.1145/357172.357176', '10.1145/357172.357176'],
    ['https://doi.org/10.1145/357172.357176', '10.1145/357172.357176'],
    ['  10.48550/arXiv.1706.03762. ', '10.48550/arXiv.1706.03762'],
    ['https://www.doi.org/10.1145/357172.357176', '10.1145/357172.357176'],
    ['doi.org/10.1145/357172.357176', '10.1145/357172.357176'],
    ['https://dx.doi.org/10.1145/357172.357176', '10.1145/357172.357176'],
    ['https://doi.org/10.1000%2Fxyz%3C1%3E', '10.1000/xyz<1>'],
    ['10.1145/357172.357176)', '10.1145/357172.357176'],
    [
      '10.1002/(SICI)1097-4571(199806)49:8<693::AID-ASI4>3.0.CO;2-0',
      '10.1002/(SICI)1097-4571(199806)49:8<693::AID-ASI4>3.0.CO;2-0',
    ],
    [
      '10.1002/(SICI)1097-4571(199806)49:8<693::AID-ASI4>3.0.CO;2-0).',
      '10.1002/(SICI)1097-4571(199806)49:8<693::AID-ASI4>3.0.CO;2-0',
    ],
  ])('recognises the DOI in %j', (input, value) => {
    expect(detectIdentifier(input)).toEqual({ kind: 'doi', value });
  });

  it.each([
    ['978-0-262-03924-6', '9780262039246'],
    ['ISBN 978 0 262 03924 6', '9780262039246'],
    ['ISBN-10: 0-8044-2957-X', '080442957X'],
  ])('recognises the ISBN in %j', (input, value) => {
    expect(detectIdentifier(input)).toEqual({ kind: 'isbn', value });
  });

  it('rejects an ISBN whose check digit is wrong', () => {
    expect(detectIdentifier('978-0-262-03924-7')).toBeNull();
  });

  it.each([
    ['1706.03762', '1706.03762'],
    ['arXiv:1706.03762v5', '1706.03762v5'],
    ['https://arxiv.org/abs/2101.00001', '2101.00001'],
    ['https://arxiv.org/pdf/2101.00001v2.pdf', '2101.00001v2'],
    ['https://export.arxiv.org/abs/2101.00001', '2101.00001'],
    ['arxiv.org/abs/2101.00001', '2101.00001'],
    ['hep-th/9901001', 'hep-th/9901001'],
    ['math.GT/0309136', 'math.GT/0309136'],
  ])('recognises the arXiv id in %j', (input, value) => {
    expect(detectIdentifier(input)).toEqual({ kind: 'arxiv', value });
  });

  it('takes a whole BibTeX entry, spanning lines', () => {
    const entry =
      '@article{lamport1982,\n  title = {The Byzantine Generals Problem},\n  year = {1982}\n}';
    expect(detectIdentifier(`\n${entry}\n`)).toEqual({ kind: 'bibtex', value: entry });
  });

  it.each(['', '   ', 'The Byzantine Generals Problem', '12345', 'https://example.org/paper'])(
    'recognises nothing in %j',
    (input) => {
      expect(detectIdentifier(input)).toBeNull();
    },
  );
});

describe('lookupBody', () => {
  it('sends the identifier as its one field', () => {
    expect(lookupBody({ kind: 'isbn', value: '9780262039246' })).toEqual({
      isbn: '9780262039246',
    });
  });
});
