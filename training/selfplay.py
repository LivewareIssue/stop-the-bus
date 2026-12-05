"""Self-play training in time-boxed runs.

    uv run python training/selfplay.py run  --run selfplay-v1 --minutes 8
    uv run python training/selfplay.py eval --run selfplay-v1 --seconds 120

`run` picks up from training/runs/<run>/state.pt if it is there (otherwise from the pre-trained
network), trains until the time is up, and leaves one file to keep: chunk-<iteration>.tar, holding
everything needed to carry on from another machine. Nothing here talks to AWS; the tar is
uploaded separately.

How it learns: the network plays games against a mix of rules agents, itself and its own earlier
snapshots, choosing with a little randomness. Each round is scored as "lives the others lost on
average, minus lives I lost". Choices that did better than a separate estimator expected are made
more likely, worse ones less likely (PPO, with small steps so it cannot wander far from a
snapshot that was working).

Round 2 (selfplay-v2): rounds are scored by how far they moved the player's chance of winning the
game (worked out from everyone's lives), and the network is also trained to predict whether the
next player will pick up the card it throws.
"""

import argparse
import json
import logging
import random
import tarfile
import time
from multiprocessing import get_context
from multiprocessing.pool import Pool
from pathlib import Path
from typing import Any

import numpy as np
import torch
from wide import (
    DISCARD,
    NetAgent,
    Policy,
    RulesAgent,
    WideNet,
    load_net,
    play_game,
    state_arrays,
    use_original_rules_agent,  # fmt: skip
    use_quick_rules_agent,
)

RUNS = Path("training/runs")
PRETRAINED = Path("training/checkpoints/wide2_pretrained.pt")

PLAYER_COUNTS: list[int] = [2, 3, 4, 4, 4, 5, 6]
RULES_SHARE, PAST_SHARE = 0.35, 0.25  # the rest of the other seats are the current network
POOL_SIZE, POOL_EVERY = 6, 4
EVAL_EVERY = 4

Weights = dict[str, np.ndarray]


def training_games(job: tuple[Weights, list[Weights], float, int]) -> dict[str, Any]:
    weights, past, seconds, seed = job
    logging.disable(logging.CRITICAL)
    use_quick_rules_agent()
    random.seed(seed)
    current = Policy(weights)
    earlier = [Policy(w) for w in past]
    learners: list[NetAgent] = []
    games = 0
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        agents: list[Any] = [NetAgent(current, explore=True, record=True)]
        for _ in range(random.choice(PLAYER_COUNTS) - 1):
            kind = random.random()
            if kind < RULES_SHARE:
                agents.append(RulesAgent())
            elif kind < RULES_SHARE + PAST_SHARE and earlier:
                agents.append(NetAgent(random.choice(earlier), explore=True))
            else:
                agents.append(NetAgent(current, explore=True, record=True))
        random.shuffle(agents)
        play_game(agents)
        games += 1
        learners.extend(a for a in agents if isinstance(a, NetAgent) and a.record)

    rows = [row for agent in learners for row in agent.finished]
    return {
        "x": np.stack([d[0] for d, _ in rows]).astype(np.float16),
        "phase": np.array([d[1] for d, _ in rows], dtype=np.int64),
        "choice": np.array([d[2] for d, _ in rows], dtype=np.int64),
        "log_p": np.array([d[3] for d, _ in rows], dtype=np.float32),
        "result": np.array([r for _, r in rows], dtype=np.float32),
        "pickup": np.array([d[4] for d, _ in rows], dtype=np.int64),
        "games": games,
        "offered": sum(agent.offered for agent in learners),
        "picked_up": sum(agent.picked_up for agent in learners),
    }


