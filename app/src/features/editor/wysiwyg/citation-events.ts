/**
 * Fired (bubbling, from the chip) by a Write view citation atom when the selection lands on it or
 * leaves it: the keyboard's way to "focus" a chip there, where atoms are selectable but not
 * focusable. `CitationPopover` listens for them as it does for `focusin`/`focusout`.
 */
export const CITATION_SELECT_EVENT = 'citation-select';
export const CITATION_DESELECT_EVENT = 'citation-deselect';
