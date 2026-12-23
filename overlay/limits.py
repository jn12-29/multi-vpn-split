"""Settings shared by the launcher, Compose and the gateway."""
import math

DEFAULTS = dict(pids_limit=1024, memory_mb=3072, cpus=2, dante_max=160,
                dante_growth=60, sample_seconds=5, cooldown_seconds=60,
                resume_gap_seconds=15)


def options(values):
    unknown = values.keys() - DEFAULTS.keys()
    if unknown:
        raise ValueError(f"Unknown protection settings: {sorted(unknown)}")
    opts = DEFAULTS | values
    for key, value in opts.items():
        types = (float, int) if key == "cpus" else (int,)
        if type(value) not in types or not math.isfinite(value) or value <= 0:
            raise ValueError(f"Invalid protection.{key}")
    if not opts["dante_growth"] <= opts["dante_max"] < opts["pids_limit"]:
        raise ValueError("Require dante_growth <= dante_max < pids_limit")
    if opts["sample_seconds"] >= opts["resume_gap_seconds"]:
        raise ValueError("resume_gap_seconds must exceed sample_seconds")
    return opts


def resources(opts):
    memory = opts["memory_mb"] * 1024 * 1024
    return dict(pids_limit=opts["pids_limit"], mem_limit=memory, memswap_limit=memory * 2,
                cpu_period=100000, cpu_quota=round(opts["cpus"] * 100000))