def eval_games(job: tuple[Weights | None, float, int, bool]) -> dict[str, Any]:
    """One seat plays greedily (its best choice every time) against three rules agents.
    With weights=None the seat is another rules agent, which measures the level score."""
    weights, seconds, seed, exact = job
    logging.disable(logging.CRITICAL)
    use_original_rules_agent() if exact else use_quick_rules_agent()
    random.seed(seed)
    policy = Policy(weights) if weights is not None else None
    wins = games = unfinished = offered = picked_up = 0
    rounds: list[float] = []
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        seat = random.randrange(4)
        agents: list[Any] = [RulesAgent() for _ in range(4)]
        if policy is not None:
            agents[seat] = NetAgent(policy)
        winner = play_game(agents)
        games += 1
        wins += winner == seat
        unfinished += winner < 0
        offered += agents[seat].offered
        picked_up += agents[seat].picked_up
        if policy is not None:
            rounds.extend(agents[seat].round_results)
    return {"wins": wins, "games": games, "unfinished": unfinished, "rounds": rounds,
            "offered": offered, "picked_up": picked_up}  # fmt: skip


def summarise(results: list[dict[str, Any]]) -> dict[str, float]:
    wins = sum(r["wins"] for r in results)
    games = sum(r["games"] for r in results)
    rounds = np.array([value for r in results for value in r["rounds"]] or [0.0])
    rate = wins / games
    return {
        "games": games,
        "win_rate": rate,
        "win_rate_error": 1.96 * (rate * (1 - rate) / games) ** 0.5,
        "round_score": float(rounds.mean()),
        "round_score_error": float(1.96 * rounds.std() / max(len(rounds), 1) ** 0.5),
        "rounds": len(rounds),
        "unfinished": sum(r["unfinished"] for r in results),
        "fed": sum(r["picked_up"] for r in results) / max(sum(r["offered"] for r in results), 1),
    }


def improve(net: WideNet, optim: torch.optim.Optimizer, data: dict[str, torch.Tensor],
            args: argparse.Namespace, policy_on: bool) -> dict[str, float]:  # fmt: skip
    x, phase, choice, pickup = data["x"], data["phase"], data["choice"], data["pickup"]
    log_p_old, result = data["log_p"], data["result"]
    with torch.no_grad():
        expected = net.value(x.float())
    advantage = result - expected
    advantage = (advantage - advantage.mean()) / (advantage.std() + 1e-6)
    stats = {"value_loss": 0.0, "entropy": 0.0, "shift": 0.0, "pickup_loss": 0.0}
    steps = 0
    for _ in range(args.epochs):
        order = torch.randperm(len(x))
        for start in range(0, len(order), args.batch):
            batch = order[start : start + args.batch]
            xb = x[batch].float()
            scores, pickup_scores = net.logits_and_pickup(xb, phase[batch])
            known = (phase[batch] == DISCARD) & (pickup[batch] >= 0)
            thrown = pickup_scores[known].gather(1, choice[batch][known].unsqueeze(1)).squeeze(1)
            guess_loss = torch.nn.functional.binary_cross_entropy_with_logits(
                thrown, pickup[batch][known].float()
            )
            allowed = torch.isfinite(scores)
            log_p_all = torch.log_softmax(scores, dim=1)
            log_p = log_p_all.gather(1, choice[batch].unsqueeze(1)).squeeze(1)
            safe = torch.where(allowed, log_p_all, torch.zeros_like(log_p_all))
            entropy = -(safe.exp() * safe * allowed).sum(1).mean()
            ratio = (log_p - log_p_old[batch]).exp()
            gain = torch.minimum(
                ratio * advantage[batch],
                ratio.clamp(1 - args.clip, 1 + args.clip) * advantage[batch],
            ).mean()
            value_loss = ((net.value(xb) - result[batch]) ** 2).mean()
            # While the estimator warms up nothing may move the playing network: the pickup
            # prediction shares its layers, and on its own it pulled the play out of shape.
            # Afterwards a small pull towards the choices actually made keeps each step local.
            loss = value_loss
            if policy_on:
                drift = (log_p_old[batch] - log_p).mean()
                loss = loss - gain - args.entropy * entropy + args.anchor * drift
                loss = loss + args.pickup_weight * guess_loss
            optim.zero_grad()
            loss.backward()  # type: ignore[no-untyped-call]
            torch.nn.utils.clip_grad_norm_(net.parameters(), 1.0)
            optim.step()
            steps += 1
            stats["value_loss"] += value_loss.item()
            stats["pickup_loss"] += guess_loss.item()
            stats["entropy"] += entropy.item()
            stats["shift"] += (log_p_old[batch] - log_p).mean().item()
    return {name: value / steps for name, value in stats.items()}


