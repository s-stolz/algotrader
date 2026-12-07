export function isDrawerVariant(value: unknown): boolean {
  return ['sheet', 'steps', 'side', 'drawer', 'A', 'B', 'C'].includes(
    String(value),
  );
}
