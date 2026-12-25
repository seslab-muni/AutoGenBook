/** A count on an icon button (the bell, the Accounts entry). The button's accessible name says the
 * same number (a visible "99+" would not match it). */
export function CountDot({ count }: { count: number }) {
  if (count === 0) return null;
  return (
    <span
      aria-hidden="true"
      className="absolute -top-1 -right-1 min-w-4 rounded-full bg-primary px-1 text-center text-[10px] leading-4 font-semibold text-primary-foreground"
    >
      {count}
    </span>
  );
}
