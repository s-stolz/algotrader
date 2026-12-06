export function isDrawerVariant(value: unknown): boolean {
  return ['drawer', 'A', 'B', 'C'].includes(String(value));
}
