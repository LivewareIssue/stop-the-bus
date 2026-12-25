# To do

## Move accounts into a database

Accounts, avatars, loans, balances and game results are kept in each phone's browser for now, by
`tracker/accounts.js`. The server works out what a money game costs each player and who wins the
pot (`tracker/money.py`), and each browser adds that to its own copy. Moving to a database means:

- [ ] Save games on the server so that a restart doesn't lose them: SQLite when running locally,
      DynamoDB for the hosted site, both behind `Store` in `tracker/store.py`.
- [ ] Keep the history on the server instead. It is already one list that is only added to, so
      the entries described at the top of `accounts.js` can move over as they are. `read()` and
      `add()` are the only places that touch it.
- [ ] Charge players on the server, in the same save as the move that costs them. At the moment a
      phone catches up when it next opens the site.
- [ ] Copy over the accounts people have already made on their phones, and sort out any names used
      on more than one phone.
- [ ] Remove the notes on the login page and the Everyone tab that say accounts are kept in this
      browser.

These need the database before they can work properly:

- [ ] Log in to the same account from any phone.
- [ ] See everyone's balances and loans, not only those of people who use this phone.
- [ ] During a game of Blob, show players' balances from before the game on the Everyone tab, so
      that nobody can work out the scores early.
- [ ] Stop people changing their own balance. Anyone who knows how can edit what is in their browser.

## Keep every game

- [ ] Save every shuffle and move, so that any game can be played back and every account can be
      rebuilt from the history. Nothing keeps the shuffles today.
- [ ] Rebuild everything once a day, compare it with the balances, and report any difference.
