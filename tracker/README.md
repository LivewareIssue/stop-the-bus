# Game tracker

A phone-sized page for tracking a real game of Stop the Bus and asking the rules-based
`SimpleAgent` what it would do on your turn.

You record what everyone can see at the table: what each opponent drew (deck or discard),
what they threw, and whether they stopped the bus. On your turn the agent says whether to
take the top discard, which card to throw, and whether to stop the bus. The page works out
whose turn it is, which cards opponents are known to hold, and when the round ends.

There is also an online game at `play/` under the same address, for 2 to 8 players in any mix
of people and `SimpleAgent` players. One person creates a game and gets a single link to send
round; everyone who opens it takes a place in a waiting room, the host chooses how many agents
sit in, and then deals. Each person plays on their own phone. The server deals and runs the
game on the same engine as the simulations.

## How it works

- `handler.py` is an AWS Lambda handler. It serves `index.html` and one endpoint,
  `POST api/advise`, which calls `SimpleAgent` directly. It keeps no state.
- `index.html` keeps the whole game in the browser (`localStorage`) as a list of events, so
  **Undo** just removes the last one. **Menu > Copy the game log** exports it as JSON,
  including what the agent advised at each step and what you actually did.
- Every URL starts with a secret path segment, set in the `TRACKER_TOKEN` environment
  variable. Requests without it get a 404.
- `online.py` runs the online game. A game is one small JSON document; each request loads
  it, applies one move, lets the agents play until a person is needed again, and saves it.
  Once someone has joined, their link carries their own key, and a person is only ever sent
  their own hand.
- `store.py` keeps those documents: in memory when run locally, in a DynamoDB table when
  `GAME_TABLE` is set. A version number on each save stops two simultaneous moves
  overwriting each other.
- Every decision a person makes online is filed beside what the agent would have done with
  the same hand, as separate small items next to the game. That is calibration data from
  real play, with its full context.

## Run it locally

```
TRACKER_TOKEN=dev uv run python tracker/local.py
```

Then open <http://localhost:8000/dev/> for the tracker or <http://localhost:8000/dev/play/>
for the online game. No AWS account is needed.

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
(with `InvokedViaFunctionUrl`). The page is then at
`https://<url-id>.lambda-url.<region>.on.aws/<TRACKER_TOKEN>/`.

The online game also needs a DynamoDB table with a string partition key `id`, on-demand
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
