"""What the merge-base planner produced for each no-drift case of the matrix (three runs each)."""

from __future__ import annotations

DEVELOP = {
    "r1_+0ppm_steps-host_3tracks": [
        (
            "3 clips; all near identity (ref=audra); bleed lag drifting: "
            "caleb, lana (left in place)",
            (("audra", "reference", 0.0), ("caleb", "gaps", 0.0), ("lana", "gaps", 0.0)),
        ),
        (
            "3 clips; all near identity (ref=audra); bleed lag drifting: "
            "caleb, lana (left in place)",
            (("audra", "reference", 0.0), ("caleb", "gaps", 0.0), ("lana", "gaps", 0.0)),
        ),
        (
            "3 clips; all near identity (ref=audra); bleed lag drifting: "
            "caleb, lana (left in place)",
            (("audra", "reference", 0.0), ("caleb", "gaps", 0.0), ("lana", "gaps", 0.0)),
        ),
    ],
    "r1_+0ppm_steps-lane_2tracks": [
        (
            "2 clips; all near identity (ref=audra); bleed lag drifting: caleb (left in place)",
            (("audra", "reference", 0.0), ("caleb", "gaps", 0.0)),
        ),
        (
            "2 clips; all near identity (ref=audra); bleed lag drifting: caleb (left in place)",
            (("audra", "reference", 0.0), ("caleb", "gaps", 0.0)),
        ),
        (
            "2 clips; all near identity (ref=audra); bleed lag drifting: caleb (left in place)",
            (("audra", "reference", 0.0), ("caleb", "gaps", 0.0)),
        ),
    ],
    "r1_+0ppm_steps-lane_3tracks": [
        (
            "1 moved (caleb:/bleed_lag); ref=lana; bleed lag drifting: audra (left in place)",
            (("lana", "reference", 0.0), ("audra", "gaps", 0.0), ("caleb", "bleed_lag", 0.145)),
        ),
        (
            "1 moved (caleb:/bleed_lag); ref=lana; bleed lag drifting: audra (left in place)",
            (("lana", "reference", 0.0), ("audra", "gaps", 0.0), ("caleb", "bleed_lag", 0.145)),
        ),
        (
            "1 moved (caleb:/bleed_lag); ref=lana; bleed lag drifting: audra (left in place)",
            (("lana", "reference", 0.0), ("audra", "gaps", 0.0), ("caleb", "bleed_lag", 0.145)),
        ),
    ],
    "r1_+0ppm_steps-none_2tracks": [
        (
            "1 moved (caleb:/bleed_lag); ref=audra",
            (("audra", "reference", 0.0), ("caleb", "bleed_lag", 0.1)),
        ),
        (
            "1 moved (caleb:/bleed_lag); ref=audra",
            (("audra", "reference", 0.0), ("caleb", "bleed_lag", 0.1)),
        ),
        (
            "1 moved (caleb:/bleed_lag); ref=audra",
            (("audra", "reference", 0.0), ("caleb", "bleed_lag", 0.1)),
        ),
    ],
    "r1_+0ppm_steps-none_3tracks": [
        (
            "2 moved (audra:/bleed_lag, caleb:/bleed_lag); ref=lana",
            (
                ("lana", "reference", 0.0),
                ("audra", "bleed_lag", 0.045),
                ("caleb", "bleed_lag", 0.145),
            ),
        ),
        (
            "2 moved (audra:/bleed_lag, caleb:/bleed_lag); ref=lana",
            (
                ("lana", "reference", 0.0),
                ("audra", "bleed_lag", 0.045),
                ("caleb", "bleed_lag", 0.145),
            ),
        ),
        (
            "2 moved (audra:/bleed_lag, caleb:/bleed_lag); ref=lana",
            (
                ("lana", "reference", 0.0),
                ("audra", "bleed_lag", 0.045),
                ("caleb", "bleed_lag", 0.145),
            ),
        ),
    ],
    "r1_+0ppm_steps-ref_3tracks": [
        (
            "3 clips; all near identity (ref=audra); bleed lag drifting: "
            "caleb, lana (left in place)",
            (("audra", "reference", 0.0), ("caleb", "gaps", 0.0), ("lana", "gaps", 0.0)),
        ),
        (
            "3 clips; all near identity (ref=audra); bleed lag drifting: "
            "caleb, lana (left in place)",
            (("audra", "reference", 0.0), ("caleb", "gaps", 0.0), ("lana", "gaps", 0.0)),
        ),
        (
            "3 clips; all near identity (ref=audra); bleed lag drifting: "
            "caleb, lana (left in place)",
            (("audra", "reference", 0.0), ("caleb", "gaps", 0.0), ("lana", "gaps", 0.0)),
        ),
    ],
    "r1_+25ppm_steps-host_3tracks": [
        (
            "3 clips; all near identity (ref=audra); bleed lag "
            "drifting: caleb, lana (left in place)",
            (("audra", "reference", 0.0), ("caleb", "gaps", 0.0), ("lana", "gaps", 0.0)),
        ),
        (
            "3 clips; all near identity (ref=audra); bleed lag "
            "drifting: caleb, lana (left in place)",
            (("audra", "reference", 0.0), ("caleb", "gaps", 0.0), ("lana", "gaps", 0.0)),
        ),
        (
            "3 clips; all near identity (ref=audra); bleed lag "
            "drifting: caleb, lana (left in place)",
            (("audra", "reference", 0.0), ("caleb", "gaps", 0.0), ("lana", "gaps", 0.0)),
        ),
    ],
    "r1_+25ppm_steps-lane_3tracks": [
        (
            "1 moved (caleb:/bleed_lag); ref=lana; bleed lag drifting: audra (left in place)",
            (("lana", "reference", 0.0), ("audra", "gaps", 0.0), ("caleb", "bleed_lag", 0.145)),
        ),
        (
            "1 moved (caleb:/bleed_lag); ref=lana; bleed lag drifting: audra (left in place)",
            (("lana", "reference", 0.0), ("audra", "gaps", 0.0), ("caleb", "bleed_lag", 0.145)),
        ),
        (
            "1 moved (caleb:/bleed_lag); ref=lana; bleed lag drifting: audra (left in place)",
            (("lana", "reference", 0.0), ("audra", "gaps", 0.0), ("caleb", "bleed_lag", 0.145)),
        ),
    ],
    "r1_+25ppm_steps-none_3tracks": [
        (
            "2 moved (audra:/bleed_lag, caleb:/bleed_lag); ref=lana",
            (
                ("lana", "reference", 0.0),
                ("audra", "bleed_lag", 0.04),
                ("caleb", "bleed_lag", 0.145),
            ),
        ),
        (
            "2 moved (audra:/bleed_lag, caleb:/bleed_lag); ref=lana",
            (
                ("lana", "reference", 0.0),
                ("audra", "bleed_lag", 0.04),
                ("caleb", "bleed_lag", 0.145),
            ),
        ),
        (
            "2 moved (audra:/bleed_lag, caleb:/bleed_lag); ref=lana",
            (
                ("lana", "reference", 0.0),
                ("audra", "bleed_lag", 0.04),
                ("caleb", "bleed_lag", 0.145),
            ),
        ),
    ],
    "r1_+25ppm_steps-ref_3tracks": [
        (
            "3 clips; all near identity (ref=audra); bleed lag drifting: "
            "caleb, lana (left in place)",
            (("audra", "reference", 0.0), ("caleb", "gaps", 0.0), ("lana", "gaps", 0.0)),
        ),
        (
            "3 clips; all near identity (ref=audra); bleed lag drifting: "
            "caleb, lana (left in place)",
            (("audra", "reference", 0.0), ("caleb", "gaps", 0.0), ("lana", "gaps", 0.0)),
        ),
        (
            "3 clips; all near identity (ref=audra); bleed lag drifting: "
            "caleb, lana (left in place)",
            (("audra", "reference", 0.0), ("caleb", "gaps", 0.0), ("lana", "gaps", 0.0)),
        ),
    ],
    "r2_+0ppm_steps-host_3tracks": [
        (
            "2 moved (caleb:/bleed_lag, lana:/bleed_lag); ref=audra",
            (
                ("audra", "reference", 0.0),
                ("caleb", "bleed_lag", 0.3),
                ("lana", "bleed_lag", 0.155),
            ),
        ),
        (
            "2 moved (caleb:/bleed_lag, lana:/bleed_lag); ref=audra",
            (
                ("audra", "reference", 0.0),
                ("caleb", "bleed_lag", 0.3),
                ("lana", "bleed_lag", 0.155),
            ),
        ),
        (
            "2 moved (caleb:/bleed_lag, lana:/bleed_lag); ref=audra",
            (
                ("audra", "reference", 0.0),
                ("caleb", "bleed_lag", 0.3),
                ("lana", "bleed_lag", 0.155),
            ),
        ),
    ],
    "r2_+0ppm_steps-lane_3tracks": [
        (
            "2 moved (audra:/bleed_lag, caleb:/bleed_lag); ref=lana; "
            "audra: bleed lag steps at 23 silences (155-250 ms; step "
            "cost 0.5 nats)",
            (
                ("lana", "reference", 0.0),
                ("audra", "bleed_lag", -0.155),
                ("caleb", "bleed_lag", 0.145),
            ),
        ),
        (
            "1 moved (caleb:/bleed_lag); ref=lana; bleed lag drifting: audra (left in place)",
            (("lana", "reference", 0.0), ("audra", "gaps", 0.0), ("caleb", "bleed_lag", 0.145)),
        ),
        (
            "1 moved (caleb:/bleed_lag); ref=lana; bleed lag drifting: audra (left in place)",
            (("lana", "reference", 0.0), ("audra", "gaps", 0.0), ("caleb", "bleed_lag", 0.145)),
        ),
    ],
    "r2_+0ppm_steps-none_3tracks": [
        (
            "2 moved (audra:/bleed_lag, caleb:/bleed_lag); ref=lana",
            (
                ("lana", "reference", 0.0),
                ("audra", "bleed_lag", 0.045),
                ("caleb", "bleed_lag", 0.145),
            ),
        ),
        (
            "2 moved (audra:/bleed_lag, caleb:/bleed_lag); ref=lana",
            (
                ("lana", "reference", 0.0),
                ("audra", "bleed_lag", 0.045),
                ("caleb", "bleed_lag", 0.145),
            ),
        ),
        (
            "2 moved (audra:/bleed_lag, caleb:/bleed_lag); ref=lana",
            (
                ("lana", "reference", 0.0),
                ("audra", "bleed_lag", 0.045),
                ("caleb", "bleed_lag", 0.145),
            ),
        ),
    ],
    "r2_+0ppm_steps-ref_3tracks": [
        (
            "2 moved (caleb:/bleed_lag, lana:/bleed_lag); ref=audra",
            (
                ("audra", "reference", 0.0),
                ("caleb", "bleed_lag", 0.3),
                ("lana", "bleed_lag", 0.155),
            ),
        ),
        (
            "2 moved (caleb:/bleed_lag, lana:/bleed_lag); ref=audra",
            (
                ("audra", "reference", 0.0),
                ("caleb", "bleed_lag", 0.3),
                ("lana", "bleed_lag", 0.155),
            ),
        ),
        (
            "2 moved (caleb:/bleed_lag, lana:/bleed_lag); ref=audra",
            (
                ("audra", "reference", 0.0),
                ("caleb", "bleed_lag", 0.3),
                ("lana", "bleed_lag", 0.155),
            ),
        ),
    ],
    "r5_+25ppm_steps-lane_3tracks": [
        (
            "3 clips; all near identity (ref=lana); bleed lag pairs "
            "conflict: caleb, audra (left in place)",
            (("lana", "reference", 0.0), ("audra", "gaps", 0.0), ("caleb", "gaps", 0.0)),
        ),
        (
            "3 clips; all near identity (ref=lana); bleed lag pairs "
            "conflict: caleb, audra (left in place)",
            (("lana", "reference", 0.0), ("audra", "gaps", 0.0), ("caleb", "gaps", 0.0)),
        ),
        (
            "3 clips; all near identity (ref=lana); bleed lag pairs "
            "conflict: caleb, audra (left in place)",
            (("lana", "reference", 0.0), ("audra", "gaps", 0.0), ("caleb", "gaps", 0.0)),
        ),
    ],
    "r5_+30ppm_steps-lane_3tracks": [
        (
            "2 moved (audra:/bleed_lag, caleb:/bleed_lag); ref=lana; "
            "audra: bleed lag steps at 19 silences (-110--10 ms; step "
            "cost 1 nats)",
            (
                ("lana", "reference", 0.0),
                ("audra", "bleed_lag", 0.045),
                ("caleb", "bleed_lag", 0.147),
            ),
        )
    ],
    "r5_+35ppm_steps-lane_3tracks": [
        (
            "3 clips; all near identity (ref=lana); bleed lag pairs "
            "conflict: caleb, audra (left in place)",
            (("lana", "reference", 0.0), ("audra", "gaps", 0.0), ("caleb", "gaps", 0.0)),
        ),
        (
            "3 clips; all near identity (ref=lana); bleed lag pairs "
            "conflict: caleb, audra (left in place)",
            (("lana", "reference", 0.0), ("audra", "gaps", 0.0), ("caleb", "gaps", 0.0)),
        ),
        (
            "3 clips; all near identity (ref=lana); bleed lag pairs "
            "conflict: caleb, audra (left in place)",
            (("lana", "reference", 0.0), ("audra", "gaps", 0.0), ("caleb", "gaps", 0.0)),
        ),
    ],
}
