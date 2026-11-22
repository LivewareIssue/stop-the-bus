# Game tracker

A phone-sized page for tracking a real game of Stop the Bus and asking the rules-based
`SimpleAgent` what it would do on your turn.

You record what everyone can see at the table: what each opponent drew (deck or discard),
what they threw, and whether they stopped the bus. On your turn the agent says whether to
take the top discard, which card to throw, and whether to stop the bus. The page works out
whose turn it is, which cards opponents are known to hold, and when the round ends.

## How it works

- `handler.py` is an AWS Lambda handler. It serves `index.html` and one endpoint,
  `POST api/advise`, which calls `SimpleAgent` directly. It keeps no state.
- `index.html` keeps the whole game in the browser (`localStorage`) as a list of events, so
  **Undo** just removes the last one. **Menu > Copy the game log** exports it as JSON,
  including what the agent advised at each step and what you actually did.
- Every URL starts with a secret path segment, set in the `TRACKER_TOKEN` environment
  variable. Requests without it get a 404.

## Run it locally

```
TRACKER_TOKEN=dev uv run python tracker/local.py
```

Then open <http://localhost:8000/dev/>. No AWS account is needed.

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
| Reserved concurrency | 2 |
| Function URL | Auth type `NONE` |

The function URL needs two resource-policy statements for public access:
`lambda:InvokeFunctionUrl` (with `FunctionUrlAuthType` `NONE`) and `lambda:InvokeFunction`
(with `InvokedViaFunctionUrl`). The page is then at
`https://<url-id>.lambda-url.<region>.on.aws/<TRACKER_TOKEN>/`.

## Cost

There is nothing that runs while idle: no API Gateway, database, bucket or server. Lambda
bills per request and per millisecond, and one person's use sits far inside the monthly
free allowance (1 million requests and 400,000 GB-seconds).

The guardrails are the secret path, a reserved concurrency of 2 so a flood of requests
cannot fan out, and a short log retention so logs do not accumulate.

## Remove it

Delete the function (which removes its URL), its log group, and its IAM role.
