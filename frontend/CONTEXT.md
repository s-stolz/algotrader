# Frontend Context

Vue chart workspace and Backtest Workspace. Domain vocabulary and cross-service
contracts live in [root context](../CONTEXT.md); this file covers frontend seams
and behavior that is easy to break when changing them.

## Market sources and history downloads

Source binding, history requests, and delivery recovery follow the
[market-data contract](../docs/contracts/market-data.md).

- A Broker Market is bound to the setup-selected account, environment, and broker
  instrument. A Custom Market receives CSV data only. Source and broker identity
  cannot change after creation; existing records without a source are Custom.
  `TopBar/Modals/markets/BrokerInstrumentPicker.vue` verifies catalogue selection;
  display precision supplies an editable tick-size suggestion. Forex instruments
  with a broker-supplied quote currency default to a multiplier of 1 for
  base-asset quantities. Other multipliers require user input.
- `chartSessionIdentity.ts` carries local Market identity and source through chart
  transitions. Candle and indicator subscriptions use `market_id`; symbol names
  alone never authorize delivery. Custom Markets retain historical chart and
  indicator reads but do not subscribe to broker updates. Indicator acceptance
  checks both the current Market and its recorded live subscription.
- `TopBar/Modals/history/` owns the optional reusable history-download dialog.
  A start date or M1 count creates a one-time durable request, not a Market setting.
  The stored M1 total comes from coverage. Count progress uses inserted candles,
  and date progress uses the cursor within the frozen request interval.
  Closing the dialog removes only its browser subscription; Cancel is explicit.
- `useHistoryDownloads.ts` reads authoritative snapshots on mount, browser
  reconnect, upstream `historyDownloadsConnection` recovery, and matching change
  notifications. Retain newer revisions and accepted submission identity across
  uncertain acknowledgements; no polling loop drives job progress. The ingestion
  API owns execution, cancellation, retry, and service-restart recovery.

## Chart Sessions and Overlays

