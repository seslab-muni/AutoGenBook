/** The count on the entry point to the accounts screen (its name says it). */
export function NewRequestsDot({ count }: { count: number }) {
  if (count === 0) return null;
  return (
    <span
      aria-hidden="true"
      className="absolute -top-1 -right-1 min-w-4 rounded-full bg-primary px-1 text-center text-[10px] leading-4 font-semibold text-primary-foreground"
    >
      {count > 99 ? '99+' : count}
    </span>
  );
}
