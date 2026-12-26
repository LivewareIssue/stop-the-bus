# Card games site

A small site for playing card games on phones, served by one AWS Lambda function.

- **Stop the Bus** (`play/`), **Trumps** (`trumps/`), **Sevens** (`sevens/`), **Blob**
  (`blob/`) and **German whist** (`whist/`, for two) are online games for any mix of people and
  rules-based agents. So is **Codenames** (`codenames/`), where people choose their team in the
  waiting room and agents fill the places that are left. One person
  creates a game and gets a single link to send round; everyone who opens it takes a place in a
  waiting room, the host chooses how many agents sit in, and then deals. Each person plays on their own phone and only sees their own cards. The
  server deals and runs the game.
- **The Stop the Bus tracker** (`tracker/`) is for a real game of Stop the Bus. You record what
  everyone can see at the table (what each opponent drew and threw, and whether they stopped
  the bus) and on your turn the `SimpleAgent` says what it would do.
- **The Blob tracker** (`blob-tracker/`) keeps score for a real game of Blob. You enter the bids
  and the tricks, and it works out the blobs. It uses the same scoreboard as the online game, and
  has the same choices about the hands.
- **Accounts** (`login/`, `account/`, `settings/`, `avatar/`) give people a name, a cartoon
  avatar and some pretend money. There are no passwords, and nobody needs an account unless a
  game is for money. They are kept in a database, which only works when the site runs on your own
  machine: the hosted site has no accounts or money games yet (see `TODO.md`).
- The home page lists these, and the games the phone has taken part in, so a game in progress
  can be picked up again. The menu goes straight to the latest one. Whoever created a game can
  end it from the home page, for everyone, which gives back any money paid into it.

## Adding a game

A game is a module with the same few functions as `online.py` (Stop the Bus) and `trumps.py`:
`new_game`, `start`, `act`, `run`, `advance`, `play_again`, `view` and `upgrade`, plus `KIND`,
`MIN_PLAYERS` and `MAX_PLAYERS`. Register it in `GAMES` in `handler.py`, give it a page that
calls `startRoom()` from `room.js` with a function to draw the game, and add both to `PAGES`,
`build.py` and the home page. Give it usual prices in `money.py` and `room.js`, and a name in
`accounts.js`. A game without prices, like Codenames, can't be played for money. Waiting rooms, links, keys, saving and the calibration record
are shared (`rooms.py`, `store.py`, `room.js`).

## How it works

- `handler.py` is an AWS Lambda handler. It serves the pages, the files they share
  (`site.css` and the scripts), and four endpoints.
- `POST api/advise` serves the tracker: it calls `SimpleAgent` directly and keeps no state.
- `tracker.html` keeps the whole game in the browser (`localStorage`) as a list of events, so
  **Undo** just removes the last one. **Options > Copy the game log** exports it as JSON,
  including what the agent advised at each step and what you actually did.
- Every URL starts with a secret path segment, set in the `TRACKER_TOKEN` environment
  variable. Requests without it get a 404.
