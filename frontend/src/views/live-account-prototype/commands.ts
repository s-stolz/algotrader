import type { Account, Bot, Command, Exposure } from './accounts';

export const waitingOnBroker = (command: Command) =>
  ['Pending', 'Outcome unknown'].includes(command.status);

export function hasUnsettledBotInstrumentCommand(
  account: Account,
  symbol: string,
) {
  return account.commands.some(
    (command) => command.symbol === symbol && waitingOnBroker(command),
  );
}

function reconcileWait(account: Account) {
  for (const bot of account.bots.filter((bot) => bot.waiting)) {
    const exposed = [...account.positions, ...account.orders].some(
      (row) => row.symbol === bot.symbol,
    );
    if (!exposed && !hasUnsettledBotInstrumentCommand(account, bot.symbol))
      bot.waiting = false;
  }
}

export function submit(
  account: Account,
  row: Exposure,
  units: number,
  cancel: boolean,
  outcome: string,
) {
  const command: Command = {
    id: row.id,
    symbol: row.symbol,
    action: cancel ? 'Cancel' : 'Close',
    units,
    status: 'Pending',
  };
  account.commands.unshift(command);
  window.setTimeout(() => {
    if (outcome === 'Unknown' || account.connection === 'Disconnected') {
      command.status = 'Outcome unknown';
    } else if (outcome === 'Reject') {
      command.status = 'Rejected · Market closed';
    } else {
      command.status = 'Confirmed';
      if (cancel)
        account.orders = account.orders.filter((order) => order.id !== row.id);
      else {
        const realized = (row.pnl * units) / row.units;
        row.units -= units;
        row.pnl -= realized;
        account.balance += realized;
        account.deals.unshift({
          time: '09:42:18',
          symbol: row.symbol,
          side: row.side === 'Buy' ? 'Sell' : 'Buy',
          units,
          origin: 'Manual close',
          position: row.id,
        });
        account.positions = account.positions.filter(
          (position) => position.units > 0,
        );
        const activeBot = account.bots.find(
          (bot) => bot.symbol === row.symbol && bot.running,
        );
        if (activeBot && account.mode === 'Netted') {
          row.manager = 'Manual';
          activeBot.waiting = true;
          for (const order of account.orders.filter(
            (order) => order.manager === activeBot.name,
          )) {
            if (
              !account.commands.some(
                (item) => item.id === order.id && waitingOnBroker(item),
              )
            ) {
              submit(account, order, order.units, true, 'Confirm');
            }
          }
        }
      }
    }
    const owner = row.botExecution;
    const execution = account.bots
      .find((b) => b.name === owner?.bot)
      ?.history.find((run) => run.number === owner?.number);
    if (execution) {
      execution.events.push({
        at: Date.now(),
        title: command.action + ' · ' + command.status,
        detail:
          units.toLocaleString('en-US') +
          ' units · ' +
          row.symbol +
          ' · ' +
          row.id,
      });
    }
    // Updating through the account also publishes the final state of a command with no fill.
    account.commands = [...account.commands];
    reconcileWait(account);
  }, 1400);
}

export function stop(
  account: Account,
  bot: Bot,
  cancelEntries: boolean,
  outcome: string,
) {
  bot.running = false;
  bot.waiting = false;
  const current = bot.history.find((entry) => entry.number === bot.run);
  if (current) {
    const positions = account.positions.filter(
      (row) => row.manager === bot.name,
    ).length;
    const entries = account.orders.filter(
      (row) => row.manager === bot.name,
    ).length;
    current.stoppedAt = Date.now();
    const exposure = positions
      ? 'Positions left open: ' + positions + '.'
      : 'No open positions.';
    const pending = entries
      ? (cancelEntries ? 'Requested cancellation of ' : 'Left active: ') +
        entries +
        ' pending ' +
        (entries === 1 ? 'entry.' : 'entries.')
      : 'No pending entries.';
    current.events.push({
      at: current.stoppedAt,
      title: 'Stopped by user',
      detail: exposure + ' ' + pending,
    });
  }
  for (const position of account.positions.filter(
    (row) => row.manager === bot.name,
  ))
    position.manager = 'Manual';
  for (const order of account.orders.filter(
    (row) => row.manager === bot.name,
  )) {
    order.manager = 'Manual';
    if (
      cancelEntries &&
      !account.commands.some(
        (item) => item.id === order.id && waitingOnBroker(item),
      )
    ) {
      submit(account, order, order.units, true, outcome);
    }
  }
}
