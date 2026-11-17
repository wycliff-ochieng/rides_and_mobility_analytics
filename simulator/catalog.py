"""Realistic fleet and name pools.

The make mix matters analytically: Tesla/BMW are premium tier, Ford is comfort,
the rest are economy, so "does a Tesla earn more per trip than a Toyota?" is a
question with a real answer in the data.
"""

from __future__ import annotations

import random

#: (make, models, weight)
FLEET: tuple[tuple[str, tuple[str, ...], float], ...] = (
    ("Toyota", ("Corolla", "Camry", "RAV4", "Prius"), 0.22),
    ("Honda", ("Civic", "Accord", "CR-V"), 0.16),
    ("Nissan", ("Altima", "Sentra", "Rogue"), 0.12),
    ("Chevrolet", ("Malibu", "Equinox", "Cruze"), 0.13),
    ("Ford", ("Explorer", "Escape", "Fusion"), 0.12),
    ("Hyundai", ("Elantra", "Sonata", "Tucson"), 0.11),
    ("Tesla", ("Model 3", "Model Y"), 0.08),
    ("BMW", ("3 Series", "5 Series"), 0.06),
)

COLORS = ("White", "Black", "Silver", "Gray", "Blue", "Red", "Green", "Beige")

PLATE_LETTERS = "ABCDEFGHJKLMNPRSTUVWXYZ"

FIRST_NAMES = (
    "James", "Maria", "Wei", "Aisha", "Carlos", "Priya", "Noah", "Fatima", "Liam", "Sofia",
    "Ethan", "Amara", "Lucas", "Nina", "Omar", "Grace", "Diego", "Yuki", "Hassan", "Elena",
    "Marcus", "Zara", "Andre", "Leila", "Kwame", "Hana", "Pablo", "Ingrid", "Tariq", "Mei",
    "Samuel", "Rosa", "Ivan", "Nadia", "Felix", "Chiara", "Jamal", "Anya", "Victor", "Imani",
)

LAST_NAMES = (
    "Smith", "Johnson", "Williams", "Brown", "Jones", "Garcia", "Miller", "Davis", "Rodriguez",
    "Martinez", "Hernandez", "Lopez", "Gonzalez", "Wilson", "Anderson", "Thomas", "Taylor",
    "Moore", "Jackson", "Martin", "Lee", "Perez", "Thompson", "White", "Harris", "Sanchez",
    "Clark", "Ramirez", "Lewis", "Robinson", "Walker", "Young", "Allen", "King", "Wright",
    "Scott", "Torres", "Nguyen", "Hill", "Flores", "Green", "Adams", "Nelson", "Baker",
    "Hall", "Rivera", "Campbell", "Mitchell", "Carter", "Roberts",
)


def person_name(rng: random.Random) -> str:
    return f"{rng.choice(FIRST_NAMES)} {rng.choice(LAST_NAMES)}"


def pick_vehicle(rng: random.Random) -> tuple[str, str]:
    makes = [entry[0] for entry in FLEET]
    weights = [entry[2] for entry in FLEET]
    make = rng.choices(makes, weights=weights, k=1)[0]
    models = next(entry[1] for entry in FLEET if entry[0] == make)
    return make, rng.choice(models)


def license_plate(rng: random.Random) -> str:
    digits = f"{rng.randint(1000, 9999)}"
    letters = "".join(rng.choice(PLATE_LETTERS) for _ in range(3))
    return f"{letters}{digits}"


def vehicle_year(rng: random.Random) -> int:
    # Older cars are common in ride-share fleets.
    return rng.choices(
        population=[rng.randint(2012, 2018), rng.randint(2019, 2026)],
        weights=[0.45, 0.55],
        k=1,
    )[0]
