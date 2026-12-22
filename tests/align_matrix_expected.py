"""What the planner writes for each real-drift case of the matrix, run by run: (reference, rate written per lane in ppm, plan method per lane, flags).

Flags: L left in place, N latency steps not corrected, S reference set aside, D clock drift not corrected. Checked by hand against the ppm each fixture slows its lane by.
"""

from __future__ import annotations

EXPECTED = {
    "r1_+250ppm_steps-host_3tracks": [
        ("audra", (), (("au", "reference"), ("ca", "gaps"), ("la", "gaps")), "L"),
        ("audra", (), (("au", "reference"), ("ca", "gaps"), ("la", "gaps")), "L"),
        ("audra", (), (("au", "reference"), ("ca", "gaps"), ("la", "gaps")), "L"),
        ("audra", (), (("au", "reference"), ("ca", "gaps"), ("la", "gaps")), "L"),
    ],
    "r1_+250ppm_steps-lane_2tracks": [
        ("audra", (), (("au", "reference"), ("ca", "gaps")), "L"),
        ("audra", (), (("au", "reference"), ("ca", "gaps")), "L"),
        ("audra", (), (("au", "reference"), ("ca", "gaps")), "L"),
        ("audra", (), (("au", "reference"), ("ca", "gaps")), "L"),
    ],
    "r1_+250ppm_steps-lane_3tracks": [
        ("lana", (), (("la", "reference"), ("au", "gaps"), ("ca", "bleed_lag")), "L"),
        ("lana", (), (("la", "reference"), ("au", "gaps"), ("ca", "bleed_lag")), "LD"),
        ("lana", (), (("la", "reference"), ("au", "gaps"), ("ca", "bleed_lag")), "LD"),
        ("lana", (), (("la", "reference"), ("au", "gaps"), ("ca", "bleed_lag")), "LD"),
    ],
    "r1_+250ppm_steps-none_2tracks": [
        ("audra", (("caleb", 250),), (("au", "reference"), ("ca", "bleed_lag")), ""),
        ("audra", (("caleb", 250),), (("au", "reference"), ("ca", "bleed_lag")), ""),
        ("audra", (("caleb", 250),), (("au", "reference"), ("ca", "bleed_lag")), ""),
        ("audra", (("caleb", 250),), (("au", "reference"), ("ca", "bleed_lag")), ""),
    ],
    "r1_+250ppm_steps-none_3tracks": [
        (
            "lana",
            (("audra", -250),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
        (
            "lana",
            (("audra", -250),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
        (
            "lana",
            (("audra", -250),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
        (
            "lana",
            (("audra", -250),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
    ],
    "r1_+250ppm_steps-ref_3tracks": [
        ("audra", (), (("au", "reference"), ("ca", "gaps"), ("la", "gaps")), "L"),
        ("audra", (), (("au", "reference"), ("ca", "gaps"), ("la", "gaps")), "L"),
        ("audra", (), (("au", "reference"), ("ca", "gaps"), ("la", "gaps")), "L"),
        ("audra", (), (("au", "reference"), ("ca", "gaps"), ("la", "gaps")), "L"),
    ],
    "r1_-250ppm_steps-host_3tracks": [
        ("audra", (), (("au", "reference"), ("ca", "gaps"), ("la", "gaps")), "D"),
        ("audra", (), (("au", "reference"), ("ca", "gaps"), ("la", "gaps")), "D"),
        ("audra", (), (("au", "reference"), ("ca", "gaps"), ("la", "gaps")), "D"),
        ("audra", (), (("au", "reference"), ("ca", "gaps"), ("la", "gaps")), "D"),
    ],
    "r1_-250ppm_steps-lane_2tracks": [
        ("audra", (), (("au", "reference"), ("ca", "gaps")), "L"),
        ("audra", (), (("au", "reference"), ("ca", "gaps")), "L"),
        ("audra", (), (("au", "reference"), ("ca", "gaps")), "L"),
        ("audra", (), (("au", "reference"), ("ca", "gaps")), "L"),
    ],
    "r1_-250ppm_steps-lane_3tracks": [
        ("lana", (), (("la", "reference"), ("au", "gaps"), ("ca", "bleed_lag")), "D"),
        ("lana", (), (("la", "reference"), ("au", "gaps"), ("ca", "bleed_lag")), "D"),
        ("lana", (), (("la", "reference"), ("au", "gaps"), ("ca", "bleed_lag")), "D"),
        ("lana", (), (("la", "reference"), ("au", "gaps"), ("ca", "bleed_lag")), "D"),
    ],
    "r1_-250ppm_steps-none_2tracks": [
        ("audra", (("caleb", -250),), (("au", "reference"), ("ca", "bleed_lag")), ""),
        ("audra", (("caleb", -250),), (("au", "reference"), ("ca", "bleed_lag")), ""),
        ("audra", (("caleb", -250),), (("au", "reference"), ("ca", "bleed_lag")), ""),
        ("audra", (("caleb", -250),), (("au", "reference"), ("ca", "bleed_lag")), ""),
    ],
    "r1_-250ppm_steps-none_3tracks": [
        (
            "lana",
            (("audra", 250),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
        (
            "lana",
            (("audra", 250),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
        (
            "lana",
            (("audra", 250),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
        (
            "lana",
            (("audra", 250),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
    ],
    "r1_-250ppm_steps-ref_3tracks": [
        ("audra", (), (("au", "reference"), ("ca", "gaps"), ("la", "gaps")), "D"),
        ("audra", (), (("au", "reference"), ("ca", "gaps"), ("la", "gaps")), "D"),
        ("audra", (), (("au", "reference"), ("ca", "gaps"), ("la", "gaps")), "D"),
        ("audra", (), (("au", "reference"), ("ca", "gaps"), ("la", "gaps")), "D"),
    ],
    "r2_+80ppm_steps-host_3tracks": [
        ("audra", (), (("au", "reference"), ("ca", "bleed_lag"), ("la", "bleed_lag")), "D"),
        (
            "audra",
            (("caleb", 83), ("lana", 83)),
            (("au", "reference"), ("ca", "bleed_lag"), ("la", "bleed_lag")),
            "",
        ),
        (
            "audra",
            (("caleb", 83), ("lana", 83)),
            (("au", "reference"), ("ca", "bleed_lag"), ("la", "bleed_lag")),
            "",
        ),
        (
            "audra",
            (("caleb", 83), ("lana", 83)),
            (("au", "reference"), ("ca", "bleed_lag"), ("la", "bleed_lag")),
            "",
        ),
    ],
    "r2_+80ppm_steps-lane_3tracks": [
        ("lana", (), (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")), ""),
        ("lana", (), (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")), ""),
        ("lana", (), (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")), ""),
        ("lana", (), (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")), ""),
    ],
    "r2_+80ppm_steps-none_3tracks": [
        (
            "lana",
            (("audra", -83),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
        (
            "lana",
            (("audra", -83),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
        (
            "lana",
            (("audra", -83),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
        (
            "lana",
            (("audra", -83),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
    ],
    "r2_+80ppm_steps-ref_3tracks": [
        ("audra", (), (("au", "reference"), ("ca", "bleed_lag"), ("la", "bleed_lag")), "D"),
        (
            "audra",
            (("caleb", 83), ("lana", 83)),
            (("au", "reference"), ("ca", "bleed_lag"), ("la", "bleed_lag")),
            "",
        ),
        (
            "audra",
            (("caleb", 83), ("lana", 83)),
            (("au", "reference"), ("ca", "bleed_lag"), ("la", "bleed_lag")),
            "",
        ),
        (
            "audra",
            (("caleb", 83), ("lana", 83)),
            (("au", "reference"), ("ca", "bleed_lag"), ("la", "bleed_lag")),
            "",
        ),
    ],
    "r2_-80ppm_steps-host_3tracks": [
        (
            "audra",
            (("caleb", -72), ("lana", -72)),
            (("au", "reference"), ("ca", "bleed_lag"), ("la", "bleed_lag")),
            "",
        ),
        (
            "audra",
            (("caleb", -72), ("lana", -72)),
            (("au", "reference"), ("ca", "gaps"), ("la", "gaps")),
            "L",
        ),
        (
            "audra",
            (("caleb", -72), ("lana", -72)),
            (("au", "reference"), ("ca", "gaps"), ("la", "gaps")),
            "L",
        ),
        (
            "audra",
            (("caleb", -72), ("lana", -72)),
            (("au", "reference"), ("ca", "gaps"), ("la", "gaps")),
            "L",
        ),
    ],
    "r2_-80ppm_steps-lane_3tracks": [
        (
            "lana",
            (("audra", 72),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
        (
            "lana",
            (("audra", 72),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
        (
            "lana",
            (("audra", 72),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
        (
            "lana",
            (("audra", 72),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
    ],
    "r2_-80ppm_steps-none_3tracks": [
        (
            "lana",
            (("audra", 83),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
        (
            "lana",
            (("audra", 83),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
        (
            "lana",
            (("audra", 83),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
        (
            "lana",
            (("audra", 83),),
            (("la", "reference"), ("au", "bleed_lag"), ("ca", "bleed_lag")),
            "",
        ),
    ],
    "r2_-80ppm_steps-ref_3tracks": [
        (
            "audra",
            (("caleb", -72), ("lana", -72)),
            (("au", "reference"), ("ca", "bleed_lag"), ("la", "bleed_lag")),
            "",
        ),
        (
            "audra",
            (("caleb", -72), ("lana", -72)),
            (("au", "reference"), ("ca", "gaps"), ("la", "gaps")),
            "L",
        ),
        (
            "audra",
            (("caleb", -72), ("lana", -72)),
            (("au", "reference"), ("ca", "gaps"), ("la", "gaps")),
            "L",
        ),
        (
            "audra",
            (("caleb", -72), ("lana", -72)),
            (("au", "reference"), ("ca", "gaps"), ("la", "gaps")),
            "L",
        ),
    ],
}
