"""Local synthetic approval records used to isolate execution and rotation tests."""

from afq import data, jobs, policy
from afq.strategy_rules import encode
from afq.validation_protocol import LONG_TERM, specification, minimum_excess


def sealed_approval(db, run, version, axis, *, stamp=None):
    stamp = stamp or data.utc()
    sha = data.digest(run.encode())
    bound = dict(
        run=run,
        version=version - 1,
        axis=axis,
        snapshot="fixture",
        seal=sha,
        specification=data.digest(encode(specification()).encode()),
    )
    dates = (
        data.sessions("2022-01-01", "2023-12-31").index[:LONG_TERM].strftime("%Y-%m-%d")
    )
    jobs.sql(db, "INSERT INTO run_seals VALUES(?,?,?)", (run, sha, stamp))
    jobs.sql(
        db,
        "INSERT INTO forward_plans VALUES(?,?,?,?,?,?)",
        (
            run,
            policy.FAMILY,
            "2021-12-31T19:00:00Z",
            dates[0],
            dates[-1],
            encode(dict(binding=bound, sessions=LONG_TERM)),
        ),
    )
    previous = data.digest(encode([run, bound]).encode())
    for day in dates:
        body = encode(dict(day=day, run=run))
        seal = data.digest((previous + body).encode())
        jobs.sql(
            db,
            "INSERT INTO validation_shadow VALUES(?,?,?,?,?,?)",
            (run, day, "fixture", previous, seal, body),
        )
        previous = seal
    outcome = dict(
        passed=True,
        qualified=LONG_TERM,
        forward_execution=dict(
            passed=True,
            sessions=LONG_TERM,
            head=previous,
            binding=bound,
            minimum_excess=minimum_excess(),
        ),
    )
    jobs.sql(
        db, "INSERT INTO forward_verdicts VALUES(?,?,?)", (run, stamp, encode(outcome))
    )
