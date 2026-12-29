"""Demo user population shared by the Lakeside Mutual load generators.

Keep load-generator/browser/demo_users.py and load-generator/locust/demo_users.py identical (CI checks this).

* CUSTOMERS: the 50 customers the backends seed from mock_users_small.csv (customer-self-service-backend) and
  mock_customers_small.csv (customer-core). Upstream demo data: fake people, example.com addresses.
* AGENTS / UNDERWRITERS: the staff rosters of the agent console (customer-management-frontend/src/staff.js) and
  the underwriting console (policy-management-frontend/src/staff.js). Those consoles have a password-less
  "sign in as" page.

Users are picked with a Zipf-like skew over a fixed, seeded ranking, so a few people come back many times a day
and most come back now and then. That gives Dynatrace a stable population of returning users over days.

Environment:
  DEMO_USERS        how many seeded customers to use (1-50, default 50)
  DEMO_USER_SKEW    Zipf exponent; 0 = uniform, higher = more concentrated on the top users (default 0.8)
  DEMO_USER_SEED    seed for the ranking, so the same people stay the "power users" across restarts (default 7)
  DEMO_USER_EMAIL / DEMO_USER_PASSWORD   pin every customer session to this one login instead
"""
from __future__ import annotations

import os
import random
from typing import Generic, List, NamedTuple, Optional, Sequence, TypeVar


def _env(name: str, default: str) -> str:
    value = os.getenv(name)
    return value if value not in (None, "") else default


class Customer(NamedTuple):
    customer_id: str
    email: str
    password: str
    first_name: str
    last_name: str


class Staff(NamedTuple):
    email: str
    name: str


# id, email, password, first name, last name (same order as mock_users_small.csv)
_CUSTOMER_ROWS = [
    ("rgpp0wkpec", "admin@example.com", "1password", "Max", "Mustermann"),
    ("ce4btlyluu", "rdavenhall0@example.com", "XNEZSl9LkM", "Robbie", "Davenhall"),
    ("ctkdzorjl0", "rpiletic1@example.com", "Qpk7IfAzx", "Rahel", "Piletic"),
    ("5xvivyzxvc", "cmanske2@example.com", "kov2eu", "Cullin", "Manske"),
    ("btpchn7eg8", "ccashmore3@example.com", "r7YWaL", "Carmen", "Cashmore"),
    ("k40m01nlni", "rgornar4@example.com", "d9DGIuUTb5j", "Royce", "Gornar"),
    ("vkeravwpfq", "rkilmurry5@example.com", "4DGwvKEh3", "Reynold", "Kilmurry"),
    ("r7szqerl7c", "vhodgin6@example.com", "iOlR0kRC0", "Vale", "Hodgin"),
    ("zbej74yalh", "rrutt7@example.com", "irmK9i2DG", "Rhianna", "Rutt"),
    ("gktlipwhjr", "gsodeau8@example.com", "EPnvOQiX", "Gaspard", "Sodeau"),
    ("b4dp7e7yfw", "jbussey9@example.com", "VWAyk1Gshuo", "Jania", "Bussey"),
    ("bunlo9vk5f", "akinnetta@example.com", "P5bZtrbzxsm6", "Ado", "Kinnett"),
    ("bd91pwfepl", "bpiffordb@example.com", "9ycfo3", "Bel", "Pifford"),
    ("nuahvaipc3", "rsperrettc@example.com", "7edkJg4", "Rozella", "Sperrett"),
    ("hfu6bhntxy", "sbrynsd@example.com", "x5V5JF9ktkl", "Stefa", "Bryns"),
    ("x0e1jrsmqj", "mkeenee@example.com", "ORrjgbTfkr", "Mill", "Keene"),
    ("rebdga5wat", "efennyf@example.com", "cOCjLMg8", "Eddi", "Fenny"),
    ("qhfmvaz7xx", "lcouvertg@example.com", "H93dHja", "Lea", "Couvert"),
    ("mzdtrgboyc", "vlangdonh@example.com", "aXZ1eWGjriUR", "Vivienne", "Langdon"),
    ("xjsbarfmso", "mkeatoni@example.com", "ow4SEBu", "Monro", "Keaton"),
    ("2dumngurs1", "cmuinoj@example.com", "w0lkg9av0yfA", "Cly", "Muino"),
    ("t6a0byr0oq", "fivasechkok@example.com", "YPpypoKC", "Falito", "Ivasechko"),
    ("fmlpx3zwxh", "dcompfortl@example.com", "B92sN0", "Davita", "Compfort"),
    ("efo5xb5rkc", "hslopierm@example.com", "7gCJ9wTu", "Hildagard", "Slopier"),
    ("tfpi0irc7m", "gsatcheln@example.com", "g5P66I", "Gerta", "Satchel"),
    ("sritx4jiix", "lmcconwayo@example.com", "nCpRF0RMHk", "Lacey", "McConway"),
    ("xzwbqgap18", "dbroadwellp@example.com", "sn0RnZKz", "Delora", "Broadwell"),
    ("jdxwd9glrm", "ephetteplaceq@example.com", "CKRmEE", "Elsie", "Phetteplace"),
    ("zkmefluuqz", "rsturer@example.com", "gC7O4Sm", "Reg", "Sture"),
    ("z4ldskig8x", "rpostinss@example.com", "C6To9rqQTrOY", "Renato", "Postins"),
    ("qpa66qpilt", "ddalyt@example.com", "acILpuGYI", "Devlin", "Daly"),
    ("jr7oyiplwx", "wverekeru@example.com", "rx2bNT", "Woodie", "Vereker"),
    ("2m03a1fiqi", "mfenwickv@example.com", "zDWJXx", "Melba", "Fenwick"),
    ("livwwx9bls", "flevicountw@example.com", "TpZAFrV0b03F", "Fernande", "Levicount"),
    ("3xychxxox7", "gfleotex@example.com", "H0ZN7xBf", "Garry", "Fleote"),
    ("hbld0eil9g", "jsachery@example.com", "i0ARnNlG8", "Jamaal", "Sacher"),
    ("p3t4p1myih", "mhudlestonz@example.com", "LJJpyASfz1fH", "Marie-ann", "Hudleston"),
    ("en2fzxutxm", "dcordes10@example.com", "DckIwsi", "Dietrich", "Cordes"),
    ("vxhq4zzcqo", "cvezey11@example.com", "tSCRBixue", "Carny", "Vezey"),
    ("qphisks5pm", "emollitt12@example.com", "lmAq6IwHCZ", "Eugenius", "Mollitt"),
    ("o8bajlqbof", "fwaleran13@example.com", "dYpPLlsV", "Flinn", "Waleran"),
    ("f2m0v9b73c", "blangman14@example.com", "xoBtZHE2wTa", "Blondy", "Langman"),
    ("rvxsprzodg", "vestoile15@example.com", "xTJiiqJj", "Vallie", "Estoile"),
    ("esiztkv5au", "fstqueintain16@example.com", "jEChvLajl", "Ferrell", "St. Queintain"),
    ("wz7pfu2leo", "kdomanek17@example.com", "WflQFgPw0", "Kyla", "Domanek"),
    ("s9lfohy8dc", "cphillcock18@example.com", "Foo5qCNMVjdm", "Carry", "Phillcock"),
    ("xuwv92riwf", "fblaszczynski19@example.com", "Te3Gtyhn", "Fionna", "Blaszczynski"),
    ("vxg3yspurg", "sducker1a@example.com", "AmYfakwHzREY", "Siegfried", "Ducker"),
    ("hhcb3l66qy", "dizen1b@example.com", "hGurQHKK", "Dorree", "Izen"),
    ("um1jfdj4rn", "fmanlow1c@example.com", "p2fwwlcvBC", "Flore", "Manlow"),
]

