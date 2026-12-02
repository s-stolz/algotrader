# Share a catalog for built-in indicators

Engine defaults and the public API share one catalog because saved charts depend on stable public indicator IDs and plugin discovery order can change between installations. Plugins can register computations, but exposing one to chart clients requires an explicit public ID and live capability declaration.
