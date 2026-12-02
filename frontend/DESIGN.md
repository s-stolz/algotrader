# Shared visual design

Use the [design tokens](src/design/tokens.ts) for shared controls, Naive UI themes,
and canvas labels. Selection has its own interactive color. Reserve financial
positive and negative colors for the meaning of a value. Preserve user-selected
series colors.

Vue Teleports retain the theme provider but inherit CSS variables from their
destination in the DOM. Apply the theme variables to the overlay target when a
menu, picker, or drawer renders outside the design scope. Keep this behavior in
the [shared controls](src/components/Common).

Canvas labels need an explicit font. Wait for the bundled face before measuring
and rendering chart or replay labels, and use the fallback if loading fails.
Keep chart sessions and workspace selections alive across view switches so a
presentation change preserves incoming data and the user's place.
