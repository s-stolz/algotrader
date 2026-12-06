export const drawerVariants = {
  A: 'Footer tabs',
  B: 'Account strip',
  C: 'Chart overlay',
};
export type DrawerVariant = keyof typeof drawerVariants;
export function isDrawerVariant(value: unknown): value is DrawerVariant {
  return value === 'A' || value === 'B' || value === 'C';
}