AGENTS: List[Staff] = [
    Staff("hannah.keller@lakeside-mutual.example.com", "Hannah Keller"),
    Staff("marco.bianchi@lakeside-mutual.example.com", "Marco Bianchi"),
    Staff("priya.raman@lakeside-mutual.example.com", "Priya Raman"),
    Staff("jonas.weber@lakeside-mutual.example.com", "Jonas Weber"),
    Staff("grace.okafor@lakeside-mutual.example.com", "Grace Okafor"),
    Staff("luis.ortega@lakeside-mutual.example.com", "Luis Ortega"),
    Staff("emma.lindqvist@lakeside-mutual.example.com", "Emma Lindqvist"),
    Staff("daniel.novak@lakeside-mutual.example.com", "Daniel Novak"),
]

UNDERWRITERS: List[Staff] = [
    Staff("sofia.brandt@lakeside-mutual.example.com", "Sofia Brandt"),
    Staff("kenji.watanabe@lakeside-mutual.example.com", "Kenji Watanabe"),
    Staff("olivia.martin@lakeside-mutual.example.com", "Olivia Martin"),
    Staff("aaron.fischer@lakeside-mutual.example.com", "Aaron Fischer"),
    Staff("nadia.haddad@lakeside-mutual.example.com", "Nadia Haddad"),
]

DEMO_USERS = max(1, min(len(_CUSTOMER_ROWS), int(float(_env("DEMO_USERS", str(len(_CUSTOMER_ROWS)))))))
DEMO_USER_SKEW = max(0.0, float(_env("DEMO_USER_SKEW", "0.8")))
DEMO_USER_SEED = int(_env("DEMO_USER_SEED", "7"))
PINNED_EMAIL = os.getenv("DEMO_USER_EMAIL") or None
PINNED_PASSWORD = os.getenv("DEMO_USER_PASSWORD") or None

T = TypeVar("T")


class Population(Generic[T]):
    """Weighted picker: rank i (0-based, after a seeded shuffle) has weight 1 / (i + 1) ** skew."""

    def __init__(self, members: Sequence[T], skew: float = DEMO_USER_SKEW, seed: int = DEMO_USER_SEED) -> None:
        ranked = list(members)
        random.Random(seed).shuffle(ranked)
        self.members: List[T] = ranked
        self.weights = [1.0 / (i + 1) ** skew for i in range(len(ranked))]

    def pick(self, rng: Optional[random.Random] = None) -> T:
        return (rng or random).choices(self.members, weights=self.weights)[0]


def _customers() -> List[Customer]:
    if PINNED_EMAIL:
        return [Customer("", PINNED_EMAIL, PINNED_PASSWORD or "1password", "", "")]
    return [Customer(*row) for row in _CUSTOMER_ROWS[:DEMO_USERS]]


CUSTOMERS: Population[Customer] = Population(_customers())
AGENT_POPULATION: Population[Staff] = Population(AGENTS)
UNDERWRITER_POPULATION: Population[Staff] = Population(UNDERWRITERS)