def save_state(folder: Path, state: dict[str, Any]) -> None:
    temporary = folder / "state.tmp"
    torch.save(state, temporary)
    temporary.replace(folder / "state.pt")


def run(args: argparse.Namespace) -> None:
    started = time.monotonic()
    budget = args.minutes * 60
    folder = RUNS / args.run
    folder.mkdir(parents=True, exist_ok=True)
    torch.manual_seed(0)
    torch.set_num_threads(2)

    net = WideNet()
    playing = [p for name, p in net.named_parameters() if not name.startswith("critic")]
    optim = torch.optim.Adam(
        [{"params": playing, "lr": args.lr}, {"params": net.critic.parameters(), "lr": 1e-3}]
    )
    if (folder / "state.pt").exists():
        state = torch.load(folder / "state.pt", weights_only=False)
        net.load_state_dict(state["net"])
        optim.load_state_dict(state["optim"])
        print(f"carrying on {args.run} from iteration {state['iteration']}")
    else:
        net.load_state_dict(torch.load(args.start))
        state = {"iteration": 0, "pool": [], "decisions": 0, "games": 0, "seconds": 0.0}
        print(f"starting {args.run} from the pre-trained network")

    log = (folder / "log.jsonl").open("a")
    with get_context("spawn").Pool(args.workers) as pool:
        while True:
            lap = time.monotonic()
            spent = lap - started
            if spent + args.play_seconds + 25 > budget:
                break
            iteration = state["iteration"] + 1
            weights = state_arrays(net)
            jobs = [
                (weights, state["pool"], args.play_seconds, iteration * 100 + w)
                for w in range(args.workers)
            ]
            parts = pool.map(training_games, jobs)
            data = {
                key: torch.from_numpy(np.concatenate([p[key] for p in parts]))
                for key in ("x", "phase", "choice", "log_p", "result", "pickup")
            }
            policy_on = iteration > args.warm_up
            stats = improve(net, optim, data, args, policy_on)
            games = sum(p["games"] for p in parts)
            entry: dict[str, Any] = {
                "iteration": iteration, "decisions": len(data["x"]), "games": games,
                "training_chance_gain": round(float(data["result"].mean()), 5),
                "training_fed": round(
                    sum(p["picked_up"] for p in parts) / max(sum(p["offered"] for p in parts), 1), 4
                ),
                "policy_learning": policy_on, **{k: round(v, 5) for k, v in stats.items()},
            }  # fmt: skip
            if iteration % EVAL_EVERY == 0:
                entry["check"] = check(
                    pool, state_arrays(net), args.check_seconds, iteration, args.workers
                )
            if iteration % POOL_EVERY == 0:
                state["pool"] = (state["pool"] + [state_arrays(net)])[-POOL_SIZE:]
            state.update(iteration=iteration, net=net.state_dict(), optim=optim.state_dict())
            state["decisions"] += len(data["x"])
            state["games"] += games
            state["seconds"] += time.monotonic() - lap
            save_state(folder, state)
            log.write(json.dumps(entry) + "\n")
            log.flush()
            line = (
                f"iteration {iteration:>3}: {entry['decisions']:,} decisions, {games} games,"
                f" entropy {stats['entropy']:.3f}"
            )
            if "check" in entry:
                c = entry["check"]
                line += (
                    f" | vs rules: wins {100 * c['win_rate']:.1f}%"
                    f" +/- {100 * c['win_rate_error']:.1f},"
                    f" round score {c['round_score']:+.4f} +/- {c['round_score_error']:.4f},"
                    f" discards picked up {100 * c['fed']:.1f}%"
                )
            print(line, flush=True)
    log.close()

    iteration = state["iteration"]
    snapshot = folder / f"net-{iteration:04d}.pt"
    torch.save(net.state_dict(), snapshot)
    chunk = folder / f"chunk-{iteration:04d}.tar"
    with tarfile.open(chunk, "w") as tar:
        for path in (folder / "state.pt", snapshot, folder / "log.jsonl"):
            tar.add(path, arcname=path.name)
        # The scripts that produced it travel with it, so a chunk can be resumed anywhere
        for path in sorted(Path(__file__).parent.glob("*.py")):
            tar.add(path, arcname=f"code/{path.name}")
    print(
        f"stopped at iteration {iteration} after {time.monotonic() - started:.0f}s this run; "
        f"totals: {state['decisions']:,} decisions, {state['games']:,} games, "
        f"{state['seconds'] / 60:.1f} minutes of training"
    )
    print(f"to keep: {chunk} ({chunk.stat().st_size / 1e6:.1f} MB)")


