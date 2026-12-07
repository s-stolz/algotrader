# Approved Bot setup and controls

The approved interaction and visual reference is the guided setup (`variant=steps`) at commit `b897ba7a2a84ec72af2c82d806298326cde57560`. Use this revision when writing the implementation spec, building the UI, and reviewing the PR. The linked screens were captured from that checkout. [Design decision](https://github.com/s-stolz/algotrader/issues/62)

## Review the production implementation

Include this reference in each implementation ticket that touches these screens. In the PR, pair captures of the implementation with the corresponding reference views below at the same viewport and zoom. Exercise the transitions as well as the screens. Before acceptance, fix any difference in the layout, labels, controls or behavior, or record the user’s approval for that specific change. Example prices, timestamps, account names and server-generated IDs can vary.

| Flow | Acceptance check | Reference views |
| --- | --- | --- |
| Chart entry | **Create Bot** sits immediately after **Indicator**. It opens Setup with the chart timeframe. A compatible broker market prefills the instrument. The user can choose another instrument without changing the chart. | [Toolbar and drawer](screens/chart-and-bots.png) · [Chart draft](screens/chart-setup.png) |
| Backtest entry | Each Runs row has a circular chip icon matching the Bot tab, aligned with the other row actions. Hover reads **Create Bot**. The accessible name identifies the run. Activate the second row in a sweep and verify its version, parameters, timeframe, sizing, leverage, protections, directions, limits and schedule in the draft. Changing or canceling the draft preserves the source run. Unmatched markets and unavailable versions require an explicit choice. | [Run actions](screens/run-actions.png) · [Draft from an ORB run](screens/backtest-template.png) |
| Guided creation | Use the shared step modal and the app’s Naive UI controls. Keep the 700 × 550 px desktop card, background, border, top-right close control, persistent navigation and footer. Long forms scroll inside the body. At narrow widths match the single-column form and wrapped navigation. | [Desktop Setup](screens/setup.png) · [390 px mobile Setup](screens/mobile-setup.png) |
| Step contents | **Setup** contains Bot name, Trading Account, Broker instrument, Strategy and Timeframe. Display the release version alongside the strategy name. **Parameters** shows strategy-specific controls. **Execution** uses the backtest sizing and protection editor, plus the trading rules inherited from a run. **Review** shows the resolved values. Going back preserves edits. | [Parameters](screens/parameters.png) · [Execution](screens/execution.png) · [Review](screens/review.png) |
| Create and copy | Final **Create Bot** saves a stopped bot, closes the wizard and shows its account’s Bot tab. **Copy configuration** opens a new editable draft. Saving the copy gives it its own empty run history. The approved screens omit the older “Copied from” banners and standalone revision footer. | [Review](screens/review.png) · [Bot configuration](screens/configuration.png) |
| Start | **Start Bot** opens the same configuration summary used under **View configuration**, titled **Confirm Start**. Closing it leaves the bot stopped. **Confirm Start** starts one execution. Match the compact summary without the earlier repeated account/status line, fresh-signal banner or extra navigation step. Preserve the reason for a blocked Start. | [Start confirmation](screens/confirm-start.png) |
| Stop and history | Stop shows managed positions and the decision about pending entries. Confirming stops the execution. A later confirmed Start creates a new run under the same bot. **Run history** is a collapsed disclosure inside saved configuration, shown once a bot has run. It lists UTC start/end times, lifecycle reasons and running state. Trade details belong in Trades. | [Stop](screens/stop.png) · [Expanded run history](screens/run-history.png) |

## Run the reference

Use the repository’s Node version. From `frontend/`, run `npm ci`, then `npm run dev -- --host 127.0.0.1 --port 5188 --strictPort`. Open the chart and Bot drawer with `/?variant=steps&drawer=Bot`. Append `&create=sample` for the deterministic guided draft. For the per-run action, open `/backtests?variant=steps` with the local backtester running and inspect a saved run. Bot creation and commands in this reference use in-memory demo state.

Desktop captures use a 1360 × 840 CSS-pixel viewport, mobile uses 390 × 844, both at 100% zoom. The desktop modal images are cropped to the card. The run-action image is cropped to the action group.

## Source components

- [Shared modal](../../../frontend/src/components/Common/BaseStepModal.vue) and [Bot layout rules](../../../frontend/src/views/live-account-prototype/bot-flow/flow.css)
- [Guided flow and lifecycle actions](../../../frontend/src/views/live-account-prototype/bot-flow/BotFlow.vue), [field controls](../../../frontend/src/views/live-account-prototype/bot-flow/BotDraftFields.vue) and [risk editor](../../../frontend/src/views/BacktestRiskFields.vue)
- [Chart toolbar](../../../frontend/src/components/TopBar/TheTopBar.vue), [Runs table actions](../../../frontend/src/views/workspace/comparison/comparisonRunActions.ts), [Bot row](../../../frontend/src/views/live-account-prototype/BotRow.vue) and [run history](../../../frontend/src/views/live-account-prototype/bot-flow/ExecutionHistory.vue)
