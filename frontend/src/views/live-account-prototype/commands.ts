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
      const originBot = account.bots.find((bot) =>
        row.origin.startsWith(bot.name + ' · '),
      );
      if (originBot) {
        originBot.history.unshift(
          row.origin + ' · ' + command.action + ' confirmed · ' + row.id,
        );
      }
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
  bot.history.unshift('Execution ' + bot.run + ' · Stopped by user');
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
