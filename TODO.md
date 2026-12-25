# To do

## Accounts on the hosted site

Accounts and games are kept in a SQLite file when the site runs on your own machine
(`SqliteStore` in `tracker/store.py`). The hosted site keeps its games in DynamoDB, which has
nowhere to keep accounts yet, so it hides them and only offers games without money.

- [ ] Give `DynamoStore` the same functions for accounts as `SqliteStore`. It needs a second table,
      keyed by person, and the function's role needs `UpdateItem` and `Query`.
- [ ] Save a move and what it costs in one `TransactWriteItems`.
- [ ] Run the tests in `tests/test_accounts.py` on both.

## Accounts on your own machine

- [ ] Once everyone has opened the site on the phones they used before there was a database, take out
      the copying of their old accounts: `copyOldAccounts` in `accounts.js` and `copy_history` in
      `accounts.py`. Until then, somebody who knows how could send made-up accounts.
- [ ] Keep a second copy of the backups somewhere other than this machine.

## Keep every game

Every account can be rebuilt from the history, and the site checks once a day that they match. The
cards and moves of a game are still deleted after two weeks.

- [ ] Save every shuffle and move, so that any game can be played back for good. Nothing keeps the
      shuffles today.