- `POST api/game` serves the online games. A game is one small JSON document; each request
  loads it, applies one move, and saves it. `online.py` does this for Stop the Bus on the
  simulation engine; `trumps.py`, `sevens.py` and `blob.py` each hold the rules of their game
  and a simple agent for its agent seats. Blob plays its tricks with the code in `trumps.py`.
  Its agents also use `blob_net.json`, which comes from `training/blob_train.py`.
  German whist (`whist.py`) uses that code too, and its agent is in `whist_agent.py`. The agent is
  only given what a person in its seat could have seen, and its difficulty is how much of that it
  remembers and how hard it thinks. It tries its cards against guesses at the rest while there is a
  pile. With everything remembered it works out the last 13 tricks exactly.
  Codenames (`codenames.py`) comes with one set of words, `codenames_words.json`. Its agents only
  play with those. They choose clues from `codenames_clues.txt`, and know which words are related
  from `codenames_vectors.bin`, which `training/codenames_vectors.py` makes out of
  [GloVe](https://nlp.stanford.edu/projects/glove/) (public domain).
  An agent takes 1.5 seconds over its turn (`AGENT_TURN_SECONDS` in `rooms.py`) so people can
  follow the play. Nothing waits on the server: a game notes when its next agent is due, and
  the first page to ask after that moves it on. If nobody has the game open, it waits.
  Once someone has joined, their link carries their own key, and a person is only ever sent
  their own hand.
- The games of tricks share `tricks.js`, and `blob.js` is shared by Blob and its tracker, which
  keeps everything in the browser (`localStorage`) and never calls the server.
- A game can be played for pretend money, at prices the host can change in steps of 5p. The games
  know nothing about it: after each request `money.py` works out from the game's document what
  every seat has paid into the pot, and who gets it at the end.
- `POST api/words` imports more sets of words for Codenames (`word_sets.py`), from the page
  `word-sets/`. They are kept in the database, so the hosted site can't have any yet. A set is JSON
  in this form, with at least 25 words, or a list of several:

  ```json
  {"name": "Christmas", "words": ["Holly", "Sleigh", "Snow"]}
  ```
- `POST api/account` serves people's accounts (`accounts.py`). They are kept as a history, which
  is only ever added to; balances, loans and results are all worked out from it. A move is saved
  together with what it costs, so neither can happen without the other. While a game of Blob is
  being played, other people see its players' balances from before it, which would otherwise give
  the scores away.
- People can be invited to a game by their account, when it is created or from its waiting room.
  The invitation is kept in the game's document (`invites.py`), and shows on their All games page,
  which asks `POST api/invites` for the ones they could still join.
- Every page loads `avatar.js`, which draws avatars from a small list of choices, `accounts.js`,
  and `menu.js`, which adds the balance and the menu to the page's header.
- `store.py` keeps the games and accounts: in a SQLite file when run locally, and the games only
  in a DynamoDB table when `GAME_TABLE` is set. A version number on each save stops two
  simultaneous moves overwriting each other.
- Every decision a person makes online is filed beside what the agent would have done with
  the same hand, as separate small items next to the game. That is calibration data from
  real play, with its full context.

## Run it locally

```
TRACKER_TOKEN=dev uv run python tracker/local.py
```

Then open <http://localhost:8000/dev/>. No AWS account is needed.

Games and accounts are kept in `card-games-data/games.db` in your home folder, or the file that
`GAME_FILE` names, so they are still there after a restart. While it runs, `upkeep.py`:

- gives back the money in any game nobody has touched for a day;
- deletes games two weeks after they were created. What is kept for good is in people's accounts:
  which game it was, who played, what each of them paid for and won, and the pot;
- works out every account again from the history once a day, checks that the players of each game
  agree about it, and says so on the page of everyone's balances if anything is wrong;
- copies the database into `backups` beside it once a day, and keeps the last 30 copies. To go
  back to one, stop the site and put the copy in place of `games.db`.

## Deploy

```
uv run python tracker/build.py        # writes dist/tracker.zip
```

Create a Lambda function from the zip with:

| Setting | Value |
|---|---|
| Runtime | Python 3.12, arm64 |
| Handler | `handler.handler` |
| Memory / timeout | 256 MB / 5 s |
| Environment | `TRACKER_TOKEN` set to a long random string |
| | `GAME_TABLE` set to the DynamoDB table's name (online game only) |
| Reserved concurrency | 2 |
| Function URL | Auth type `NONE` |

The function URL needs two resource-policy statements for public access:
`lambda:InvokeFunctionUrl` (with `FunctionUrlAuthType` `NONE`) and `lambda:InvokeFunction`
(with `InvokedViaFunctionUrl`). The site is then at
`https://<url-id>.lambda-url.<region>.on.aws/<TRACKER_TOKEN>/`.

The online games also need a DynamoDB table with a string partition key `id`, on-demand
billing, and time-to-live on the `expires` attribute so finished games delete themselves
after two weeks. The function's role needs `dynamodb:GetItem` and `dynamodb:PutItem` on it.

## Cost

Nothing runs while idle: no API Gateway, bucket or server, and the table is billed per
request with no standing charge. Lambda
bills per request and per millisecond, and one person's use sits far inside the monthly
free allowance (1 million requests and 400,000 GB-seconds).

The guardrails are the secret path, a reserved concurrency of 2 so a flood of requests
cannot fan out, and a short log retention so logs do not accumulate.

## Remove it

Delete the function (which removes its URL), its log group, its IAM role, and the games
table.