- Histogram sign palettes follow the shared [catalog presentation contract](../libs/indicator_engine/README.md#adding-an-indicator).
  `utils/chart/indicatorPlotStyle.ts` resolves saved styles over current defaults
  and colors historical/live points. Palette edits recolor displayed series data.

- `src/components/Chart/ChartArea.vue` wires rendering and lifecycle adapters;
  `chartSession.ts` beside it owns market/timeframe transitions, live Candle
  subscriptions and merging the live snapshot with fetched history. `chartOlderHistory.ts` owns
  live-view paging: keep the latest viewport demand, load sequential pages, and
  recheck coverage after each page until covered, exhausted, or cancelled.
  Keep session sequencing there. Related state and rendering live in
  `src/stores/candlesticksStore.ts`, `src/stores/indicatorsStore.ts`, and
  `src/utils/chart/ChartManager.ts`.
- Broker chart sessions start history and their generation-tagged live subscription
  together. `chartCoverage.ts` compares candle timestamps at the join and repairs
  disjoint intervals through read-only storage queries. Indicators retain new
  values while their plotted lines stop at the unresolved boundary. Repairs
  preserve the viewport and retry until completion or session cancellation.
  Indicator recovery lives in `stores/indicators/recovery.ts`; it includes run-owned
  indicators and guards session, removal, and calculation-generation changes.
  `stores/indicators/pendingRequests.ts` orders recovery after pending initial or
  parameter loads so late snapshots cannot erase repaired points.
- Trade entry/exit navigation starts in `stores/tradeNavigationStore.ts`, reuses
  run selection/context restoration, and leaves execution-log pagination untouched.
  `components/Chart/trade-navigation/` loads ten predecessor bars and up to 500
  candles from the event, then pages 500 bars toward the edge the user approaches.
  Retain viewport demand during in-flight reads and recheck the range after each
  page; continue sequentially until the requested edge has enough loaded bars.
  No automatic catch-up stream runs. Historical windows ignore live candle and
  indicator messages, retaining only the latest three Candle timestamps. Pause live
  indicator subscriptions while historical; resume them only upon reaching the present. At the
  present, replay that bounded tail and repair any interval between it and the
  final stored bar. `chartSession.ts` owns cancellation; `trade-navigation/latestChart.ts`
  clears the historical window and reuses the normal latest-500 snapshot and live
  workflow for return-to-live only when the present is not loaded. Already-live
  windows retain data and zoom; the action only scrolls if the latest bar is offscreen.
- Historical paging uses Lightweight Charts' `shiftVisibleRangeOnNewBar: false`.
  Version 5.3.0 fixes base-index compensation during dragging; rely on that behavior
  rather than restoring the viewport after each page or intercepting gestures.
  Only the initial jump positions the trade with the retained zoom. Paging preserves
  the viewport through the chart library, including prepend and append operations.
- `stores/indicators/forwardHistory.ts` extends indicator coverage for each loaded
  page, with request cancellation and calculation-generation guards. Initial run
  and manual indicator requests settle before additional page merges.
- Historical Indicators cover the loaded Candle range: load the latest batch
  first, backfill older batches, and trim points outside that range.
- Opening ranges render as per-session primitives on the Candle series through
  `src/utils/chart/openingRange/`. Calculation coordinates are not plotted as
  price series. Style changes redraw without recalculation; extension visibility
  does not change the range. Historical-only indicators declare `supports_live:
  false`, skip live subscriptions, and display a Historical label. Currency
  strength now receives ordinary live updates. Its recovery points carry
  `replay: true`; the indicator store merges these within the loaded Candle range
  and redraws without rewinding its live tail or showing recovery status. An overflow
  replay range triggers a bounded indicator history read for that subscription.
- Backtest overlays use Closed Trades with explicit direction and saved planned
  protective prices. Selecting a run changes Market/Timeframe but preserves the
  normal latest-Candles, live-update, and lazy-history workflow. Render overlays
  for the loaded range on the main candlestick pane. Order-mode minute fills
  anchor to their containing loaded strategy Candle; trade records retain exact
  minute timestamps and prices.
  Solid entry-price lines span the actual entry through close; dashed pending
  limit lines use saved priced order events through fill, cancellation, or expiry.
  `utils/chart/backtestEntryLines.ts` builds these segments, clipping to loaded
  history. Saved fills also supply the remaining open position’s entry level
  through the final run candle; partial closes retain its average entry price.
  Legacy events without prices do not produce pending lines.
  Start at `src/stores/backtestOverlayStore.ts` and
  `src/utils/chart/backtestOverlay.ts`.
- Chart overlay eligibility requires a successful, single-symbol run, an
  available Market, and supported version 3 Closed Trades. The selected run ID
  persists in local storage; validate it again on reload without changing the
  independently saved Market/Timeframe. Mismatches retain the existing sync action.
- `components/Chart/backtestIndicators.ts` coordinates the selected run's saved
  indicator group after matching Candle history loads. Run-owned indicators use
  distinct local identities, locked calculation parameters, and editable styles;
  manual indicators remain independent. Changing Market/Timeframe removes the
  run-owned group and hides trade/protective overlays while retaining selection.
  The explicit sync action returns to the saved context. Refresh preserves the
  last chart context and reloads matching groups with their styles.
  Superseded loads cannot install indicators. Legacy runs without a snapshot
  retain trade overlays without inferred indicators; see
  [saved chart indicators](../docs/contracts/backtests.md#saved-chart-indicators).
- Indicator visibility is per applied instance. A hidden indicator keeps receiving
  data and moves its controls to the main pane. Its saved pane index records
  relative order even while its rendered pane is absent. The selected Run's eye
  independently controls trade markers and lines.
- Manual indicator persistence lives in `src/stores/indicators/persistence.ts`.
  Restore configurations before mounting the chart so the normal Candle session
  loads their data. Save only configuration, never series, subscriptions, or DOM
  state; resolve saved indicator names against the current catalog. Indicator
  metadata is refreshed from the history response before live subscription;
  saved capability flags must not override the current API. Keep user parameters,
  styles, and pane positions when refreshing metadata. Run indicator
  styles and pane positions belong to the selected run and survive mismatched
  chart contexts. Partial restoration logs failures without new UI warnings;
  transient read failures retain saved intent for the next refresh.
- Measurement Overlays are transient pointer-held comparisons on the main pane:
  exact pointer prices, nearest logical bar slots, inclusive Candle count, and
  signed price/percent deltas relative to the anchor. They clear on release,
  cancellation, or focus loss. Start at
  `src/components/Chart/chartInteractionMode.ts` and
  `src/utils/chart/measurementOverlayLifecycle.ts`.

## Backtest Workspace

- Start at `src/views/BacktestWorkspaceView.vue` and
  `src/stores/backtestWorkspaceStore.ts`; creation lives in
  `src/views/BacktestCreationDrawer.vue`. Its feature-local `creation/` sections
  share `useBacktestCreation.ts`, which owns draft/selection retention, reuse revisions,
  preview generations/debounce cleanup, and submission identity. `src/App.vue`
  keeps routed views alive: navigation preserves drafts, history filters, and
  comparison selections. `ChartWorkspaceRoute.vue` and `BacktestWorkspaceRoute.vue`
  are lightweight route shells: navigation and its slide animation start immediately,
  with a loading state while the requested workspace downloads. `lazyComponent.ts`
  forwards props, events, and slots, provides retry, and delays mounting downloads
  that complete while a kept-alive consumer is inactive until reactivation.
- Creation retains an optional experiment name alongside draft fields. Names
  are top-level creation properties; omit them from stateless preview.
  History/detail names and member labels share `backtestWorkspaceRuns.ts`; use
  that displayed name for search and sorting, with UUIDs beneath history labels.
  Validation and exact unnamed text follow
  [experiment names](../docs/contracts/backtests.md#experiment-names), with no metadata fallback.
- Detail names use the shared inline experiment-name control. Drafts belong to
  an edit session; acknowledgements belong to an experiment identity. Explicitly
  committed names remain bound to that identity when navigation replaces or
  unmounts the editor; Escape cancels still-unsent queued intent. Workspace
  name revisions protect older reads and names awaiting readback, while allowing
  fresh confirmed reads to resume normal refreshes. Apply name acknowledgements
  without replacing execution fields from a save response.
- Read history, commands, logs, and Equity Replay through
  `src/api/backtesterClient.ts`. For lifecycle or API changes, read
  [backtest contracts](../docs/contracts/backtests.md); the public backtester API owns
  those policies. Queue availability and position are advisory telemetry.
- `src/utils/useBacktestEvents.ts` shares one backtest WebSocket subscription across
  active consumers. Change/reconnect events refresh saved reads; health events
  update matching worker freshness without polling. The socket restores desired
  subscriptions after reconnect. See [delivery contracts](../docs/contracts/backtests.md#real-time-delivery-and-recovery).
- `BacktestRunProgress.vue` inside the inspection progress panel displays the
  active Run’s five stage milestones beneath overall settled-run progress.
  `websocketService` retains bounded per-run stage snapshots; `useBacktestEvents`
  supplies them to inspection without refreshing results. Late or restored
  earlier stages or lower candle counts cannot regress progress. During event-driven
  simulation, numeric candle counts interpolate the segment toward the next stage. See
  [run progress](../docs/contracts/backtests.md#run-stage-progress).
- `App.vue` owns the `BacktestActivity` menu on backtest routes, anchored to the
  upper workspace pane above the separate trade-history pane.
  It shows current running/queued work with experiment progress; idle healthy status
  has no popup. Workspace commands request a refresh through its injected callback.
- Use `BaseAsyncState` for centered loading, empty, and error states. Loading has
  an accessible label without visible copy; failures use short messages and an
  icon retry wired to the failed read/action. Run-list failures belong in Runs,
  separately from experiment metadata. Keep field validation actionable. Equity
  Replay uses animated chart skeletons initially and a shimmer over loaded charts
  while additional replays load.
- Failed reads or disconnected delivery retain the last good data and mark live status unknown.
  Ignore superseded responses after changing the inspected Run, Backtest, or draft.
  Background refresh preserves settled charts and inspection state.
- Creation uses the current strategy catalog; historical inspection uses saved
  requests and metadata. Reuse applies the current Strategy Version automatically,
  retains all saved resolved values, including values that originally used defaults. Show
  version changes beside the strategy and schema changes beside parameter fields;
  invalid values still block submission. Keep submission/command identities across retries;
  submission follows explicit user action and a successful current preview.
  `src/views/backtestReuse.ts` proposes editable names from saved top-level names
  with a complete ` (copy)` suffix, shortening by Unicode characters to fit the
  existing limit. Unnamed sources leave the draft empty; copied names use the
  ordinary creation contract and survive draft navigation and mode changes.
- Treat missing metrics separately from zero. Ending equity comes from saved
  `metrics.ending_equity`, independently of replay; saved Return uses its
  first-recorded-equity baseline, separately from request Initial capital. Tables
  display maximum drawdown as a positive magnitude; replay charts display nonpositive drawdown. Preserve
  backend sampling and expose replay unavailability separately from read errors.
  Comparison helpers live in `src/views/backtestComparison.ts`.
- `BacktestEntryLimitField.vue` edits the independent daily entry cap; empty means
  unlimited. It counts actual entries, not signals, with a UTC reset per run.
  Validation, draft retention, and reuse follow the shared execution contract.
- Setup groups Experiment, Markets & period, Trading rules, Daily schedules,
  and Execution. `creation/setup/setupValidation.ts` owns the checks shared by
  step navigation and request construction. Highlight touched fields or all
  invalid fields after attempted progression, then focus the first error.
- `BacktestScheduleFields.vue` edits paired UTC schedule alternatives. Each row
  contributes one candidate alternative, multiplied with the other selection
  axes. The UI draft retains rows while disabled; serialization omits them.
  Reuse restores accepted alternatives or a legacy single execution schedule.
  Creation drafts always include schedule state; legacy snapshots are converted
  at the saved-record reuse boundary, before validation and serialization.
  Validate complete, ordered, distinct triples before preview/submission;
  individual Run requests still contain one execution schedule.
- `BacktestOrderFields.vue` exposes order execution settings in Setup. Trading costs has a separate Setup section for commission, spread and slippage. Quote
  convention defaults to Mid when absent and preserves saved Bid/Ask selections; spread uses price units in both execution modes. A positive spread reveals the candle quote. Fixed round-turn fees expose the settlement-currency rate and quantity units per contract or lot. Execution mode comes from
  the current strategy catalog, rather than an editable setup field. Request construction omits
  order-only fields in target mode and aligns the legacy exit policy with the
  selected order policy. Reuse retains saved execution values.
- Creation calendar dates convert explicitly to UTC midnight. Chart timestamp
  conversion follows the root transport contract.

- `views/workspace/results/` derives net realized profit, win rate,
  expectancy, holding time, and UTC exit-month totals from saved Closed Trades.
  Profit factor is decoded from saved metrics at the transport boundary; see
  [saved profit factor](../docs/contracts/backtests.md#saved-profit-factor).
  `useWorkspaceAnalysis` owns those reads independently of replay selection so
  all successful Runs can be sorted before comparison. Results load with bounded
  concurrency, reject stale workspace responses, and expose retryable failures.
  Calendar percentages use each Run's request Initial capital, not month-end
  equity. Year totals sum covered months; uncovered/unavailable months stay missing.
  Exact bars per trade are not inferred from elapsed time across market gaps.

- `views/workspace/heatmap/` owns terminal-only parameter slicing and comparison
  toggles. `types/backtest/heatmapSnapshot.ts` validates complete saved domains and
  unique input tuples; current catalogs and table pages never define the grid.
  Inspection starts the complete member read after the overview resolves, and
  retains the last-good terminal pair through refresh failures. All colors use
  saved member metrics independently of trade/replay reads. Heatmap clicks share
  comparison membership with the table and do not invoke detail-selection defaults.

## Shared UI and Transport

- Shared visual values, root provider, overlay typography, and justified control
  overrides follow [design ownership](DESIGN.md). `App.vue` provides the theme to
  every workflow; shared controls have no legacy styling mode.
- Use themed `Base*` controls in `src/components/Common/` for tables, drawers,
  selects, grouped selects, dropdowns, popovers, and checkboxes. Shared styling
  lives there and in `src/assets/main.css`; extend these surfaces for consistent
  controls rather than copying per-view theme overrides.
- HTTP clients live in `src/api/`; runtime payload validation belongs in
  `src/types/contracts.ts` or focused validation helpers.
- WebSocket changes start at `src/utils/websocketService.ts`. Read
  [realtime-service context](../realtime-service/CONTEXT.md) for the shared protocol and check
  `test/utils/websocketService.spec.ts` when changing it.
- Timeframe changes start at `src/utils/timeframes.ts`. Follow
  [contract-change guidance](../docs/agent/CONTRACT-CHANGES.md) for supported
  Timeframes across services; chart options alone do not establish support.

## Verification

Frontend gate: `make test frontend`. For targeted commands and test conventions,
read [commands](../docs/agent/COMMANDS.md) and
[coding conventions](../docs/agent/CODING-CONVENTIONS.md).

Sizing and protective sources live in `BacktestRiskFields.vue`; dedicated strategy
parameters stay in Parameters. Catalog `provides` controls the available sources,
and `purpose` controls whether a dedicated parameter is enabled.
`executionLogStore` owns the explicitly selected Run and paginated execution log across
Chart/Backtests navigation. `App.vue` docks `ExecutionLogPanel` using Naive UI `NSplit`;
its proportional height preserves mounted chart/workspace instances. Inspection fetches
10 records per page through the dedicated execution-log endpoint, with optional terminal
unexecuted Orders. Normal workspace/member reads omit diagnostics. Opening a Run on the
Chart still fetches full diagnostics and execution artifacts because chart indicators,
pending-entry lines and execution overlays need them; it selects the log without opening it.
Restoring a saved chart Run also selects its execution log when the session has
no explicit log selection. Both use the same persisted chart Run ID on refresh.
Fetch its first page only when the panel opens; preserve loaded pages across toggles.
On chart startup, restore the persisted overlay after the first current-session
Candle snapshot loads, so optional backtester reads follow chart history.
The symbol menu edits specifications through stable IDs. Refresh selected Market
metadata after edits and resolve Run selections by saved ID or current Market names.

For progressive Equity Replay, `useWorkspaceAnalysis` owns stream admission,
cancellation, provisional previews, and manual retry. Transport parsing lives in
`api/equityReplayStream.ts`; verified results remain separate from previews. See
[streaming replay contracts](../docs/contracts/backtests.md#streaming-equity-replay).

## Loading Boundaries

- Application startup owns navigation, theme, shared transport, and execution-log
  selection state. Both workspace implementations load only on first navigation.
- Chart toolbar dialogs load on first opening. Keep Symbol search mounted after
  its first use to retain the search; other dialogs retain their existing close
  lifecycle. Loading and retry states use the dialog shell so clicks respond immediately.
- In release installations, the strategy selector displays host folder paths
  supplied by the backtester API. An explicit reload refreshes the catalog and
  reports per-file errors while keeping the creation draft open.
- Backtest history does not mount creation or inspection. Creation loads on first
  opening per creation session and stays mounted across close/reopen; a submitted
  session does not initialize the next draft until requested. Inspection loads on
  first analysis and retains its existing session within Backtests, avoiding duplicate
  member reads on history/detail switches. Route-level KeepAlive pauses consumers
  when leaving the Backtest Workspace.
- Heatmap rendering and Equity Replay charts load when their data makes them visible.
  Shared models stay with their existing owners; form steps and small controls are
  kept together to avoid fragmenting one interaction into many downloads.
- Import icons from their individual package modules. Icon and rendering barrels
  can expand the development module graph even when production removes unused exports.
- Chart overlay restoration and trade navigation import the backtester client only
  when a selected Run needs data; a plain chart does not import replay transport.
- Shared Market/Timeframe state, backtest overlay selection, contracts, and transport
  legitimately cross views. Keep chart rendering and indicator calculation owners
  out of the backtest history graph. `test/router/index.loading-boundaries.spec.ts`
  checks those import boundaries; navigation and creation tests check activation
  and request timing.
