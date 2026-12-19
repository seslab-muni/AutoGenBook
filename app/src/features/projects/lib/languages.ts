import type { LanguageCode } from '@/api/types';

/** The languages the engine writes in (`engine.spec.language.LANGUAGE_NAMES`, via the API enum). */
export const LANGUAGE_CODES = [
  'cs',
  'sk',
  'en',
  'de',
  'pl',
  'fr',
  'es',
  'it',
  'pt',
  'nl',
  'hu',
  'uk',
] as const satisfies readonly LanguageCode[];

// Fails to compile when the API offers a language this list lacks.
type Missing = Exclude<LanguageCode, (typeof LANGUAGE_CODES)[number]>;
const exhaustive: [Missing] extends [never] ? true : never = true;
void exhaustive;

/** A language's own name in the reader's locale (no hand-written labels). */
export function languageName(code: string, locale = navigator.language): string {
  try {
    return new Intl.DisplayNames([locale], { type: 'language' }).of(code) ?? code;
  } catch {
    return code;
  }
}