def check(pool: Pool, weights: Weights | None, seconds: float, seed: int, workers: int,
          exact: bool = False) -> dict[str, float]:  # fmt: skip
    jobs = [(weights, seconds, 7000 + seed * 10 + w, exact) for w in range(workers)]
    return summarise(pool.map(eval_games, jobs))


def evaluate(args: argparse.Namespace) -> None:
    path = Path(args.net) if args.net else None
    if path is None and not args.rules:
        path = sorted((RUNS / args.run).glob("net-*.pt"))[-1]
    weights = None if path is None else state_arrays(load_net(path))
    with get_context("spawn").Pool(args.workers) as pool:
        c = check(pool, weights, args.seconds, args.seed, args.workers, exact=args.exact)
    rules = "the original rules agent" if args.exact else "the quick rules agent"
    name = "a rules agent" if path is None else path.name
    print(
        f"{name} vs three of {rules}: won {100 * c['win_rate']:.1f}%"
        f" +/- {100 * c['win_rate_error']:.1f} "
        f"of {int(c['games']):,} games (level = 25%); round score {c['round_score']:+.4f} +/- "
        f"{c['round_score_error']:.4f} over {int(c['rounds']):,} rounds (level = 0); "
        f"next player picked up {100 * c['fed']:.1f}% of its discards;"
        f" {int(c['unfinished'])} unfinished"
    )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["run", "eval"])
    parser.add_argument("--run", default="selfplay-v2")
    parser.add_argument("--minutes", type=float, default=8)
    parser.add_argument("--workers", type=int, default=2)
    parser.add_argument("--play-seconds", type=float, default=20)
    parser.add_argument("--check-seconds", type=float, default=12)
    parser.add_argument("--warm-up", type=int, default=2, help="iterations before the play changes")
    parser.add_argument("--lr", type=float, default=1e-4)
    parser.add_argument("--clip", type=float, default=0.1)
    parser.add_argument("--entropy", type=float, default=0.01)
    parser.add_argument("--epochs", type=int, default=3)
    parser.add_argument("--batch", type=int, default=4096)
    parser.add_argument("--net", help="evaluate this network file instead of the run's latest")
    parser.add_argument("--rules", action="store_true", help="evaluate a rules agent in the seat")
    parser.add_argument("--start", default=str(PRETRAINED), help="network a new run starts from")
    parser.add_argument("--pickup-weight", type=float, default=0.2)
    parser.add_argument("--anchor", type=float, default=0.5)
    parser.add_argument("--seconds", type=float, default=120)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--exact", action="store_true", help="evaluate against the original agent")
    args = parser.parse_args()
    {"run": run, "eval": evaluate}[args.command](args)


if __name__ == "__main__":
    main()
