import { useEffect } from 'react';

import { APP_NAME } from '@/lib/app-name';

/** Sets `document.title` to `"<title> — <APP_NAME> Studio"` for the lifetime of the calling route. */
export function useDocumentTitle(title?: string): void {
  useEffect(() => {
    const previous = document.title;
    document.title = title ? `${title} — ${APP_NAME} Studio` : `${APP_NAME} Studio`;
    return () => {
      document.title = previous;
    };
  }, [title]);
}
