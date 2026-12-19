/**
 * A stand-in for the API's `Source.kbSourceId` (the engine's `source_id_from_path` over
 * `<source id>/<file name>`: the cleaned path, at most 48 characters, then 8 hex digits of its
 * SHA-256). The mock hashes with FNV-1a instead: same shape, not the same value.
 */
export function fakeKbSourceId(sourceId: string, filename: string): string {
  const path = `${sourceId}/${filename}`;
  const base = path
    .toLowerCase()
    .replace(/[^a-z0-9]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, 48)
    .replace(/_+$/, '');
  let hash = 0x811c9dc5;
  for (let i = 0; i < path.length; i += 1) {
    hash = Math.imul(hash ^ path.charCodeAt(i), 0x01000193) >>> 0;
  }
  return `${base || 'source'}_${hash.toString(16).padStart(8, '0')}`;
}
