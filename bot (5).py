from __future__ import annotations

# >>> BOT TOKENNI SHU YERGA YOZING <<<
USE_GIF = False  # True qilsangiz salyut GIF yaratiladi (ko'proq xotira)
TOKEN = "9132740799:AAHZFnG4ymxn13AUy_KGyXWKOZhIFeBrt2A"

import sys as _sys
texts = kb = _sys.modules[__name__]  # birlashtirilgan fayl: texts.X va kb.X shu modulning o'zi

# ==================== config ====================
"""Bot konfiguratsiyasi (.env yoki muhit o'zgaruvchilaridan)."""

import os
from dataclasses import dataclass, field

try:  # python-dotenv ixtiyoriy
    from dotenv import load_dotenv

    load_dotenv()
except ImportError:  # pragma: no cover
    pass

# Ballar va test hajmi qat'iy belgilangan — server tomonda o'zgarmas qoidalar.
POINTS_PER_CORRECT = 10
POINTS_PER_WRONG = 0
QUESTIONS_PER_TEST = 30
MIN_TEST_QUESTIONS = 10  # mavzuda savol kam bo'lsa ham, kamida shuncha bo'lsa test boshlanadi
OPTION_LETTERS = "ABCDEF"

# Telegram Bot API "message effect" — 🎉 (faqat shaxsiy chatlarda ishlaydi)
DEFAULT_PARTY_EFFECT_ID = "5046509860389126442"


def _csv(value: str | None) -> list[str]:
    return [v.strip() for v in (value or "").split(",") if v.strip()]


@dataclass
class Config:
    bot_token: str = ""
    db_path: str = "data/navigator.db"
    admin_ids: set[int] = field(default_factory=set)
    sticker_set: str = ""
    sticker_ids: list[str] = field(default_factory=list)
    gif_sources: list[str] = field(default_factory=list)
    effect_id: str | None = DEFAULT_PARTY_EFFECT_ID

    @classmethod
    def from_env(cls) -> "Config":
        effect = os.getenv("CELEBRATION_EFFECT_ID", DEFAULT_PARTY_EFFECT_ID).strip()
        return cls(
            bot_token=os.getenv("BOT_TOKEN", "").strip(),
            db_path=os.getenv("DB_PATH", "data/navigator.db").strip(),
            admin_ids={int(x) for x in _csv(os.getenv("ADMIN_IDS")) if x.lstrip("-").isdigit()},
            sticker_set=os.getenv("CELEBRATION_STICKER_SET", "").strip(),
            sticker_ids=_csv(os.getenv("CELEBRATION_STICKERS")),
            gif_sources=_csv(os.getenv("CELEBRATION_GIFS")),
            effect_id=None if effect in ("", "0") else effect,
        )

# ==================== db ====================
"""SQLite ma'lumotlar bazasi: sxema, ulanish va umumiy yordamchilar.

Barcha holat (ballar, testlar, javoblar, xatolar) bazada saqlanadi, shuning
uchun bot qayta ishga tushganda hech narsa yo'qolmaydi.
"""

import hashlib
import json
import sqlite3
import threading
import time
from contextlib import contextmanager
from pathlib import Path
from typing import Iterator, Sequence

SCHEMA = """
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS users (
    id              INTEGER PRIMARY KEY,          -- Telegram user id
    first_name      TEXT,
    username        TEXT,
    total_score     INTEGER NOT NULL DEFAULT 0,   -- umumiy ball (profil)
    total_correct   INTEGER NOT NULL DEFAULT 0,
    total_answered  INTEGER NOT NULL DEFAULT 0,
    created_at      INTEGER NOT NULL,
    updated_at      INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS subjects (
    id      INTEGER PRIMARY KEY AUTOINCREMENT,
    name    TEXT NOT NULL UNIQUE,
    emoji   TEXT NOT NULL DEFAULT '📘',
    sort    INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS topics (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    subject_id  INTEGER NOT NULL REFERENCES subjects(id) ON DELETE CASCADE,
    name        TEXT NOT NULL,
    generator   TEXT,                             -- avtomatik savol generatori kaliti
    sort        INTEGER NOT NULL DEFAULT 0,
    UNIQUE (subject_id, name)
);

CREATE TABLE IF NOT EXISTS questions (
    id             INTEGER PRIMARY KEY AUTOINCREMENT,  -- yagona savol ID
    subject_id     INTEGER NOT NULL REFERENCES subjects(id),
    topic_id       INTEGER NOT NULL REFERENCES topics(id),
    level          INTEGER NOT NULL CHECK (level IN (1, 2, 3)),
    text           TEXT NOT NULL,
    options        TEXT NOT NULL,                      -- JSON ro'yxat
    correct_index  INTEGER NOT NULL,
    explanation    TEXT NOT NULL DEFAULT '',
    content_hash   TEXT NOT NULL UNIQUE,               -- dublikatlarga qarshi
    source         TEXT NOT NULL DEFAULT 'seed',
    created_at     INTEGER NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_questions_topic_level ON questions (topic_id, level);
CREATE INDEX IF NOT EXISTS idx_questions_subject_level ON questions (subject_id, level);

CREATE TABLE IF NOT EXISTS tests (
    id               INTEGER PRIMARY KEY AUTOINCREMENT,
    user_id          INTEGER NOT NULL REFERENCES users(id),
    kind             TEXT NOT NULL DEFAULT 'normal' CHECK (kind IN ('normal', 'mistakes')),
    subject_id       INTEGER REFERENCES subjects(id),
    topic_id         INTEGER REFERENCES topics(id),   -- NULL = aralash
    level            INTEGER,
    total_questions  INTEGER NOT NULL,
    status           TEXT NOT NULL DEFAULT 'active' CHECK (status IN ('active', 'finished', 'abandoned')),
    score            INTEGER NOT NULL DEFAULT 0,
    correct_count    INTEGER NOT NULL DEFAULT 0,
    wrong_count      INTEGER NOT NULL DEFAULT 0,
    started_at       INTEGER NOT NULL,
    finished_at      INTEGER
);
CREATE INDEX IF NOT EXISTS idx_tests_user ON tests (user_id, started_at);
-- Har bir foydalanuvchida bir vaqtda faqat bitta faol test
CREATE UNIQUE INDEX IF NOT EXISTS idx_tests_one_active ON tests (user_id) WHERE status = 'active';

CREATE TABLE IF NOT EXISTS test_questions (
    test_id       INTEGER NOT NULL REFERENCES tests(id) ON DELETE CASCADE,
    position      INTEGER NOT NULL,                -- 1..N
    question_id   INTEGER NOT NULL REFERENCES questions(id),
    option_order  TEXT NOT NULL,                   -- JSON: ko'rsatilgan tartib -> asl indeks
    chosen_index  INTEGER,                         -- asl indeks; NULL = javob berilmagan
    is_correct    INTEGER,
    points        INTEGER NOT NULL DEFAULT 0,
    answered_at   INTEGER,
    PRIMARY KEY (test_id, position),
    UNIQUE (test_id, question_id)                  -- bir test ichida savol takrorlanmaydi
);
CREATE INDEX IF NOT EXISTS idx_tq_question ON test_questions (question_id);

CREATE TABLE IF NOT EXISTS mistakes (
    user_id        INTEGER NOT NULL REFERENCES users(id),
    question_id    INTEGER NOT NULL REFERENCES questions(id),
    wrong_count    INTEGER NOT NULL DEFAULT 1,
    last_wrong_at  INTEGER NOT NULL,
    resolved_at    INTEGER,                        -- NULL = hali ishlanmagan
    PRIMARY KEY (user_id, question_id)
);

CREATE TABLE IF NOT EXISTS kv (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);
"""


def now() -> int:
    return int(time.time())


def content_hash(subject: str, topic: str, level: int, text: str) -> str:
    norm = " ".join(text.lower().split())
    raw = f"{subject.strip().lower()}|{topic.strip().lower()}|{level}|{norm}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


class Database:
    """Yupqa sqlite3 o'rami. Yozuv tranzaksiyalari qulf bilan ketma-ket bajariladi."""

    def __init__(self, path: str | Path):
        self.path = str(path)
        if self.path != ":memory:":
            try:
                Path(self.path).parent.mkdir(parents=True, exist_ok=True)
                _t = Path(self.path).parent / ".w"
                _t.write_text("1")
                _t.unlink()
            except OSError:
                import tempfile
                self.path = str(Path(tempfile.gettempdir()) / "navigator.db")
                print("DB papkasi yozilmaydi, vaqtinchalik joy ishlatildi:", self.path, flush=True)
        self.conn = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode = WAL")
        self.conn.execute("PRAGMA synchronous = NORMAL")
        self.conn.execute("PRAGMA foreign_keys = ON")
        self.conn.executescript(SCHEMA)
        self._lock = threading.RLock()

    def close(self) -> None:
        self.conn.close()

    @contextmanager
    def tx(self) -> Iterator[sqlite3.Connection]:
        """Atomar tranzaksiya (BEGIN IMMEDIATE) — ballarni hisoblash shu ichida."""
        with self._lock:
            self.conn.execute("BEGIN IMMEDIATE")
            try:
                yield self.conn
            except BaseException:
                self.conn.execute("ROLLBACK")
                raise
            else:
                self.conn.execute("COMMIT")

    def one(self, sql: str, params: Sequence = ()) -> sqlite3.Row | None:
        with self._lock:
            return self.conn.execute(sql, params).fetchone()

    def all(self, sql: str, params: Sequence = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self.conn.execute(sql, params).fetchall()

    def execute(self, sql: str, params: Sequence = ()) -> sqlite3.Cursor:
        with self._lock:
            return self.conn.execute(sql, params)

    # --- kv (masalan, yuklangan GIF file_id keshi) ---
    def kv_get(self, key: str) -> str | None:
        row = self.one("SELECT value FROM kv WHERE key = ?", (key,))
        return row["value"] if row else None

    def kv_set(self, key: str, value: str) -> None:
        self.execute(
            "INSERT INTO kv (key, value) VALUES (?, ?) ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def kv_delete(self, key: str) -> None:
        self.execute("DELETE FROM kv WHERE key = ?", (key,))

    # --- katalog ---
    def ensure_subject(self, name: str, emoji: str = "📘", sort: int = 0) -> int:
        self.execute(
            "INSERT INTO subjects (name, emoji, sort) VALUES (?, ?, ?) "
            "ON CONFLICT(name) DO UPDATE SET emoji = excluded.emoji",
            (name, emoji, sort),
        )
        return self.one("SELECT id FROM subjects WHERE name = ?", (name,))["id"]

    def ensure_topic(self, subject_id: int, name: str, generator: str | None = None, sort: int = 0) -> int:
        self.execute(
            "INSERT INTO topics (subject_id, name, generator, sort) VALUES (?, ?, ?, ?) "
            "ON CONFLICT(subject_id, name) DO UPDATE SET generator = COALESCE(excluded.generator, topics.generator)",
            (subject_id, name, generator, sort),
        )
        return self.one("SELECT id FROM topics WHERE subject_id = ? AND name = ?", (subject_id, name))["id"]

    def insert_question(
        self,
        subject_id: int,
        topic_id: int,
        level: int,
        text: str,
        options: list[str],
        correct_index: int,
        explanation: str = "",
        source: str = "seed",
    ) -> int | None:
        """Savol qo'shadi. Dublikat bo'lsa None qaytaradi (savollar takrorlanmaydi)."""
        if level not in (1, 2, 3):
            raise ValueError("level 1, 2 yoki 3 bo'lishi kerak")
        if len(options) < 2 or len(set(o.strip().lower() for o in options)) != len(options):
            raise ValueError("Kamida 2 ta, o'zaro farqli javob varianti kerak")
        if not 0 <= correct_index < len(options):
            raise ValueError("To'g'ri javob indeksi noto'g'ri")
        names = self.one(
            "SELECT s.name AS s, t.name AS t FROM topics t JOIN subjects s ON s.id = t.subject_id "
            "WHERE t.id = ? AND s.id = ?",
            (topic_id, subject_id),
        )
        if names is None:
            raise ValueError("Fan yoki mavzu topilmadi")
        h = content_hash(names["s"], names["t"], level, text)
        cur = self.execute(
            "INSERT OR IGNORE INTO questions (subject_id, topic_id, level, text, options, correct_index, "
            "explanation, content_hash, source, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (subject_id, topic_id, level, text, json.dumps(options, ensure_ascii=False), correct_index,
             explanation, h, source, now()),
        )
        return cur.lastrowid if cur.rowcount else None

# ==================== generators ====================
"""Savol generatorlari.

* "Cheksiz" generatorlar (matematika) har chaqiruvda yangi savol yaratadi —
  baza yetishmasa, bot foydalanuvchi so'rovi bilan yangi savollar qo'sha oladi.
* "Cheklangan" generatorlar (poytaxtlar, lug'at, fe'llar) ro'yxatdagi barcha
  savollarni bir marta qaytaradi.
"""

import random
from dataclasses import dataclass
from typing import Callable, Iterable


@dataclass(frozen=True)
class Draft:
    text: str
    options: list[str]
    correct_index: int
    explanation: str


def fmt(n: int | float) -> str:
    """12345 -> '12 345' (o'zbekcha raqam yozuvi)."""
    if isinstance(n, float) and not n.is_integer():
        return f"{n:.2f}".rstrip("0").rstrip(".").replace(".", ",")
    return f"{int(n):,}".replace(",", " ")


def build_options(correct: str, distractors: Iterable[str], rng: random.Random, n: int = 4) -> tuple[list[str], int] | None:
    seen = {correct.strip().lower()}
    picked: list[str] = []
    for d in distractors:
        key = d.strip().lower()
        if key and key not in seen:
            seen.add(key)
            picked.append(d)
        if len(picked) == n - 1:
            break
    if len(picked) < n - 1:
        return None
    idx = rng.randrange(n)
    picked.insert(idx, correct)
    return picked, idx


def numeric_distractors(correct: int, rng: random.Random, allow_negative: bool = False,
                        extra: Iterable[int] = ()) -> list[str]:
    # Qadam son "yumaloqligiga" moslanadi: 14 000 uchun ±1 000, 85 uchun ±1.
    step = 1
    while correct and correct % (step * 10) == 0 and step * 10 <= abs(correct) // 10:
        step *= 10
    deltas = [1, -1, 2, -2, 10, -10, 5, -5, 3, -3]
    rng.shuffle(deltas)
    cands = [*extra] + [correct + d * step for d in deltas]
    s = str(abs(correct))
    if len(s) >= 2 and s[-1] != s[-2] and s[-1] != "0":  # raqamlarni almashtirish — tipik xato
        swapped = int(s[:-2] + s[-1] + s[-2]) * (1 if correct >= 0 else -1)
        cands.insert(len(extra), swapped)
    return [fmt(c) for c in cands if (allow_negative or c >= 0) and c != correct]


def _num_draft(text: str, correct: int, explanation: str, rng: random.Random, allow_negative=False,
               extra: Iterable[int] = ()) -> Draft | None:
    built = build_options(fmt(correct), numeric_distractors(correct, rng, allow_negative, list(extra)), rng)
    if not built:
        return None
    opts, idx = built
    return Draft(text, opts, idx, explanation)


# ---------------------------------------------------------------- matematika
def gen_arithmetic(level: int, rng: random.Random) -> Draft | None:
    if level == 1:
        op = rng.choice("+-×")
        if op == "+":
            a, b = rng.randint(11, 99), rng.randint(11, 99)
            r = a + b
        elif op == "-":
            a = rng.randint(30, 99)
            b = rng.randint(11, a - 5)
            r = a - b
        else:
            a, b = rng.randint(2, 9), rng.randint(11, 25)
            r = a * b
        expr = f"{a} {op} {b}"
        return _num_draft(f"Hisoblang: {expr} = ?", r, f"{expr} = {fmt(r)}", rng)
    if level == 2:
        op = rng.choice("+-×:")
        if op == "+":
            a, b = rng.randint(120, 999), rng.randint(120, 999)
            r = a + b
        elif op == "-":
            a = rng.randint(400, 999)
            b = rng.randint(101, a - 50)
            r = a - b
        elif op == "×":
            a, b = rng.randint(12, 39), rng.randint(12, 39)
            r = a * b
        else:
            b, r = rng.randint(6, 19), rng.randint(12, 49)
            a = b * r
        expr = f"{a} {op} {b}"
        return _num_draft(f"Hisoblang: {expr} = ?", r, f"{expr} = {fmt(r)}", rng)
    # level 3 — amallar tartibi
    a, b, c, d = rng.randint(10, 60), rng.randint(3, 15), rng.randint(3, 12), rng.randint(2, 30)
    form = rng.randrange(3)
    if form == 0:
        r = a + b * c - d
        expr = f"{a} + {b} × {c} − {d}"
        expl = f"Avval ko‘paytirish: {b} × {c} = {b * c}; so‘ng {a} + {b * c} − {d} = {fmt(r)}"
    elif form == 1:
        r = (a + b) * c - d
        expr = f"({a} + {b}) × {c} − {d}"
        expl = f"Avval qavs: {a} + {b} = {a + b}; {a + b} × {c} = {(a + b) * c}; − {d} = {fmt(r)}"
    else:
        q = rng.randint(2, 9)
        prod = b * q
        r = a - prod // b + c * d
        expr = f"{a} − {prod} : {b} + {c} × {d}"
        expl = f"Bo‘lish va ko‘paytirish avval: {prod} : {b} = {q}, {c} × {d} = {c * d}; {a} − {q} + {c * d} = {fmt(r)}"
    return _num_draft(f"Ifodaning qiymatini toping: {expr}", r, expl, rng, allow_negative=True)


def gen_percent(level: int, rng: random.Random) -> Draft | None:
    if level == 1:
        p = rng.choice([10, 20, 25, 50])
        n = rng.randint(2, 40) * 20
        r = n * p // 100
        return _num_draft(f"{fmt(n)} ning {p}% i nechaga teng?", r,
                          f"{fmt(n)} × {p} : 100 = {fmt(r)}", rng)
    if level == 2:
        p = rng.choice([5, 15, 30, 40, 60, 75])
        price = rng.randint(2, 60) * 2000
        disc = price * p // 100
        r = price - disc
        return _num_draft(
            f"Mahsulot narxi {fmt(price)} so‘m. {p}% chegirmadan keyin narxi qancha bo‘ladi?", r,
            f"Chegirma: {fmt(price)} × {p}% = {fmt(disc)} so‘m; {fmt(price)} − {fmt(disc)} = {fmt(r)} so‘m", rng,
            extra=[disc, price + disc])
    form = rng.randrange(2)
    if form == 0:
        p = rng.choice([10, 20, 25, 30, 40, 60])
        x = rng.randint(2, 50) * 10
        part = x * p // 100
        if x * p % 100:
            return None
        return _num_draft(f"Qaysi sonning {p}% i {fmt(part)} ga teng?", x,
                          f"x = {fmt(part)} : {p} × 100 = {fmt(x)}", rng)
    up, down = rng.choice([(20, 10), (10, 20), (25, 20), (50, 20), (20, 25), (30, 10)])
    base = rng.randint(1, 40) * 10000
    mid = base * (100 + up) // 100
    r = mid * (100 - down) // 100
    if base * (100 + up) % 100 or mid * (100 - down) % 100:
        return None
    return _num_draft(
        f"Narx {fmt(base)} so‘m edi. Avval {up}% oshirildi, keyin {down}% kamaytirildi. Yakuniy narx qancha?",
        r, f"{fmt(base)} × {100 + up}% = {fmt(mid)}; {fmt(mid)} × {100 - down}% = {fmt(r)} so‘m", rng,
        extra=[base * (100 + up - down) // 100, mid])


def gen_equation(level: int, rng: random.Random) -> Draft | None:
    if level == 1:
        x = rng.randint(2, 60)
        if rng.random() < 0.5:
            a = rng.randint(5, 90)
            return _num_draft(f"Tenglamani yeching: x + {a} = {x + a}", x,
                              f"x = {x + a} − {a} = {x}", rng)
        a = rng.randint(2, 9)
        return _num_draft(f"Tenglamani yeching: {a}x = {a * x}", x, f"x = {a * x} : {a} = {x}", rng)
    if level == 2:
        x, a, b = rng.randint(-15, 25), rng.randint(2, 12), rng.randint(1, 40)
        if x == 0:
            return None
        sign = rng.choice("+-")
        c = a * x + b if sign == "+" else a * x - b
        return _num_draft(f"Tenglamani yeching: {a}x {sign} {b} = {c}", x,
                          f"{a}x = {c} {'−' if sign == '+' else '+'} {b} = {a * x}; x = {a * x} : {a} = {x}",
                          rng, allow_negative=True)
    x, a, c = rng.randint(-12, 15), rng.randint(3, 9), rng.randint(1, 8)
    b = rng.randint(1, 12)
    if a == c or x == 0:
        return None
    d = a * (x + b) - c * x
    return _num_draft(
        f"Tenglamani yeching: {a}(x + {b}) = {c}x {'+' if d >= 0 else '−'} {abs(d)}", x,
        f"{a}x + {a * b} = {c}x {'+' if d >= 0 else '−'} {abs(d)} ⇒ {a - c}x = {d - a * b} ⇒ x = {x}",
        rng, allow_negative=True)


PY_TRIPLES = [(3, 4, 5), (5, 12, 13), (8, 15, 17), (7, 24, 25), (20, 21, 29), (9, 40, 41)]


def gen_geometry(level: int, rng: random.Random) -> Draft | None:
    if level == 1:
        a = rng.randint(2, 40)
        if rng.random() < 0.5:
            return _num_draft(f"Tomoni {a} sm bo‘lgan kvadratning perimetri necha sm?", 4 * a,
                              f"P = 4a = 4 × {a} = {4 * a} sm", rng)
        return _num_draft(f"Tomoni {a} sm bo‘lgan kvadratning yuzi necha sm²?", a * a,
                          f"S = a² = {a}² = {a * a} sm²", rng)
    if level == 2:
        a, b = rng.randint(3, 30), rng.randint(3, 30)
        if a == b:
            return None
        form = rng.randrange(3)
        if form == 0:
            return _num_draft(f"Tomonlari {a} sm va {b} sm bo‘lgan to‘g‘ri to‘rtburchakning yuzi necha sm²?",
                              a * b, f"S = a × b = {a} × {b} = {a * b} sm²", rng)
        if form == 1:
            return _num_draft(f"Tomonlari {a} sm va {b} sm bo‘lgan to‘g‘ri to‘rtburchakning perimetri necha sm?",
                              2 * (a + b), f"P = 2(a + b) = 2 × ({a} + {b}) = {2 * (a + b)} sm", rng)
        if a * b % 2:
            return None
        return _num_draft(f"Asosi {a} sm, balandligi {b} sm bo‘lgan uchburchakning yuzi necha sm²?",
                          a * b // 2, f"S = (a × h) : 2 = ({a} × {b}) : 2 = {a * b // 2} sm²", rng)
    k = rng.randint(1, 6)
    p, q, h = (v * k for v in rng.choice(PY_TRIPLES))
    if rng.random() < 0.5:
        return _num_draft(f"To‘g‘ri burchakli uchburchakning katetlari {p} va {q} ga teng. Gipotenuzani toping.",
                          h, f"c = √({p}² + {q}²) = √{p * p + q * q} = {h}", rng)
    return _num_draft(f"To‘g‘ri burchakli uchburchakning gipotenuzasi {h}, bir kateti {p}. Ikkinchi katetni toping.",
                      q, f"b = √({h}² − {p}²) = √{h * h - p * p} = {q}", rng)


# ---------------------------------------------------------------- geografiya
CAPITALS: dict[int, list[tuple[str, str]]] = {
    1: [
        ("O‘zbekiston", "Toshkent"), ("Qozog‘iston", "Astana"), ("Qirg‘iziston", "Bishkek"),
        ("Tojikiston", "Dushanbe"), ("Turkmaniston", "Ashxobod"), ("Rossiya", "Moskva"),
        ("Xitoy", "Pekin"), ("Yaponiya", "Tokio"), ("Fransiya", "Parij"), ("Germaniya", "Berlin"),
        ("Italiya", "Rim"), ("Ispaniya", "Madrid"), ("Buyuk Britaniya", "London"), ("Turkiya", "Anqara"),
        ("AQSH", "Vashington"), ("Misr", "Qohira"), ("Hindiston", "Nyu-Dehli"), ("Janubiy Koreya", "Seul"),
        ("Afg‘oniston", "Kobul"), ("Eron", "Tehron"),
    ],
    2: [
        ("Kanada", "Ottava"), ("Avstraliya", "Kanberra"), ("Braziliya", "Braziliya"), ("Argentina", "Buenos-Ayres"),
        ("Ozarbayjon", "Boku"), ("Gruziya", "Tbilisi"), ("Armaniston", "Yerevan"), ("Ukraina", "Kiyev"),
        ("Belarus", "Minsk"), ("Polsha", "Varshava"), ("Avstriya", "Vena"), ("Gretsiya", "Afina"),
        ("Portugaliya", "Lissabon"), ("Niderlandiya", "Amsterdam"), ("Shvetsiya", "Stokgolm"),
        ("Norvegiya", "Oslo"), ("Pokiston", "Islomobod"), ("Saudiya Arabistoni", "Ar-Riyod"),
        ("Indoneziya", "Jakarta"), ("Meksika", "Mexiko"),
    ],
    3: [
        ("Shveytsariya", "Bern"), ("Finlandiya", "Xelsinki"), ("Daniya", "Kopengagen"), ("Vengriya", "Budapesht"),
        ("Ruminiya", "Buxarest"), ("Bolgariya", "Sofiya"), ("Chexiya", "Praga"), ("Litva", "Vilnyus"),
        ("Latviya", "Riga"), ("Estoniya", "Tallin"), ("Mo‘g‘uliston", "Ulan-Bator"), ("Vyetnam", "Xanoy"),
        ("Malayziya", "Kuala-Lumpur"), ("Tailand", "Bangkok"), ("Keniya", "Nayrobi"), ("Efiopiya", "Addis-Abeba"),
        ("Nigeriya", "Abuja"), ("Yangi Zelandiya", "Vellington"), ("Chili", "Santyago"), ("Peru", "Lima"),
    ],
}


def all_capitals(level: int) -> list[Draft]:
    rng = random.Random(f"capitals-{level}")
    pairs = CAPITALS[level]
    out: list[Draft] = []
    for country, city in pairs:
        others = [c for _, c in pairs if c != city]
        rng.shuffle(others)
        built = build_options(city, others, rng)
        if built:
            out.append(Draft(f"{country} davlatining poytaxti qaysi shahar?", built[0], built[1],
                             f"{country} davlatining poytaxti — {city}."))
        others_c = [c for c, _ in pairs if c != country]
        rng.shuffle(others_c)
        built = build_options(country, others_c, rng)
        if built:
            out.append(Draft(f"{city} shahri qaysi davlatning poytaxti?", built[0], built[1],
                             f"{city} — {country} davlatining poytaxti."))
    return out


# ---------------------------------------------------------------- ingliz tili
WORDS: dict[int, list[tuple[str, str]]] = {
    1: [
        ("apple", "olma"), ("book", "kitob"), ("water", "suv"), ("house", "uy"), ("dog", "it"),
        ("cat", "mushuk"), ("sun", "quyosh"), ("school", "maktab"), ("bread", "non"), ("friend", "do‘st"),
        ("mother", "ona"), ("father", "ota"), ("car", "mashina"), ("tree", "daraxt"), ("milk", "sut"),
        ("red", "qizil"), ("big", "katta"), ("small", "kichik"), ("window", "deraza"), ("door", "eshik"),
    ],
    2: [
        ("weather", "ob-havo"), ("journey", "sayohat"), ("kitchen", "oshxona"), ("neighbour", "qo‘shni"),
        ("healthy", "sog‘lom"), ("expensive", "qimmat"), ("cheap", "arzon"), ("invite", "taklif qilmoq"),
        ("careful", "ehtiyotkor"), ("village", "qishloq"), ("library", "kutubxona"), ("island", "orol"),
        ("river", "daryo"), ("mountain", "tog‘"), ("answer", "javob"), ("question", "savol"),
        ("enough", "yetarli"), ("forget", "unutmoq"), ("remember", "eslamoq"), ("choose", "tanlamoq"),
    ],
    3: [
        ("achievement", "yutuq"), ("environment", "atrof-muhit"), ("opportunity", "imkoniyat"),
        ("reliable", "ishonchli"), ("consequence", "oqibat"), ("significant", "muhim"), ("improve", "yaxshilamoq"),
        ("require", "talab qilmoq"), ("knowledge", "bilim"), ("ancient", "qadimiy"), ("purpose", "maqsad"),
        ("encourage", "rag‘batlantirmoq"), ("government", "hukumat"), ("population", "aholi"),
        ("survive", "omon qolmoq"), ("determine", "aniqlamoq"), ("generous", "saxiy"), ("attempt", "urinish"),
        ("decrease", "kamaymoq"), ("obvious", "ochiq-oydin"),
    ],
}

VERBS: dict[int, list[tuple[str, str, str]]] = {
    1: [
        ("go", "went", "gone"), ("see", "saw", "seen"), ("eat", "ate", "eaten"), ("come", "came", "come"),
        ("do", "did", "done"), ("have", "had", "had"), ("make", "made", "made"), ("take", "took", "taken"),
        ("give", "gave", "given"), ("get", "got", "got"), ("know", "knew", "known"), ("say", "said", "said"),
        ("write", "wrote", "written"), ("drink", "drank", "drunk"), ("sleep", "slept", "slept"),
        ("run", "ran", "run"),
    ],
    2: [
        ("buy", "bought", "bought"), ("bring", "brought", "brought"), ("think", "thought", "thought"),
        ("teach", "taught", "taught"), ("catch", "caught", "caught"), ("find", "found", "found"),
        ("leave", "left", "left"), ("meet", "met", "met"), ("speak", "spoke", "spoken"),
        ("break", "broke", "broken"), ("choose", "chose", "chosen"), ("forget", "forgot", "forgotten"),
        ("begin", "began", "begun"), ("swim", "swam", "swum"), ("sing", "sang", "sung"),
        ("drive", "drove", "driven"),
    ],
    3: [
        ("arise", "arose", "arisen"), ("bear", "bore", "borne"), ("bite", "bit", "bitten"),
        ("bleed", "bled", "bled"), ("forbid", "forbade", "forbidden"), ("freeze", "froze", "frozen"),
        ("hide", "hid", "hidden"), ("lay", "laid", "laid"), ("lie", "lay", "lain"), ("seek", "sought", "sought"),
        ("shake", "shook", "shaken"), ("steal", "stole", "stolen"), ("swear", "swore", "sworn"),
        ("tear", "tore", "torn"), ("weave", "wove", "woven"), ("withdraw", "withdrew", "withdrawn"),
    ],
}


def _regularize(v: str) -> str:
    if v.endswith("e"):
        return v + "d"
    if v.endswith("y") and v[-2:-1] not in "aeiou":
        return v[:-1] + "ied"
    return v + "ed"


def all_words(level: int) -> list[Draft]:
    rng = random.Random(f"words-{level}")
    pairs = WORDS[level]
    out: list[Draft] = []
    for en, uz in pairs:
        others = [u for _, u in pairs if u != uz]
        rng.shuffle(others)
        built = build_options(uz, others, rng)
        if built:
            out.append(Draft(f"«{en}» so‘zining o‘zbekcha tarjimasi qaysi?", built[0], built[1],
                             f"{en} — {uz}."))
        others_en = [e for e, _ in pairs if e != en]
        rng.shuffle(others_en)
        built = build_options(en, others_en, rng)
        if built:
            out.append(Draft(f"«{uz}» so‘zi ingliz tilida qanday bo‘ladi?", built[0], built[1],
                             f"{uz} — {en}."))
    return out


def all_verbs(level: int) -> list[Draft]:
    rng = random.Random(f"verbs-{level}")
    verbs = VERBS[level]
    out: list[Draft] = []
    for v1, v2, v3 in verbs:
        pool = [f for (a, b, c) in verbs if a != v1 for f in (b, c)]
        rng.shuffle(pool)
        for form_name, correct, other in (("Past Simple (V2)", v2, v3), ("Past Participle (V3)", v3, v2)):
            built = build_options(correct, [other, _regularize(v1), *pool], rng)
            if built:
                out.append(Draft(f"«{v1}» fe’lining {form_name} shakli qaysi?", built[0], built[1],
                                 f"{v1} — {v2} — {v3}. Bu noto‘g‘ri (irregular) fe’l, «-ed» qo‘shilmaydi."))
    return out


# ---------------------------------------------------------------- registry
@dataclass(frozen=True)
class Generator:
    key: str
    infinite: bool
    make: Callable[[int, random.Random], Draft | None] | None = None
    make_all: Callable[[int], list[Draft]] | None = None

    def produce(self, level: int, count: int, rng: random.Random | None = None) -> Iterable[Draft]:
        """Cheksiz generatordan ``count`` tagacha (urinishlar bilan) yoki cheklangan ro'yxatning hammasi."""
        if not self.infinite:
            yield from self.make_all(level)  # type: ignore[misc]
            return
        rng = rng or random.Random()
        made, attempts = 0, 0
        while made < count and attempts < count * 30:
            attempts += 1
            d = self.make(level, rng)  # type: ignore[misc]
            if d is not None:
                made += 1
                yield d


GENERATORS: dict[str, Generator] = {
    "math.arithmetic": Generator("math.arithmetic", True, make=gen_arithmetic),
    "math.percent": Generator("math.percent", True, make=gen_percent),
    "math.equation": Generator("math.equation", True, make=gen_equation),
    "math.geometry": Generator("math.geometry", True, make=gen_geometry),
    "geo.capitals": Generator("geo.capitals", False, make_all=all_capitals),
    "en.words": Generator("en.words", False, make_all=all_words),
    "en.verbs": Generator("en.verbs", False, make_all=all_verbs),
}

# ==================== catalog ====================
"""Fanlar, mavzular va bazani boshlang'ich to'ldirish (seed) / import."""

import json
import random
from pathlib import Path
from typing import Any


LEVELS = {1: "🟢 Oson", 2: "🟡 O‘rta", 3: "🔴 Qiyin"}
LEVEL_ALIASES = {
    "1": 1, "oson": 1, "easy": 1, "boshlang'ich": 1,
    "2": 2, "o'rta": 2, "o‘rta": 2, "orta": 2, "medium": 2,
    "3": 3, "qiyin": 3, "hard": 3,
}

CATALOG: list[dict[str, Any]] = [
    {"name": "Matematika", "emoji": "🧮", "topics": [
        ("Arifmetika", "math.arithmetic"), ("Foizlar", "math.percent"),
        ("Tenglamalar", "math.equation"), ("Geometriya", "math.geometry"),
    ]},
    {"name": "Ingliz tili", "emoji": "🇬🇧", "topics": [
        ("So‘z boyligi", "en.words"), ("Noto‘g‘ri fe’llar", "en.verbs"),
    ]},
    {"name": "Geografiya", "emoji": "🌍", "topics": [("Davlatlar poytaxtlari", "geo.capitals")]},
    {"name": "Tarix", "emoji": "🏛", "topics": [("O‘zbekiston tarixi", None)]},
]

SEED_PER_LEVEL = 60  # cheksiz generatorlar uchun boshlang'ich hajm
QUESTIONS_DIR = Path(__file__).parent / "questions"


def generate_for(db: Database, topic_id: int, level: int, count: int, source: str = "generated",
                 rng: random.Random | None = None) -> int:
    """Mavzu uchun yangi noyob savollar yaratadi. Qo'shilganlar sonini qaytaradi."""
    row = db.one("SELECT subject_id, generator FROM topics WHERE id = ?", (topic_id,))
    if not row or not row["generator"] or row["generator"] not in GENERATORS:
        return 0
    added = 0
    for d in GENERATORS[row["generator"]].produce(level, count, rng):
        if db.insert_question(row["subject_id"], topic_id, level, d.text, d.options, d.correct_index,
                              d.explanation, source):
            added += 1
    return added


def topic_has_generator(db: Database, topic_id: int | None, subject_id: int) -> bool:
    if topic_id:
        row = db.one("SELECT generator FROM topics WHERE id = ?", (topic_id,))
        return bool(row and row["generator"] in GENERATORS and GENERATORS[row["generator"]].infinite)
    rows = db.all("SELECT generator FROM topics WHERE subject_id = ?", (subject_id,))
    return any(r["generator"] in GENERATORS and GENERATORS[r["generator"]].infinite for r in rows)


def count_questions(db: Database, subject_id: int, topic_id: int | None, level: int) -> int:
    if topic_id:
        return db.one("SELECT COUNT(*) c FROM questions WHERE topic_id = ? AND level = ?", (topic_id, level))["c"]
    return db.one("SELECT COUNT(*) c FROM questions WHERE subject_id = ? AND level = ?", (subject_id, level))["c"]


def seed(db: Database) -> dict[str, int]:
    """Idempotent: katalogni yaratadi va savollar bazasini boshlang'ich to'ldiradi."""
    stats: dict[str, int] = {}
    for s_sort, subj in enumerate(CATALOG):
        sid = db.ensure_subject(subj["name"], subj["emoji"], s_sort)
        for t_sort, (tname, gen) in enumerate(subj["topics"]):
            tid = db.ensure_topic(sid, tname, gen, t_sort)
            if not gen:
                continue
            for level in (1, 2, 3):
                have = count_questions(db, sid, tid, level)
                need = SEED_PER_LEVEL - have
                if GENERATORS[gen].infinite and need <= 0:
                    continue
                rng = random.Random(f"seed-{gen}-{level}-{have}")
                stats[f"{subj['name']}/{tname}/{level}"] = generate_for(db, tid, level, max(need, 0), "seed", rng)
    if QUESTIONS_DIR.exists():
        for f in sorted(QUESTIONS_DIR.glob("*.json")):
            added, _ = import_questions(db, json.loads(f.read_text(encoding="utf-8")), source=f"file:{f.name}")
            stats[f.name] = added
    return stats


def import_questions(db: Database, items: list[dict[str, Any]], source: str = "import") -> tuple[int, list[str]]:
    """JSON ro'yxatdan savollar qo'shadi.

    Format::
        [{"subject": "Tarix", "topic": "Amir Temur", "level": "oson",
          "question": "...", "options": ["A", "B", "C", "D"], "correct": 0,
          "explanation": "..."}]

    ``correct`` — indeks (0 dan) yoki to'g'ri variant matni.
    Qaytaradi: (qo'shilganlar soni, xatolar ro'yxati). Dublikatlar o'tkazib yuboriladi.
    """
    if not isinstance(items, list):
        return 0, ["JSON ro‘yxat (array) bo‘lishi kerak"]
    added, errors = 0, []
    for i, it in enumerate(items, 1):
        try:
            subject = str(it["subject"]).strip()
            topic = str(it["topic"]).strip()
            level = LEVEL_ALIASES.get(str(it.get("level", 1)).strip().lower())
            if level is None:
                raise ValueError("level: oson / o‘rta / qiyin (yoki 1/2/3)")
            text = str(it["question"]).strip()
            options = [str(o).strip() for o in it["options"]]
            correct = it["correct"]
            if isinstance(correct, str) and not correct.isdigit():
                correct = options.index(correct.strip())
            correct = int(correct)
            existing = db.one("SELECT emoji FROM subjects WHERE name = ?", (subject,))
            sid = db.ensure_subject(subject, it.get("emoji") or (existing["emoji"] if existing else "📘"), 100)
            tid = db.ensure_topic(sid, topic, None, 100)
            if db.insert_question(sid, tid, level, text, options, correct, str(it.get("explanation", "")), source):
                added += 1
        except (KeyError, ValueError, TypeError) as e:
            errors.append(f"#{i}: {e}")
    return added, errors

# ==================== quiz ====================
"""Test va ball tizimining biznes-logikasi (to'liq server tomonda).

Asosiy kafolatlar:
* To'g'ri javob = +10 ball, noto'g'ri = 0 (ayirilmaydi).
* Ball faqat savol BIRINCHI marta tekshirilganda hisoblanadi: ``UPDATE ...
  WHERE chosen_index IS NULL`` atomar tranzaksiyada — takroriy bosish,
  eski tugmalar yoki parallel so'rovlar ballni ikki marta bera olmaydi.
* Oddiy testda aynan 30 ta noyob savol; yetarli bo'lmasa — test boshlanmaydi.
"""

import json
import random
from dataclasses import dataclass, field



class QuizError(Exception):
    pass


class NotEnoughQuestions(QuizError):
    def __init__(self, available: int, required: int):
        super().__init__(f"Faqat {available} ta noyob savol bor, {required} ta kerak")
        self.available = available
        self.required = required


class ActiveTestExists(QuizError):
    def __init__(self, test_id: int):
        super().__init__("Faol test mavjud")
        self.test_id = test_id


class TestNotActive(QuizError):
    __test__ = False  # pytest uchun
    pass


@dataclass
class QuestionView:
    test_id: int
    position: int
    total: int
    question_id: int
    text: str
    options: list[str]          # ko'rsatiladigan tartibda
    subject: str
    topic: str
    level: int
    score: int
    correct_count: int
    wrong_count: int
    answered: bool
    kind: str


@dataclass
class AnswerResult:
    already_answered: bool
    is_correct: bool
    points: int
    correct_display_index: int
    chosen_display_index: int
    correct_text: str
    explanation: str
    test_score: int
    correct_count: int
    wrong_count: int
    answered_count: int
    total: int
    user_total_score: int
    is_last: bool
    kind: str


@dataclass
class TestSummary:
    test_id: int
    kind: str
    subject: str | None
    topic: str | None
    level: int | None
    total: int
    correct: int
    wrong: int
    unanswered: int
    score: int
    percent: int
    duration_sec: int
    user_total_score: int
    by_topic: list[tuple[str, int, int]] = field(default_factory=list)       # (mavzu, to'g'ri, jami)
    mistakes: list[dict] = field(default_factory=list)


class QuizService:
    def __init__(self, db: Database, rng: random.Random | None = None, test_size: int = QUESTIONS_PER_TEST):
        self.db = db
        self.rng = rng or random.SystemRandom()
        self.test_size = test_size

    # ------------------------------------------------------------ users
    def ensure_user(self, user_id: int, first_name: str | None = None, username: str | None = None) -> None:
        t = now()
        self.db.execute(
            "INSERT INTO users (id, first_name, username, created_at, updated_at) VALUES (?, ?, ?, ?, ?) "
            "ON CONFLICT(id) DO UPDATE SET first_name = excluded.first_name, username = excluded.username, "
            "updated_at = excluded.updated_at",
            (user_id, first_name, username, t, t),
        )

    def profile(self, user_id: int) -> dict:
        u = self.db.one("SELECT * FROM users WHERE id = ?", (user_id,))
        if not u:
            return {}
        stats = self.db.one(
            "SELECT COUNT(*) n, MAX(correct_count) best, COALESCE(SUM(total_questions),0) q "
            "FROM tests WHERE user_id = ? AND status = 'finished' AND kind = 'normal'", (user_id,))
        rank = self.db.one("SELECT COUNT(*) + 1 r FROM users WHERE total_score > ?", (u["total_score"],))["r"]
        users = self.db.one("SELECT COUNT(*) c FROM users")["c"]
        return {
            "name": u["first_name"] or u["username"] or str(user_id),
            "total_score": u["total_score"],
            "total_correct": u["total_correct"],
            "total_answered": u["total_answered"],
            "tests_finished": stats["n"],
            "best_correct": stats["best"] or 0,
            "open_mistakes": self.count_mistakes(user_id),
            "rank": rank,
            "users": users,
        }

    def history(self, user_id: int, limit: int = 10) -> list[dict]:
        rows = self.db.all(
            "SELECT t.*, s.name subject, tp.name topic FROM tests t "
            "LEFT JOIN subjects s ON s.id = t.subject_id LEFT JOIN topics tp ON tp.id = t.topic_id "
            "WHERE t.user_id = ? AND t.status = 'finished' ORDER BY t.id DESC LIMIT ?", (user_id, limit))
        return [dict(r) for r in rows]

    # ------------------------------------------------------------ catalog
    def subjects(self) -> list[dict]:
        return [dict(r) for r in self.db.all(
            "SELECT s.*, (SELECT COUNT(*) FROM questions q WHERE q.subject_id = s.id) qcount "
            "FROM subjects s ORDER BY s.sort, s.name")]

    def topics(self, subject_id: int) -> list[dict]:
        return [dict(r) for r in self.db.all(
            "SELECT t.*, (SELECT COUNT(*) FROM questions q WHERE q.topic_id = t.id) qcount "
            "FROM topics t WHERE t.subject_id = ? ORDER BY t.sort, t.name", (subject_id,))]

    def subject(self, subject_id: int) -> dict | None:
        r = self.db.one("SELECT * FROM subjects WHERE id = ?", (subject_id,))
        return dict(r) if r else None

    def topic(self, topic_id: int) -> dict | None:
        r = self.db.one("SELECT * FROM topics WHERE id = ?", (topic_id,))
        return dict(r) if r else None

    # ------------------------------------------------------------ tests
    def active_test(self, user_id: int) -> dict | None:
        r = self.db.one("SELECT * FROM tests WHERE user_id = ? AND status = 'active'", (user_id,))
        return dict(r) if r else None

    def abandon_test(self, user_id: int, test_id: int) -> bool:
        cur = self.db.execute(
            "UPDATE tests SET status = 'abandoned', finished_at = ? WHERE id = ? AND user_id = ? AND status = 'active'",
            (now(), test_id, user_id))
        return cur.rowcount > 0

    def _pick_questions(self, user_id: int, subject_id: int, topic_id: int | None, level: int) -> list[int]:
        where = "q.topic_id = ?" if topic_id else "q.subject_id = ?"
        rows = self.db.all(
            f"SELECT q.id, (SELECT MAX(t.started_at) FROM test_questions tq JOIN tests t ON t.id = tq.test_id "
            f"              WHERE tq.question_id = q.id AND t.user_id = ?) AS last_seen "
            f"FROM questions q WHERE {where} AND q.level = ?",
            (user_id, topic_id or subject_id, level))
        if len(rows) < MIN_TEST_QUESTIONS:
            # Savollarni takrorlab to'ldirmaymiz.
            raise NotEnoughQuestions(len(rows), MIN_TEST_QUESTIONS)
        size = min(self.test_size, len(rows))
        unseen = [r["id"] for r in rows if r["last_seen"] is None]
        self.rng.shuffle(unseen)
        picked = unseen[:size]
        if len(picked) < size:
            # Avval eng uzoq vaqt oldin ko'rilganlari (imkon qadar qayta bermaslik).
            seen = [r for r in rows if r["last_seen"] is not None]
            self.rng.shuffle(seen)
            seen.sort(key=lambda r: r["last_seen"])
            picked += [r["id"] for r in seen[: size - len(picked)]]
        self.rng.shuffle(picked)
        assert len(set(picked)) == size
        return picked

    def _create_test(self, user_id: int, kind: str, subject_id: int | None, topic_id: int | None,
                     level: int | None, question_ids: list[int]) -> int:
        with self.db.tx() as c:
            active = c.execute("SELECT id FROM tests WHERE user_id = ? AND status = 'active'", (user_id,)).fetchone()
            if active:
                raise ActiveTestExists(active["id"])
            cur = c.execute(
                "INSERT INTO tests (user_id, kind, subject_id, topic_id, level, total_questions, started_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (user_id, kind, subject_id, topic_id, level, len(question_ids), now()))
            test_id = cur.lastrowid
            for pos, qid in enumerate(question_ids, 1):
                n_opts = len(json.loads(c.execute("SELECT options FROM questions WHERE id = ?", (qid,))
                                        .fetchone()["options"]))
                order = list(range(n_opts))
                self.rng.shuffle(order)
                c.execute("INSERT INTO test_questions (test_id, position, question_id, option_order) "
                          "VALUES (?, ?, ?, ?)", (test_id, pos, qid, json.dumps(order)))
        return test_id

    def start_test(self, user_id: int, subject_id: int, topic_id: int | None, level: int) -> int:
        active = self.active_test(user_id)
        if active:
            raise ActiveTestExists(active["id"])
        ids = self._pick_questions(user_id, subject_id, topic_id, level)
        return self._create_test(user_id, "normal", subject_id, topic_id, level, ids)

    # --- Xatolarim ustida ishlash
    def count_mistakes(self, user_id: int) -> int:
        return self.db.one("SELECT COUNT(*) c FROM mistakes WHERE user_id = ? AND resolved_at IS NULL",
                           (user_id,))["c"]

    def mistakes_overview(self, user_id: int) -> list[dict]:
        return [dict(r) for r in self.db.all(
            "SELECT s.name subject, tp.name topic, COUNT(*) n FROM mistakes m "
            "JOIN questions q ON q.id = m.question_id JOIN subjects s ON s.id = q.subject_id "
            "JOIN topics tp ON tp.id = q.topic_id WHERE m.user_id = ? AND m.resolved_at IS NULL "
            "GROUP BY s.name, tp.name ORDER BY n DESC", (user_id,))]

    def start_mistakes_test(self, user_id: int, limit: int | None = None) -> int:
        active = self.active_test(user_id)
        if active:
            raise ActiveTestExists(active["id"])
        rows = self.db.all(
            "SELECT question_id FROM mistakes WHERE user_id = ? AND resolved_at IS NULL "
            "ORDER BY wrong_count DESC, last_wrong_at ASC LIMIT ?", (user_id, limit or self.test_size))
        ids = [r["question_id"] for r in rows]
        if not ids:
            raise NotEnoughQuestions(0, 1)
        self.rng.shuffle(ids)
        return self._create_test(user_id, "mistakes", None, None, None, ids)

    # --- savollar
    def next_position(self, test_id: int) -> int | None:
        r = self.db.one("SELECT MIN(position) p FROM test_questions WHERE test_id = ? AND chosen_index IS NULL",
                        (test_id,))
        return r["p"] if r and r["p"] is not None else None

    def get_question(self, user_id: int, test_id: int, position: int) -> QuestionView:
        r = self.db.one(
            "SELECT t.user_id, t.total_questions, t.score, t.correct_count, t.wrong_count, t.kind, t.status, "
            "       tq.option_order, tq.chosen_index, q.id qid, q.text, q.options, q.level, "
            "       s.name subject, tp.name topic "
            "FROM tests t JOIN test_questions tq ON tq.test_id = t.id "
            "JOIN questions q ON q.id = tq.question_id JOIN subjects s ON s.id = q.subject_id "
            "JOIN topics tp ON tp.id = q.topic_id WHERE t.id = ? AND tq.position = ?", (test_id, position))
        if not r or r["user_id"] != user_id:
            raise QuizError("Savol topilmadi")
        opts = json.loads(r["options"])
        order = json.loads(r["option_order"])
        return QuestionView(
            test_id=test_id, position=position, total=r["total_questions"], question_id=r["qid"],
            text=r["text"], options=[opts[i] for i in order], subject=r["subject"], topic=r["topic"],
            level=r["level"], score=r["score"], correct_count=r["correct_count"], wrong_count=r["wrong_count"],
            answered=r["chosen_index"] is not None, kind=r["kind"])

    def answer(self, user_id: int, test_id: int, position: int, display_index: int) -> AnswerResult:
        """Javobni tekshiradi va ballni ATOMAR hisoblaydi (faqat birinchi marta)."""
        with self.db.tx() as c:
            t = c.execute("SELECT * FROM tests WHERE id = ?", (test_id,)).fetchone()
            if not t or t["user_id"] != user_id:
                raise QuizError("Test topilmadi")
            row = c.execute(
                "SELECT tq.*, q.options, q.correct_index, q.explanation FROM test_questions tq "
                "JOIN questions q ON q.id = tq.question_id WHERE tq.test_id = ? AND tq.position = ?",
                (test_id, position)).fetchone()
            if not row:
                raise QuizError("Savol topilmadi")
            opts = json.loads(row["options"])
            order = json.loads(row["option_order"])
            correct_display = order.index(row["correct_index"])

            def result(already: bool, is_correct: bool, points: int, chosen_display: int, tt) -> AnswerResult:
                answered = c.execute("SELECT COUNT(*) FROM test_questions WHERE test_id = ? AND chosen_index "
                                     "IS NOT NULL", (test_id,)).fetchone()[0]
                return AnswerResult(
                    already_answered=already, is_correct=is_correct, points=points,
                    correct_display_index=correct_display, chosen_display_index=chosen_display,
                    correct_text=opts[row["correct_index"]], explanation=row["explanation"] or "",
                    test_score=tt["score"], correct_count=tt["correct_count"], wrong_count=tt["wrong_count"],
                    answered_count=answered, total=tt["total_questions"],
                    user_total_score=c.execute("SELECT total_score FROM users WHERE id = ?",
                                               (user_id,)).fetchone()[0],
                    is_last=answered >= tt["total_questions"], kind=tt["kind"])

            if row["chosen_index"] is not None:
                # Takroriy javob — ball BERILMAYDI.
                return result(True, bool(row["is_correct"]), 0, order.index(row["chosen_index"]), t)
            if t["status"] != "active":
                raise TestNotActive("Bu test yakunlangan")
            if not 0 <= display_index < len(order):
                raise QuizError("Noto‘g‘ri variant")

            chosen = order[display_index]
            is_correct = chosen == row["correct_index"]
            points = POINTS_PER_CORRECT if is_correct else POINTS_PER_WRONG
            ts = now()
            cur = c.execute(
                "UPDATE test_questions SET chosen_index = ?, is_correct = ?, points = ?, answered_at = ? "
                "WHERE test_id = ? AND position = ? AND chosen_index IS NULL",
                (chosen, int(is_correct), points, ts, test_id, position))
            if cur.rowcount == 0:  # parallel so'rov ulgurib qoldi
                return result(True, is_correct, 0, display_index, t)
            c.execute("UPDATE tests SET score = score + ?, correct_count = correct_count + ?, "
                      "wrong_count = wrong_count + ? WHERE id = ?",
                      (points, int(is_correct), int(not is_correct), test_id))
            c.execute("UPDATE users SET total_score = total_score + ?, total_correct = total_correct + ?, "
                      "total_answered = total_answered + 1, updated_at = ? WHERE id = ?",
                      (points, int(is_correct), ts, user_id))
            if is_correct:
                c.execute("UPDATE mistakes SET resolved_at = ? WHERE user_id = ? AND question_id = ? "
                          "AND resolved_at IS NULL", (ts, user_id, row["question_id"]))
            else:
                c.execute(
                    "INSERT INTO mistakes (user_id, question_id, wrong_count, last_wrong_at) VALUES (?, ?, 1, ?) "
                    "ON CONFLICT(user_id, question_id) DO UPDATE SET wrong_count = wrong_count + 1, "
                    "last_wrong_at = excluded.last_wrong_at, resolved_at = NULL",
                    (user_id, row["question_id"], ts))
            t2 = c.execute("SELECT * FROM tests WHERE id = ?", (test_id,)).fetchone()
            return result(False, is_correct, points, display_index, t2)

    def finish_test(self, user_id: int, test_id: int) -> TestSummary:
        """Testni yakunlaydi (idempotent) va to'liq natijani qaytaradi."""
        self.db.execute(
            "UPDATE tests SET status = 'finished', finished_at = ? WHERE id = ? AND user_id = ? AND status = 'active'",
            (now(), test_id, user_id))
        return self.summary(user_id, test_id)

    def summary(self, user_id: int, test_id: int) -> TestSummary:
        t = self.db.one(
            "SELECT t.*, s.name subject, tp.name topic FROM tests t LEFT JOIN subjects s ON s.id = t.subject_id "
            "LEFT JOIN topics tp ON tp.id = t.topic_id WHERE t.id = ? AND t.user_id = ?", (test_id, user_id))
        if not t:
            raise QuizError("Test topilmadi")
        rows = self.db.all(
            "SELECT tq.position, tq.option_order, tq.chosen_index, tq.is_correct, q.text, q.options, "
            "       q.correct_index, q.explanation, tp.name topic "
            "FROM test_questions tq JOIN questions q ON q.id = tq.question_id JOIN topics tp ON tp.id = q.topic_id "
            "WHERE tq.test_id = ? ORDER BY tq.position", (test_id,))
        by_topic: dict[str, list[int]] = {}
        mistakes = []
        for r in rows:
            stat = by_topic.setdefault(r["topic"], [0, 0])
            stat[1] += 1
            if r["is_correct"]:
                stat[0] += 1
            elif r["chosen_index"] is not None:
                opts = json.loads(r["options"])
                mistakes.append({"position": r["position"], "text": r["text"], "chosen": opts[r["chosen_index"]],
                                 "correct": opts[r["correct_index"]], "explanation": r["explanation"] or "",
                                 "topic": r["topic"]})
        total = t["total_questions"]
        end = t["finished_at"] or now()
        user_total = self.db.one("SELECT total_score FROM users WHERE id = ?", (user_id,))["total_score"]
        return TestSummary(
            test_id=test_id, kind=t["kind"], subject=t["subject"], topic=t["topic"], level=t["level"],
            total=total, correct=t["correct_count"], wrong=t["wrong_count"],
            unanswered=total - t["correct_count"] - t["wrong_count"], score=t["score"],
            percent=round(100 * t["correct_count"] / total) if total else 0,
            duration_sec=max(0, end - t["started_at"]), user_total_score=user_total,
            by_topic=[(k, v[0], v[1]) for k, v in by_topic.items()], mistakes=mistakes)

# ==================== texts ====================
"""Foydalanuvchiga ko'rsatiladigan matnlar (o'zbek tilida)."""

from datetime import datetime
from html import escape


BTN_START_TEST = "📝 Test boshlash"
BTN_MISTAKES = "🔁 Xatolarim ustida ishlash"
BTN_PROFILE = "👤 Profil"
BTN_HISTORY = "📜 Test tarixi"
BTN_HELP = "ℹ️ Yordam"

CORRECT_HEADLINE = f"🎉 Barakalla! To‘g‘ri javob! +{POINTS_PER_CORRECT} ball"
WRONG_HEADLINE = "🙂 Afsus, bu safar xato. To‘g‘ri javob:"


def e(s) -> str:
    return escape(str(s), quote=False)


def welcome(name: str) -> str:
    return (
        f"👋 Assalomu alaykum, <b>{e(name)}</b>!\n\n"
        "🧭 <b>NAVIGATOR</b> — test orqali bilimingizni sinab ko‘ring.\n\n"
        f"• Har bir testda <b>30 tagacha</b> savol\n"
        f"• Har bir to‘g‘ri javob — <b>+{POINTS_PER_CORRECT} ball</b> 🎆\n"
        "• Xato javob uchun ball ayirilmaydi 🙂\n"
        "• Xatolaringiz «Xatolarim ustida ishlash» bo‘limida saqlanadi\n\n"
        "Boshlash uchun «📝 Test boshlash» tugmasini bosing."
    )


HELP = (
    "ℹ️ <b>Qanday ishlaydi?</b>\n\n"
    "1️⃣ Fan → mavzu → darajani tanlang.\n"
    "2️⃣ Savollarga javob bering (testda 30 tagacha savol). Har bir savolga faqat <b>bir marta</b> javob berish mumkin — "
    "ball faqat birinchi javob uchun hisoblanadi.\n"
    f"3️⃣ To‘g‘ri javob: <b>+{POINTS_PER_CORRECT}</b> ball va salyut 🎆. Noto‘g‘ri: 0 ball, izoh va to‘g‘ri javob.\n"
    "4️⃣ Test oxirida batafsil natija: foiz, vaqt, mavzular bo‘yicha tahlil va xatolar izohi.\n"
    "5️⃣ «🔁 Xatolarim ustida ishlash» — xato qilingan savollarni qayta ishlash.\n\n"
    "Buyruqlar: /start, /test, /profile, /history, /mistakes, /help"
)


def level_name(level: int | None) -> str:
    return LEVELS.get(level or 0, "🎲 Aralash")


def progress_bar(done: int, total: int, width: int = 10) -> str:
    filled = round(width * done / total) if total else 0
    return "▰" * filled + "▱" * (width - filled)


def score_line(score: int, correct: int, wrong: int, answered: int, total: int) -> str:
    return f"⭐ Ball: <b>{score}</b>  ·  ✅ {correct}  ·  ❌ {wrong}  ·  {answered}/{total}"


def question_text(q: QuestionView) -> str:
    title = "🔁 Xatolar ustida ishlash" if q.kind == "mistakes" else f"{e(q.subject)} › {e(q.topic)}"
    lines = [
        f"📝 <b>Savol {q.position}/{q.total}</b>  ·  {title}  ·  {level_name(q.level)}",
        f"{progress_bar(q.position - 1, q.total)}",
        score_line(q.score, q.correct_count, q.wrong_count, q.correct_count + q.wrong_count, q.total),
        "",
        f"<b>{e(q.text)}</b>",
        "",
    ]
    lines += [f"<b>{OPTION_LETTERS[i]})</b> {e(opt)}" for i, opt in enumerate(q.options)]
    return "\n".join(lines)


def answered_question_text(q: QuestionView, r: AnswerResult) -> str:
    """Javob berilgandan keyin savol xabari (tugmalarsiz) qanday ko'rinishi."""
    title = "🔁 Xatolar ustida ishlash" if q.kind == "mistakes" else f"{e(q.subject)} › {e(q.topic)}"
    lines = [f"📝 <b>Savol {q.position}/{q.total}</b>  ·  {title}  ·  {level_name(q.level)}", "",
             f"<b>{e(q.text)}</b>", ""]
    for i, opt in enumerate(q.options):
        mark = ""
        if i == r.correct_display_index:
            mark = " ✅"
        elif i == r.chosen_display_index:
            mark = " ❌"
        lines.append(f"<b>{OPTION_LETTERS[i]})</b> {e(opt)}{mark}")
    lines.append("")
    lines.append(f"Sizning javobingiz: <b>{OPTION_LETTERS[r.chosen_display_index]}</b>"
                 + (" — to‘g‘ri 🎉" if r.is_correct else " — xato"))
    return "\n".join(lines)


def correct_feedback(r: AnswerResult) -> str:
    return (f"<b>{CORRECT_HEADLINE}</b>\n🎆🎉🥳\n\n"
            + score_line(r.test_score, r.correct_count, r.wrong_count, r.answered_count, r.total)
            + f"\n🏅 Umumiy ballingiz: <b>{r.user_total_score}</b>")


def wrong_feedback(r: AnswerResult) -> str:
    letter = OPTION_LETTERS[r.correct_display_index]
    lines = [f"{WRONG_HEADLINE} <b>{letter}) {e(r.correct_text)}</b>"]
    if r.explanation:
        lines.append(f"\n💡 <b>Izoh:</b> {e(r.explanation)}")
    if r.kind == "mistakes":
        lines.append("\n📌 Bu savol «Xatolarim ustida ishlash» ro‘yxatida qoladi — keyinroq yana urinib ko‘ring.")
    else:
        lines.append("\n📌 Savol «🔁 Xatolarim ustida ishlash» bo‘limiga qo‘shildi.")
    lines.append("Ball ayirilmadi — davom etamiz! 💪\n")
    lines.append(score_line(r.test_score, r.correct_count, r.wrong_count, r.answered_count, r.total))
    return "\n".join(lines)


def encouragement(correct: int, total: int) -> str:
    """Faqat rag'batlantirish uchun. 30 talik test uchun: 27+/21+/15+/0+."""
    if total <= 0:
        return ""
    if correct * 10 >= total * 9:
        return "🏆 Ajoyib natija! Siz juda yaxshi tayyorlangansiz!"
    if correct * 10 >= total * 7:
        return "🎉 Juda yaxshi! Yana ozgina mashq qiling!"
    if correct * 10 >= total * 5:
        return "💪 Yaxshi harakat! Xatolar ustida ishlashni davom ettiring!"
    return "📚 Tushkunlikka tushmang! Mavzularni qayta o‘rganib, yana urinib ko‘ring!"


def duration(sec: int) -> str:
    h, rem = divmod(int(sec), 3600)
    m, s = divmod(rem, 60)
    parts = []
    if h:
        parts.append(f"{h} soat")
    if h or m:
        parts.append(f"{m} daqiqa")
    parts.append(f"{s} soniya")
    return " ".join(parts)


def summary_text(s: TestSummary) -> str:
    if s.kind == "mistakes":
        title = "🔁 Xatolar ustida ishlash yakunlandi!"
        scope = "Xato qilingan savollar"
    else:
        title = "🏁 Test yakunlandi!"
        scope = f"{e(s.subject)} › {e(s.topic or '🎲 Aralash (barcha mavzular)')} · {level_name(s.level)}"
    lines = [
        f"<b>{title}</b>",
        scope,
        "",
        f"📋 Jami savollar: <b>{s.total} ta</b>",
        f"✅ To‘g‘ri javoblar: <b>{s.correct}</b>",
        f"❌ Noto‘g‘ri javoblar: <b>{s.wrong}</b>",
    ]
    if s.unanswered:
        lines.append(f"⏭ Javob berilmagan: <b>{s.unanswered}</b>")
    lines += [
        f"⭐ To‘plangan ball: <b>{s.score}</b>",
        f"📊 Natija: <b>{s.percent}%</b>  {progress_bar(s.correct, s.total)}",
        f"⏱ Davomiylik: <b>{duration(s.duration_sec)}</b>",
        f"🏅 Umumiy ballingiz: <b>{s.user_total_score}</b>",
        "",
        f"<b>{encouragement(s.correct, s.total)}</b>",
    ]
    if s.by_topic:
        lines += ["", "📚 <b>Mavzular bo‘yicha natija:</b>"]
        for topic, ok, n in s.by_topic:
            pct = round(100 * ok / n) if n else 0
            icon = "🟢" if pct >= 80 else "🟡" if pct >= 50 else "🔴"
            lines.append(f"{icon} {e(topic)}: {ok}/{n} ({pct}%)")
    return "\n".join(lines)


def mistakes_blocks(s: TestSummary) -> list[str]:
    """Xato qilingan savollar va izohlar (bir nechta xabarga bo'linadi)."""
    if not s.mistakes:
        return ["🌟 <b>Bironta ham xato yo‘q!</b> Zo‘r natija! 🎆"] if s.correct == s.total else []
    items = []
    for m in s.mistakes:
        block = (f"<b>{m['position']}. {e(m['text'])}</b>\n"
                 f"   ❌ Sizning javobingiz: {e(m['chosen'])}\n"
                 f"   ✅ To‘g‘ri javob: {e(m['correct'])}")
        if m["explanation"]:
            block += f"\n   💡 {e(m['explanation'])}"
        items.append(block)
    return chunk_messages("🧐 <b>Xato qilingan savollar va izohlar:</b>", items)


def chunk_messages(header: str, items: list[str], limit: int = 3800) -> list[str]:
    out, cur = [], header
    for it in items:
        if len(cur) + len(it) + 2 > limit:
            out.append(cur)
            cur = it
        else:
            cur += "\n\n" + it
    out.append(cur)
    return out


def not_enough_text(available: int, required: int, subject: str, topic: str | None, level: int,
                    can_generate: bool) -> str:
    lines = [
        "⚠️ <b>Savollar yetarli emas</b>",
        "",
        f"{e(subject)} › {e(topic or 'Aralash')} · {level_name(level)} bo‘limida hozircha "
        f"<b>{available} ta</b> noyob savol bor, test uchun esa kamida <b>{required} ta</b> kerak.",
        "",
        "Testlar sifati uchun savollarni takrorlab to‘ldirmaymiz.",
    ]
    if can_generate:
        lines.append("\n🤖 «Yangi savollar yaratish» tugmasini bosing — bot bu mavzu uchun yangi noyob savollar yaratadi.")
    lines.append("📥 Yoki «Bazani to‘ldirish» orqali yangi savollar qo‘shing (adminlar JSON fayl yuborishi mumkin).")
    lines.append("🔙 Yoki boshqa mavzu/darajani tanlang.")
    return "\n".join(lines)


IMPORT_HELP = (
    "📥 <b>Bazani to‘ldirish</b>\n\n"
    "Admin quyidagi formatdagi <b>.json</b> faylni <code>/import</code> izohi bilan yuborishi mumkin:\n\n"
    "<pre>[\n  {\"subject\": \"Tarix\", \"topic\": \"O‘zbekiston tarixi\",\n"
    "   \"level\": \"oson\", \"question\": \"Savol matni?\",\n"
    "   \"options\": [\"A\", \"B\", \"C\", \"D\"], \"correct\": 0,\n"
    "   \"explanation\": \"Qisqa izoh\"}\n]</pre>\n\n"
    "• <code>level</code>: oson / o‘rta / qiyin\n"
    "• <code>correct</code>: to‘g‘ri variant indeksi (0 dan) yoki matni\n"
    "• Dublikat savollar avtomatik o‘tkazib yuboriladi."
)


def profile_text(p: dict) -> str:
    acc = round(100 * p["total_correct"] / p["total_answered"]) if p["total_answered"] else 0
    return (
        f"👤 <b>{e(p['name'])}</b>\n\n"
        f"🏅 Umumiy ball: <b>{p['total_score']}</b>\n"
        f"🥇 Reyting: <b>{p['rank']}-o‘rin</b> ({p['users']} ta foydalanuvchi orasida)\n"
        f"📝 Yakunlangan testlar: <b>{p['tests_finished']}</b>\n"
        f"✅ To‘g‘ri javoblar: <b>{p['total_correct']}</b> / {p['total_answered']} ({acc}%)\n"
        f"🏆 Eng yaxshi natija: <b>{p['best_correct']}/30</b>\n"
        f"🔁 Ishlanmagan xatolar: <b>{p['open_mistakes']}</b>"
    )


def history_text(items: list[dict]) -> str:
    if not items:
        return "📜 Hali yakunlangan testlar yo‘q. «📝 Test boshlash» bilan boshlang!"
    lines = ["📜 <b>Oxirgi testlaringiz:</b>", ""]
    for t in items:
        date = datetime.fromtimestamp(t["started_at"]).strftime("%d.%m.%Y %H:%M")
        if t["kind"] == "mistakes":
            scope = "🔁 Xatolar ustida ishlash"
        else:
            scope = f"{e(t['subject'])} › {e(t['topic'] or 'Aralash')} · {level_name(t['level'])}"
        pct = round(100 * t["correct_count"] / t["total_questions"]) if t["total_questions"] else 0
        dur = duration((t["finished_at"] or t["started_at"]) - t["started_at"])
        lines.append(f"#{t['id']} · {date}\n{scope}\n✅ {t['correct_count']}/{t['total_questions']} · "
                     f"⭐ {t['score']} ball · {pct}% · ⏱ {dur}\n")
    return "\n".join(lines)

# ==================== keyboards ====================

from aiogram.filters.callback_data import CallbackData
from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup, KeyboardButton, ReplyKeyboardMarkup
from aiogram.utils.keyboard import InlineKeyboardBuilder



class SubjectCb(CallbackData, prefix="s"):
    subject_id: int


class TopicCb(CallbackData, prefix="t"):
    subject_id: int
    topic_id: int  # 0 = aralash


class LevelCb(CallbackData, prefix="l"):
    subject_id: int
    topic_id: int
    level: int


class AnswerCb(CallbackData, prefix="a"):
    test_id: int
    pos: int
    opt: int


class NextCb(CallbackData, prefix="n"):
    test_id: int


class ActiveCb(CallbackData, prefix="act"):
    action: str  # cont | drop
    test_id: int


class FillCb(CallbackData, prefix="f"):
    action: str  # gen | import
    subject_id: int
    topic_id: int
    level: int


class MistakesCb(CallbackData, prefix="m"):
    action: str  # start


class MenuCb(CallbackData, prefix="menu"):
    action: str  # subjects | mistakes


def main_menu() -> ReplyKeyboardMarkup:
    return ReplyKeyboardMarkup(
        keyboard=[
            [KeyboardButton(text=texts.BTN_START_TEST)],
            [KeyboardButton(text=texts.BTN_MISTAKES)],
            [KeyboardButton(text=texts.BTN_PROFILE), KeyboardButton(text=texts.BTN_HISTORY)],
            [KeyboardButton(text=texts.BTN_HELP)],
        ],
        resize_keyboard=True,
    )


def subjects_kb(subjects: list[dict]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for s in subjects:
        b.button(text=f"{s['emoji']} {s['name']} ({s['qcount']})", callback_data=SubjectCb(subject_id=s["id"]))
    b.adjust(1)
    return b.as_markup()


def topics_kb(subject_id: int, topics: list[dict]) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for t in topics:
        b.button(text=f"📖 {t['name']} ({t['qcount']})", callback_data=TopicCb(subject_id=subject_id, topic_id=t["id"]))
    if len(topics) > 1:
        b.button(text="🎲 Aralash (barcha mavzular)", callback_data=TopicCb(subject_id=subject_id, topic_id=0))
    b.button(text="🔙 Fanlar", callback_data=MenuCb(action="subjects"))
    b.adjust(1)
    return b.as_markup()


def levels_kb(subject_id: int, topic_id: int) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    for lvl, name in LEVELS.items():
        b.button(text=name, callback_data=LevelCb(subject_id=subject_id, topic_id=topic_id, level=lvl))
    b.button(text="🔙 Mavzular", callback_data=SubjectCb(subject_id=subject_id))
    b.adjust(3, 1)
    return b.as_markup()


def answers_kb(test_id: int, pos: int, n_options: int) -> InlineKeyboardMarkup:
    row = [InlineKeyboardButton(text=OPTION_LETTERS[i], callback_data=AnswerCb(test_id=test_id, pos=pos, opt=i).pack())
           for i in range(n_options)]
    return InlineKeyboardMarkup(inline_keyboard=[row])


def next_kb(test_id: int, is_last: bool = False) -> InlineKeyboardMarkup:
    text = "🏁 Natijani ko‘rish" if is_last else "➡️ Keyingi savol"
    return InlineKeyboardMarkup(inline_keyboard=[[InlineKeyboardButton(text=text,
                                                                       callback_data=NextCb(test_id=test_id).pack())]])


def active_test_kb(test_id: int) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(inline_keyboard=[
        [InlineKeyboardButton(text="▶️ Davom ettirish", callback_data=ActiveCb(action="cont", test_id=test_id).pack())],
        [InlineKeyboardButton(text="🗑 Yakunlamasdan bekor qilish",
                              callback_data=ActiveCb(action="drop", test_id=test_id).pack())],
    ])


def not_enough_kb(subject_id: int, topic_id: int, level: int, can_generate: bool) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    if can_generate:
        b.button(text="🤖 Yangi savollar yaratish",
                 callback_data=FillCb(action="gen", subject_id=subject_id, topic_id=topic_id, level=level))
    b.button(text="📥 Bazani to‘ldirish",
             callback_data=FillCb(action="import", subject_id=subject_id, topic_id=topic_id, level=level))
    b.button(text="🔙 Boshqa daraja", callback_data=TopicCb(subject_id=subject_id, topic_id=topic_id))
    b.button(text="🔙 Boshqa mavzu", callback_data=SubjectCb(subject_id=subject_id))
    b.adjust(1)
    return b.as_markup()


def after_summary_kb(has_mistakes: bool) -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="📝 Yangi test", callback_data=MenuCb(action="subjects"))
    if has_mistakes:
        b.button(text="🔁 Xatolarim ustida ishlash", callback_data=MenuCb(action="mistakes"))
    b.adjust(1)
    return b.as_markup()


def mistakes_kb() -> InlineKeyboardMarkup:
    b = InlineKeyboardBuilder()
    b.button(text="▶️ Xatolarni qayta ishlash", callback_data=MistakesCb(action="start"))
    return b.as_markup()

# ==================== effects ====================
"""To'g'ri javob uchun 🎆 salyut effektlari.

Ustuvorlik tartibi (bittasi ishlamasa, keyingisiga o'tiladi):
1. Animatsion Telegram sticker (``CELEBRATION_STICKER_SET`` yoki ``CELEBRATION_STICKERS``)
2. GIF/MP4 (``CELEBRATION_GIFS``) yoki botning o'zi yaratgan salyut GIF'i
3. Chiroyli emoji + matnli effekt

Bundan tashqari tabrik xabari Telegram'ning to'liq ekranli 🎉 "message effect"i
bilan yuboriladi (shaxsiy chatlarda). Qo'llab-quvvatlanmasa — effektsiz qayta yuboriladi.
"""

import logging
import random
from dataclasses import dataclass
from pathlib import Path

from aiogram import Bot
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.types import FSInputFile, InlineKeyboardMarkup


log = logging.getLogger(__name__)

CELEBRATION_EMOJIS = set("🎆🎇🎉🥳🎊✨🏆⭐🌟💥") | {"🔥", "👏"}

TEXT_FIREWORKS = [
    "🎆 ✨ 🎇 ✨ 🎆\n✨ 🥳 <b>ZO‘R!</b> 🥳 ✨\n🎇 ✨ 🎆 ✨ 🎇",
    "· 🎇 · · 🎆 · · 🎇 ·\n🎉 <b>Salyut sizning sharafingizga!</b> 🎉\n· 🎆 · · 🎇 · · 🎆 ·",
    "💥🎆💥🎆💥\n🌟 <b>Ajoyib!</b> 🌟\n🎊🎇🎊🎇🎊",
]
CHEERS = [
    "🎆 Salyut! Shunday davom eting!",
    "🥳 Siz zo‘rsiz! Keyingi savolga tayyormisiz?",
    "🎇 Ajoyib! Bilimingiz porlayapti!",
    "🎊 Barakalla! Yana bitta g‘alaba!",
]


@dataclass
class _Media:
    kind: str      # "sticker" | "gif" | "local_gif"
    ref: str       # file_id / URL / lokal yo'l


class Celebrator:
    def __init__(self, bot: Bot, db: Database, config: Config, local_gifs: list[Path] | None = None):
        self.bot = bot
        self.db = db
        self.config = config
        self.effect_id = config.effect_id
        self.media: list[_Media] = [_Media("sticker", s) for s in config.sticker_ids]
        self.media += [_Media("gif", g) for g in config.gif_sources]
        self.local: list[_Media] = [_Media("local_gif", str(p)) for p in (local_gifs or [])]

    async def setup(self) -> None:
        """Sticker to'plamidan salyut/bayram emojili animatsion stickerlarni yuklaydi."""
        if not self.config.sticker_set:
            return
        try:
            sset = await self.bot.get_sticker_set(self.config.sticker_set)
        except TelegramAPIError as e:
            log.warning("Sticker to'plami yuklanmadi (%s): %s", self.config.sticker_set, e)
            return
        good = [s for s in sset.stickers if (s.is_animated or s.is_video) and s.emoji and
                any(ch in CELEBRATION_EMOJIS for ch in s.emoji)]
        if not good:
            good = [s for s in sset.stickers if s.is_animated or s.is_video]
        self.media += [_Media("sticker", s.file_id) for s in good]
        log.info("Salyut uchun %d ta animatsion sticker topildi", len(good))

    # ------------------------------------------------------------------
    async def send_with_effect(self, chat_id: int, text: str, **kw):
        """Xabarni 🎉 message effect bilan yuboradi; effekt mumkin bo'lmasa — oddiy."""
        if self.effect_id:
            try:
                return await self.bot.send_message(chat_id, text, message_effect_id=self.effect_id, **kw)
            except TelegramBadRequest as e:
                log.info("Message effect ishlamadi (%s), effektsiz yuborilmoqda", e)
        return await self.bot.send_message(chat_id, text, **kw)

    async def _send_media(self, chat_id: int, m: _Media, keyboard: InlineKeyboardMarkup | None) -> bool:
        caption = random.choice(CHEERS)
        try:
            if m.kind == "sticker":
                await self.bot.send_sticker(chat_id, m.ref, reply_markup=keyboard)
                return True
            if m.kind == "gif":
                await self.bot.send_animation(chat_id, m.ref, caption=caption, reply_markup=keyboard)
                return True
            # Lokal GIF: birinchi marta yuklanadi, keyin file_id keshdan olinadi
            key = f"gif_file_id:{Path(m.ref).name}"
            cached = self.db.kv_get(key)
            if cached:
                try:
                    await self.bot.send_animation(chat_id, cached, caption=caption, reply_markup=keyboard)
                    return True
                except TelegramBadRequest:
                    self.db.kv_delete(key)  # token o'zgargan bo'lishi mumkin — qayta yuklaymiz
            msg = await self.bot.send_animation(chat_id, FSInputFile(m.ref, filename="salyut.gif"),
                                                caption=caption, reply_markup=keyboard)
            fid = (msg.animation or msg.document).file_id if (msg.animation or msg.document) else None
            if fid:
                self.db.kv_set(key, fid)
            return True
        except TelegramAPIError as e:
            log.warning("Salyut media yuborilmadi (%s): %s", m.kind, e)
            return False

    async def celebrate(self, chat_id: int, header: str, keyboard: InlineKeyboardMarkup | None) -> None:
        """To'g'ri javob: tabrik xabari (+effekt) → animatsion sticker/GIF (+keyingi savol tugmasi)."""
        await self.send_with_effect(chat_id, header)
        candidates = self.media[:] or self.local[:]
        random.shuffle(candidates)
        fallbacks = [m for m in self.local if m not in candidates]
        for m in candidates + fallbacks:
            if await self._send_media(chat_id, m, keyboard):
                return
        # Animatsion fayl yo'q / yuborib bo'lmadi — chiroyli matnli effekt
        await self.bot.send_message(chat_id, random.choice(TEXT_FIREWORKS), reply_markup=keyboard)

# ==================== fireworks ====================
"""Haqiqiy animatsion salyut GIF'larini (Pillow bilan) yaratish.

Agar .env da tashqi sticker/GIF berilmagan bo'lsa ham, bot har doim
o'zining animatsion salyutini yuboradi. Fayllar bir marta yaratiladi,
Telegram'ga bir marta yuklanadi va keyin ``file_id`` orqali qayta ishlatiladi.
"""

import math
import random
from pathlib import Path


ASSETS_DIR = Path(__file__).parent / "assets" / "generated"

PALETTES = [
    [(255, 70, 90), (255, 200, 60), (90, 200, 255), (180, 110, 255)],
    [(255, 215, 0), (255, 120, 40), (255, 255, 255), (255, 80, 160)],
    [(80, 255, 160), (60, 170, 255), (255, 240, 120), (255, 110, 220)],
]
CAPTIONS = ["+10", "BARAKALLA!", "ZO'R!"]


def _font(size: int):
    from PIL import ImageFont
    for name in ("DejaVuSans-Bold.ttf", "Arial Bold.ttf", "arialbd.ttf"):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:  # eski Pillow
        return ImageFont.load_default()


def make_fireworks_gif(path: Path, seed: int = 0, size: int = 320, frames: int = 30, caption: str = "+10") -> Path:
    from PIL import Image, ImageDraw
    rng = random.Random(seed)
    palette = PALETTES[seed % len(PALETTES)]
    w = h = size
    bursts = []
    for i in range(5):
        bursts.append({
            "x": rng.randint(int(w * 0.18), int(w * 0.82)),
            "y": rng.randint(int(h * 0.15), int(h * 0.55)),
            "start": i * 5 + rng.randint(0, 2),
            "color": palette[i % len(palette)],
            "n": rng.randint(26, 38),
            "speed": rng.uniform(4.2, 6.0),
        })
    stars = [(rng.randrange(w), rng.randrange(h), rng.randint(60, 140)) for _ in range(40)]
    font = _font(int(size * 0.11))
    images = []
    for f in range(frames):
        img = Image.new("RGB", (w, h), (10, 12, 38))
        d = ImageDraw.Draw(img)
        for sx, sy, b in stars:
            tw = int(b * (0.6 + 0.4 * math.sin(f * 0.7 + sx)))
            d.point((sx, sy), fill=(tw, tw, tw + 30 if tw < 225 else 255))
        for bu in bursts:
            age = f - bu["start"]
            if age < -6:
                continue
            if age < 0:  # ko'tarilayotgan raketa
                py = bu["y"] + (-age) * (h - bu["y"]) / 6
                d.ellipse((bu["x"] - 2, py - 2, bu["x"] + 2, py + 2), fill=(255, 240, 200))
                continue
            life = 14
            if age > life:
                continue
            fade = 1 - age / life
            r, g, b = bu["color"]
            col = (int(r * fade + 10), int(g * fade + 12), int(b * fade + 38))
            for k in range(bu["n"]):
                ang = 2 * math.pi * k / bu["n"]
                dist = bu["speed"] * age * (1 - age / (life * 2.4))
                px = bu["x"] + math.cos(ang) * dist * 2.6
                py = bu["y"] + math.sin(ang) * dist * 2.6 + 0.18 * age * age
                rad = max(1, int(3 * fade + 0.5))
                # iz (trail)
                tx = bu["x"] + math.cos(ang) * dist * 2.0
                ty = bu["y"] + math.sin(ang) * dist * 2.0 + 0.14 * age * age
                d.line((tx, ty, px, py), fill=(col[0] // 2 + 5, col[1] // 2 + 6, col[2] // 2 + 19), width=1)
                d.ellipse((px - rad, py - rad, px + rad, py + rad), fill=col)
            if age < 3:  # chaqnash
                fl = 10 - age * 3
                d.ellipse((bu["x"] - fl, bu["y"] - fl, bu["x"] + fl, bu["y"] + fl), fill=(255, 255, 230))
        # pastki yozuv
        pulse = 1 + 0.06 * math.sin(f * 0.6)
        bbox = d.textbbox((0, 0), caption, font=font)
        tw, th = (bbox[2] - bbox[0]) * pulse, bbox[3] - bbox[1]
        tx, ty = (w - tw) / 2, h * 0.78
        d.text((tx + 2, ty + 2), caption, font=font, fill=(0, 0, 0))
        d.text((tx, ty), caption, font=font, fill=(255, 215, 64))
        images.append(img.convert("P", palette=Image.Palette.ADAPTIVE, colors=64))
    path.parent.mkdir(parents=True, exist_ok=True)
    images[0].save(path, save_all=True, append_images=images[1:], duration=70, loop=0, optimize=True, disposal=2)
    return path


def ensure_fireworks(variants: int = 3) -> list[Path]:
    """Salyut GIF'lari mavjudligini ta'minlaydi (yo'q bo'lsa yaratadi)."""
    out = []
    for i in range(variants):
        p = ASSETS_DIR / f"fireworks_{i}.gif"
        if not p.exists() or p.stat().st_size == 0:
            make_fireworks_gif(p, seed=i, caption=CAPTIONS[i % len(CAPTIONS)])
        out.append(p)
    return out



# ==================== handlers ====================
"""Telegram handlerlari (aiogram 3)."""

import json
import logging

from aiogram import Bot, F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.filters import Command, CommandStart
from aiogram.types import CallbackQuery, Message


log = logging.getLogger(__name__)
router = Router(name="navigator")


def _user(obj: Message | CallbackQuery, quiz: QuizService) -> int:
    u = obj.from_user
    quiz.ensure_user(u.id, u.first_name, u.username)
    return u.id


# ------------------------------------------------------------------ menyu
@router.message(CommandStart())
async def cmd_start(message: Message, quiz: QuizService):
    _user(message, quiz)
    await message.answer(texts.welcome(message.from_user.first_name or ""), reply_markup=kb.main_menu())


@router.message(Command("help"))
@router.message(F.text == texts.BTN_HELP)
async def cmd_help(message: Message, quiz: QuizService):
    _user(message, quiz)
    await message.answer(texts.HELP, reply_markup=kb.main_menu())


@router.message(Command("profile"))
@router.message(F.text == texts.BTN_PROFILE)
async def cmd_profile(message: Message, quiz: QuizService):
    uid = _user(message, quiz)
    await message.answer(texts.profile_text(quiz.profile(uid)))


@router.message(Command("history"))
@router.message(F.text == texts.BTN_HISTORY)
async def cmd_history(message: Message, quiz: QuizService):
    uid = _user(message, quiz)
    await message.answer(texts.history_text(quiz.history(uid)))


@router.message(Command("test"))
@router.message(F.text == texts.BTN_START_TEST)
async def cmd_test(message: Message, quiz: QuizService):
    uid = _user(message, quiz)
    active = quiz.active_test(uid)
    if active:
        await message.answer(_active_text(active), reply_markup=kb.active_test_kb(active["id"]))
        return
    await message.answer("📚 <b>Fanni tanlang:</b>", reply_markup=kb.subjects_kb(quiz.subjects()))


@router.callback_query(kb.MenuCb.filter(F.action == "subjects"))
async def cb_subjects(cb: CallbackQuery, quiz: QuizService):
    uid = _user(cb, quiz)
    await cb.answer()
    active = quiz.active_test(uid)
    if active:
        await cb.message.answer(_active_text(active), reply_markup=kb.active_test_kb(active["id"]))
        return
    await _edit_or_send(cb, "📚 <b>Fanni tanlang:</b>", kb.subjects_kb(quiz.subjects()))


@router.callback_query(kb.SubjectCb.filter())
async def cb_subject(cb: CallbackQuery, callback_data: kb.SubjectCb, quiz: QuizService):
    _user(cb, quiz)
    s = quiz.subject(callback_data.subject_id)
    if not s:
        await cb.answer("Fan topilmadi", show_alert=True)
        return
    await cb.answer()
    await _edit_or_send(cb, f"{s['emoji']} <b>{texts.e(s['name'])}</b>\n\n📖 Mavzuni tanlang:",
                        kb.topics_kb(s["id"], quiz.topics(s["id"])))


@router.callback_query(kb.TopicCb.filter())
async def cb_topic(cb: CallbackQuery, callback_data: kb.TopicCb, quiz: QuizService):
    _user(cb, quiz)
    s = quiz.subject(callback_data.subject_id)
    t = quiz.topic(callback_data.topic_id) if callback_data.topic_id else None
    if not s:
        await cb.answer("Fan topilmadi", show_alert=True)
        return
    await cb.answer()
    title = t["name"] if t else "🎲 Aralash (barcha mavzular)"
    await _edit_or_send(cb, f"{s['emoji']} <b>{texts.e(s['name'])}</b> › {texts.e(title)}\n\n🎯 Darajani tanlang:",
                        kb.levels_kb(s["id"], callback_data.topic_id))


@router.callback_query(kb.LevelCb.filter())
async def cb_level(cb: CallbackQuery, callback_data: kb.LevelCb, bot: Bot, quiz: QuizService):
    uid = _user(cb, quiz)
    await cb.answer()
    await _start_normal_test(bot, cb.message.chat.id, uid, quiz, callback_data.subject_id,
                             callback_data.topic_id, callback_data.level, cb)


async def _start_normal_test(bot: Bot, chat_id: int, uid: int, quiz: QuizService, subject_id: int,
                             topic_id: int, level: int, cb: CallbackQuery | None = None):
    s = quiz.subject(subject_id)
    t = quiz.topic(topic_id) if topic_id else None
    try:
        test_id = quiz.start_test(uid, subject_id, topic_id or None, level)
    except ActiveTestExists as e:
        active = quiz.active_test(uid)
        await bot.send_message(chat_id, _active_text(active), reply_markup=kb.active_test_kb(e.test_id))
        return
    except NotEnoughQuestions as e:
        can_gen = topic_has_generator(quiz.db, topic_id or None, subject_id)
        text = texts.not_enough_text(e.available, e.required, s["name"], t["name"] if t else None, level, can_gen)
        markup = kb.not_enough_kb(subject_id, topic_id, level, can_gen)
        if cb:
            await _edit_or_send(cb, text, markup)
        else:
            await bot.send_message(chat_id, text, reply_markup=markup)
        return
    scope = f"{s['emoji']} {texts.e(s['name'])} › {texts.e(t['name'] if t else 'Aralash')} · {texts.level_name(level)}"
    n_q = quiz.db.one("SELECT total_questions FROM tests WHERE id = ?", (test_id,))["total_questions"]
    intro = (f"🚀 <b>Test boshlandi!</b>\n{scope}\n\n📋 Savollar soni: <b>{n_q} ta</b>\n"
             f"⭐ Har bir to‘g‘ri javob: <b>+10 ball</b>\nOmad! 🍀")
    if cb:
        await _edit_or_send(cb, intro, None)
    else:
        await bot.send_message(chat_id, intro)
    await send_next(bot, chat_id, uid, test_id, quiz)


def _active_text(active: dict) -> str:
    answered = active["correct_count"] + active["wrong_count"]
    return (f"⏳ Sizda yakunlanmagan test bor: <b>{answered}/{active['total_questions']}</b> savol, "
            f"⭐ {active['score']} ball.\n\nDavom ettirasizmi?")


async def _edit_or_send(cb: CallbackQuery, text: str, markup):
    try:
        await cb.message.edit_text(text, reply_markup=markup)
    except TelegramBadRequest:
        await cb.message.answer(text, reply_markup=markup)


# ------------------------------------------------------------------ savollar
async def send_next(bot: Bot, chat_id: int, uid: int, test_id: int, quiz: QuizService,
                    celebrator: Celebrator | None = None):
    pos = quiz.next_position(test_id)
    if pos is None:
        await send_summary(bot, chat_id, uid, test_id, quiz, celebrator)
        return
    q = quiz.get_question(uid, test_id, pos)
    await bot.send_message(chat_id, texts.question_text(q), reply_markup=kb.answers_kb(test_id, pos, len(q.options)))


async def send_summary(bot: Bot, chat_id: int, uid: int, test_id: int, quiz: QuizService,
                       celebrator: Celebrator | None = None):
    s = quiz.finish_test(uid, test_id)
    text = texts.summary_text(s)
    blocks = texts.mistakes_blocks(s)
    markup = kb.after_summary_kb(quiz.count_mistakes(uid) > 0)
    if celebrator and s.total and s.correct * 10 >= s.total * 7:
        await celebrator.send_with_effect(chat_id, text, reply_markup=None if blocks else markup)
    else:
        await bot.send_message(chat_id, text, reply_markup=None if blocks else markup)
    for i, block in enumerate(blocks):
        await bot.send_message(chat_id, block, reply_markup=markup if i == len(blocks) - 1 else None)


@router.callback_query(kb.AnswerCb.filter())
async def cb_answer(cb: CallbackQuery, callback_data: kb.AnswerCb, bot: Bot, quiz: QuizService,
                    celebrator: Celebrator):
    uid = _user(cb, quiz)
    try:
        r = quiz.answer(uid, callback_data.test_id, callback_data.pos, callback_data.opt)
    except TestNotActive:
        await cb.answer("Bu test allaqachon yakunlangan.", show_alert=True)
        return
    except QuizError as e:
        await cb.answer(str(e), show_alert=True)
        return
    if r.already_answered:
        await cb.answer("⚠️ Bu savolga allaqachon javob bergansiz. Ball qayta berilmaydi.", show_alert=True)
        return
    await cb.answer("🎉 +10 ball!" if r.is_correct else "🙂 Xato — ball ayirilmaydi")
    # Savol xabarini yangilaymiz: tugmalar olib tashlanadi, to'g'ri/xato belgilanadi
    try:
        q = quiz.get_question(uid, callback_data.test_id, callback_data.pos)
        await cb.message.edit_text(texts.answered_question_text(q, r), reply_markup=None)
    except TelegramBadRequest:
        pass
    chat_id = cb.message.chat.id
    markup = None if r.is_last else kb.next_kb(callback_data.test_id)
    if r.is_correct:
        await celebrator.celebrate(chat_id, texts.correct_feedback(r), markup)
    else:
        await bot.send_message(chat_id, texts.wrong_feedback(r), reply_markup=markup)
    if r.is_last:
        await send_summary(bot, chat_id, uid, callback_data.test_id, quiz, celebrator)


@router.callback_query(kb.NextCb.filter())
async def cb_next(cb: CallbackQuery, callback_data: kb.NextCb, bot: Bot, quiz: QuizService, celebrator: Celebrator):
    uid = _user(cb, quiz)
    active = quiz.active_test(uid)
    if not active or active["id"] != callback_data.test_id:
        await cb.answer("Bu test yakunlangan yoki bekor qilingan.", show_alert=True)
        return
    await cb.answer()
    try:
        await cb.message.edit_reply_markup(reply_markup=None)
    except TelegramBadRequest:
        pass
    await send_next(bot, cb.message.chat.id, uid, callback_data.test_id, quiz, celebrator)


@router.callback_query(kb.ActiveCb.filter())
async def cb_active(cb: CallbackQuery, callback_data: kb.ActiveCb, bot: Bot, quiz: QuizService,
                    celebrator: Celebrator):
    uid = _user(cb, quiz)
    if callback_data.action == "drop":
        ok = quiz.abandon_test(uid, callback_data.test_id)
        await cb.answer("Test bekor qilindi" if ok else "Test topilmadi")
        await _edit_or_send(cb, "🗑 Test bekor qilindi. To‘plangan ballar saqlanib qoladi.\n\n📚 <b>Fanni tanlang:</b>",
                            kb.subjects_kb(quiz.subjects()))
        return
    active = quiz.active_test(uid)
    if not active or active["id"] != callback_data.test_id:
        await cb.answer("Bu test yakunlangan.", show_alert=True)
        return
    await cb.answer()
    await send_next(bot, cb.message.chat.id, uid, callback_data.test_id, quiz, celebrator)


# ------------------------------------------------------------------ bazani to'ldirish
@router.callback_query(kb.FillCb.filter(F.action == "gen"))
async def cb_generate(cb: CallbackQuery, callback_data: kb.FillCb, bot: Bot, quiz: QuizService):
    uid = _user(cb, quiz)
    d = callback_data
    await cb.answer("🤖 Yangi savollar yaratilmoqda...")
    topic_ids = [d.topic_id] if d.topic_id else [t["id"] for t in quiz.topics(d.subject_id)]
    added = 0
    for tid in topic_ids:
        need = max(40, quiz.test_size - count_questions(quiz.db, d.subject_id, tid, d.level) + 10)
        added += generate_for(quiz.db, tid, d.level, need)
    await cb.message.answer(f"✅ Bazaga <b>{added} ta</b> yangi noyob savol qo‘shildi.")
    await _start_normal_test(bot, cb.message.chat.id, uid, quiz, d.subject_id, d.topic_id, d.level)


@router.callback_query(kb.FillCb.filter(F.action == "import"))
async def cb_import_info(cb: CallbackQuery, callback_data: kb.FillCb, bot: Bot, quiz: QuizService, config: Config):
    uid = _user(cb, quiz)
    await cb.answer()
    if uid in config.admin_ids:
        await cb.message.answer(texts.IMPORT_HELP)
        return
    s = quiz.subject(callback_data.subject_id)
    t = quiz.topic(callback_data.topic_id) if callback_data.topic_id else None
    have = count_questions(quiz.db, callback_data.subject_id, callback_data.topic_id or None, callback_data.level)
    note = (f"📥 So‘rov: {texts.e(s['name'])} › {texts.e(t['name'] if t else 'Aralash')} · "
            f"{texts.level_name(callback_data.level)} — hozir {have} ta savol, kamida 10 ta kerak. "
            f"Foydalanuvchi: {uid}")
    sent = 0
    for admin in config.admin_ids:
        try:
            await bot.send_message(admin, note)
            sent += 1
        except TelegramBadRequest:
            pass
    await cb.message.answer("📨 Adminlarga bazani to‘ldirish haqida so‘rov yuborildi. Rahmat!" if sent else
                            "ℹ️ Bazani faqat adminlar to‘ldira oladi. Hozircha boshqa mavzu yoki darajani tanlang.")


@router.message(F.document, F.caption.startswith("/import"))
async def doc_import(message: Message, bot: Bot, quiz: QuizService, config: Config):
    uid = _user(message, quiz)
    if uid not in config.admin_ids:
        await message.answer("⛔ Savollarni faqat adminlar import qila oladi.")
        return
    try:
        buf = await bot.download(message.document)
        data = json.loads(buf.read().decode("utf-8-sig"))
    except (ValueError, UnicodeDecodeError) as e:
        await message.answer(f"❌ JSON o‘qilmadi: {texts.e(e)}")
        return
    added, errors = import_questions(quiz.db, data, source=f"tg:{uid}")
    text = f"✅ Import yakunlandi: <b>{added} ta</b> yangi savol qo‘shildi."
    if errors:
        text += f"\n⚠️ Xatolar ({len(errors)}):\n" + "\n".join(texts.e(x) for x in errors[:15])
    await message.answer(text)


# ------------------------------------------------------------------ xatolar ustida ishlash
@router.message(Command("mistakes"))
@router.message(F.text == texts.BTN_MISTAKES)
async def cmd_mistakes(message: Message, quiz: QuizService):
    uid = _user(message, quiz)
    text, markup = _mistakes_view(uid, quiz)
    await message.answer(text, reply_markup=markup)


@router.callback_query(kb.MenuCb.filter(F.action == "mistakes"))
async def cb_mistakes_menu(cb: CallbackQuery, quiz: QuizService):
    uid = _user(cb, quiz)
    await cb.answer()
    text, markup = _mistakes_view(uid, quiz)
    await cb.message.answer(text, reply_markup=markup)


def _mistakes_view(uid: int, quiz: QuizService):
    n = quiz.count_mistakes(uid)
    if not n:
        return "🌟 Sizda ishlanmagan xatolar yo‘q! Yangi test bilan bilimingizni sinang.", None
    lines = [f"🔁 <b>Xatolarim ustida ishlash</b>\n\nIshlanmagan xatolar: <b>{n} ta</b>\n"]
    for row in quiz.mistakes_overview(uid)[:10]:
        lines.append(f"• {texts.e(row['subject'])} › {texts.e(row['topic'])}: {row['n']} ta")
    lines.append(f"\nBir mashg‘ulotda {min(n, quiz.test_size)} ta savol. To‘g‘ri javob — +10 ball va savol "
                 "ro‘yxatdan chiqariladi. Xato bo‘lsa, ro‘yxatda qoladi.")
    return "\n".join(lines), kb.mistakes_kb()


@router.callback_query(kb.MistakesCb.filter(F.action == "start"))
async def cb_mistakes_start(cb: CallbackQuery, bot: Bot, quiz: QuizService, celebrator: Celebrator):
    uid = _user(cb, quiz)
    try:
        test_id = quiz.start_mistakes_test(uid)
    except ActiveTestExists as e:
        await cb.answer()
        await cb.message.answer(_active_text(quiz.active_test(uid)), reply_markup=kb.active_test_kb(e.test_id))
        return
    except NotEnoughQuestions:
        await cb.answer("Ishlanmagan xatolar yo‘q 🎉", show_alert=True)
        return
    await cb.answer()
    await _edit_or_send(cb, "🔁 <b>Xatolar ustida ishlash boshlandi!</b> Omad! 🍀", None)
    await send_next(bot, cb.message.chat.id, uid, test_id, quiz, celebrator)

# ==================== bot ====================
"""Ishga tushirish: ``python bot.py``"""

import asyncio
import logging
import os
import sys

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.types import BotCommand
from aiohttp import web



# ===================== diagnostika =====================
import time as _time
_STARTED = _time.time()
_STATE = {"chat": None, "last_error": "yo'q"}


def _rss_mb() -> float:
    try:
        for line in open("/proc/self/status"):
            if line.startswith("VmRSS:"):
                return int(line.split()[1]) / 1024
    except Exception:  # noqa: BLE001
        pass
    try:
        import resource
        return resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024
    except Exception:  # noqa: BLE001
        return -1.0


@router.message(Command("debug"))
async def cmd_debug(message: Message):
    import aiogram
    import platform
    await message.answer(
        "🛠 <b>Diagnostika</b>\n"
        f"Ishlash vaqti: {int(_time.time() - _STARTED)} s\n"
        f"Xotira: {_rss_mb():.0f} MB\n"
        f"Python: {platform.python_version()}\n"
        f"aiogram: {aiogram.__version__}\n"
        f"Oxirgi xato: {texts.e(str(_STATE['last_error'])[:500])}"
    )


@router.error()
async def on_error(event):
    import traceback
    exc = event.exception
    _STATE["last_error"] = repr(exc)
    print("HANDLER XATOSI:", repr(exc), flush=True)
    traceback.print_exception(exc, file=sys.stdout)
    sys.stdout.flush()
    try:
        msg = event.update.message or (event.update.callback_query.message if event.update.callback_query else None)
        if msg:
            await msg.answer("⚠️ Xato: " + texts.e(repr(exc)[:400]))
    except Exception:  # noqa: BLE001
        pass
    return True


async def _heartbeat() -> None:
    while True:
        print(f"[tirik] xotira={_rss_mb():.0f}MB vaqt={int(_time.time() - _STARTED)}s", flush=True)
        await asyncio.sleep(20)


# ===================== qo'shimcha savollar (tarix_adabiyot.json) =====================
EXTRA_QUESTIONS = [{'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Amir Temur qaysi yilda tug‘ilgan?',
  'options': ['1336-yil', '1347-yil', '1360-yil', '1326-yil'],
  'correct': 0,
  'explanation': 'Amir Temur 1336-yilda Kesh (Shahrisabz) yaqinidagi Xo‘ja Ilg‘or qishlog‘ida tug‘ilgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Amir Temur davlatining poytaxti qaysi shahar edi?',
  'options': ['Buxoro', 'Samarqand', 'Hirot', 'Toshkent'],
  'correct': 1,
  'explanation': 'Temuriylar davlatining poytaxti Samarqand bo‘lgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Amir Temur qaysi yilda vafot etgan?',
  'options': ['1402-yil', '1409-yil', '1405-yil', '1414-yil'],
  'correct': 2,
  'explanation': 'Amir Temur 1405-yilda Xitoy yurishi chog‘ida O‘trorda vafot etgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Amir Temur 1402-yilda Ankara jangida qaysi hukmdorni mag‘lub etgan?',
  'options': ['Oltin O‘rda xoni To‘xtamish', 'Mamluk sultoni Faraj', 'Hind sultoni Mahmudshoh', 'Usmonli sultoni Boyazid Yildirim'],
  'correct': 3,
  'explanation': '1402-yilgi Ankara jangida Temur Usmonli sultoni Boyazid Yildirimni mag‘lub etgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Mirzo Ulug‘bek rasadxonasi qaysi shaharda qurilgan?',
  'options': ['Samarqand', 'Buxoro', 'Xiva', 'Shahrisabz'],
  'correct': 0,
  'explanation': 'Ulug‘bek rasadxonasi 1420-yillarda Samarqandda qurilgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Mirzo Ulug‘bekning mashhur astronomik asari qaysi?',
  'options': ['“Tib qonunlari”', '“Ziji jadidi Ko‘ragoniy”', '“Boburnoma”', '“Temur tuzuklari”'],
  'correct': 1,
  'explanation': '“Ziji jadidi Ko‘ragoniy” Ulug‘bek va uning shogirdlari yaratgan yulduzlar jadvalidir.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Mirzo Ulug‘bek qaysi yilda o‘ldirilgan?',
  'options': ['1405-yil', '1469-yil', '1449-yil', '1501-yil'],
  'correct': 2,
  'explanation': 'Ulug‘bek 1449-yilda o‘z o‘g‘li Abdullatif fitnasi tufayli o‘ldirilgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Alisher Navoiy qaysi shaharda tug‘ilgan?',
  'options': ['Samarqand', 'Buxoro', 'Andijon', 'Hirot'],
  'correct': 3,
  'explanation': 'Alisher Navoiy 1441-yilda Hirotda tug‘ilgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Alisher Navoiyning beshta dostondan iborat mashhur to‘plami qanday ataladi?',
  'options': ['“Xamsa”', '“Devon”', '“Xazoyin ul-maoniy”', '“Boburnoma”'],
  'correct': 0,
  'explanation': '“Xamsa” (“Besh doston”) Navoiy ijodining cho‘qqisidir.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Hindistonda Boburiylar sulolasiga kim asos solgan?',
  'options': ['Amir Temur', 'Zahiriddin Muhammad Bobur', 'Mirzo Ulug‘bek', 'Husayn Boyqaro'],
  'correct': 1,
  'explanation': 'Bobur 1526-yilgi Panipat jangidan so‘ng Hindistonda Boburiylar davlatiga asos solgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': '“Boburnoma” asarining muallifi kim?',
  'options': ['Alisher Navoiy', 'Mirzo Ulug‘bek', 'Zahiriddin Muhammad Bobur', 'Sharafiddin Ali Yazdiy'],
  'correct': 2,
  'explanation': '“Boburnoma” — Boburning xotiralari va tarixiy-geografik asari.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Zahiriddin Muhammad Bobur qaysi shaharda tug‘ilgan?',
  'options': ['Samarqand', 'Hirot', 'Toshkent', 'Andijon'],
  'correct': 3,
  'explanation': 'Bobur 1483-yilda Andijonda tug‘ilgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': '“Algoritm” atamasi qaysi buyuk olimning nomidan kelib chiqqan?',
  'options': ['Muhammad al-Xorazmiy', 'Abu Rayhon Beruniy', 'Ibn Sino', 'Mirzo Ulug‘bek'],
  'correct': 0,
  'explanation': '“Algoritm” so‘zi al-Xorazmiy nomining lotincha shaklidan kelib chiqqan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': '“Tib qonunlari” asarining muallifi kim?',
  'options': ['Abu Rayhon Beruniy', 'Abu Ali ibn Sino', 'Imom Buxoriy', 'Muhammad al-Xorazmiy'],
  'correct': 1,
  'explanation': 'Ibn Sino “Tib qonunlari” (“Al-Qonun fit-tib”) asarini yozgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Abu Rayhon Beruniy qaysi o‘lkada tug‘ilgan?',
  'options': ['Buxoro', 'Samarqand', 'Xorazm', 'Termiz'],
  'correct': 2,
  'explanation': 'Beruniy 973-yilda Xorazmning Kat shahrida tug‘ilgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': '“Al-Jome as-sahih” hadislar to‘plamining muallifi kim?',
  'options': ['Ibn Sino', 'Bahouddin Naqshband', 'Mahmud Qoshg‘ariy', 'Imom Buxoriy'],
  'correct': 3,
  'explanation': 'Imom Buxoriy bu asarni yaratgan, u Buxoroda tug‘ilgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Naqshbandiya tariqatiga kim asos solgan?',
  'options': ['Bahouddin Naqshband', 'Ahmad Yassaviy', 'Imom Buxoriy', 'Najmiddin Kubro'],
  'correct': 0,
  'explanation': 'Bahouddin Naqshband Buxoro yaqinida yashagan va naqshbandiya tariqatiga asos solgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Somoniylar davlatining poytaxti qaysi shahar edi?',
  'options': ['Samarqand', 'Buxoro', 'Marv', 'Urganch'],
  'correct': 1,
  'explanation': 'Somoniylar davlati (IX–X asr) poytaxti Buxoro bo‘lgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Somoniylar davlatini 999-yilda qaysi sulola tugatdi?',
  'options': ['Saljuqiylar', 'Xorazmshohlar', 'Qoraxoniylar', 'Temuriylar'],
  'correct': 2,
  'explanation': '999-yilda Qoraxoniylar Buxoroni egallab, Somoniylar davlatini tugatgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Zardushtiylikning muqaddas kitobi qaysi?',
  'options': ['Veda', 'Injil', 'Zabur', 'Avesto'],
  'correct': 3,
  'explanation': 'Avesto — zardushtiylikning muqaddas kitobi.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Aleksandr Makedonskiyga qarshi kurashgan so‘g‘d sarkardasi kim?',
  'options': ['Spitamen', 'Kanishka', 'Doro', 'Tomiris'],
  'correct': 0,
  'explanation': 'Spitamen miloddan avvalgi IV asrda Aleksandr bosqinchilariga qarshi kurashgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Kushon podsholigining mashhur hukmdori kim edi?',
  'options': ['Spitamen', 'Kanishka', 'Ismoil Somoniy', 'Mahmud G‘aznaviy'],
  'correct': 1,
  'explanation': 'Kanishka Kushon podsholigining eng mashhur hukmdorlaridan biri.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Buyuk Ipak yo‘li qaysi hududlarni bog‘lagan?',
  'options': ['Hindistonni Afrika bilan', 'Rossiyani Yaponiya bilan', 'Xitoyni Yevropa va O‘rta yer dengizi bilan', 'Amerikani Yevropa bilan'],
  'correct': 2,
  'explanation': 'Ipak yo‘li Sharq va G‘arbni bog‘lagan, Movarounnahr shaharlari uning muhim bekatlari bo‘lgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Chingizxon qo‘shinlari Movarounnahrga qaysi yilda bostirib kirgan?',
  'options': ['1137-yil', '1245-yil', '1370-yil', '1219-yil'],
  'correct': 3,
  'explanation': 'Chingizxon 1219–1221-yillarda Xorazmshohlar davlati va Movarounnahrga yurish qilgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Jaloliddin Manguberdi mo‘g‘ullar bilan 1221-yilda qaysi daryo bo‘yida jang qilgan?',
  'options': ['Sind (Hind) daryosi', 'Sirdaryo', 'Amudaryo', 'Zarafshon'],
  'correct': 0,
  'explanation': 'Sind daryosi bo‘yidagi jangda Jaloliddin Manguberdi mo‘g‘ullarga qattiq qarshilik ko‘rsatgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Shayboniylar davlatiga kim asos solgan?',
  'options': ['Abdulla Xon II', 'Muhammad Shayboniyxon', 'Shohmurod', 'Shohruxbiy'],
  'correct': 1,
  'explanation': 'Muhammad Shayboniyxon 1500-yilda Samarqandni egallab, Shayboniylar davlatini tuzgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Hirotda hukmronlik qilgan va Navoiyning do‘sti bo‘lgan temuriy hukmdor kim?',
  'options': ['Mirzo Ulug‘bek', 'Abu Said', 'Husayn Boyqaro', 'Bobur'],
  'correct': 2,
  'explanation': 'Husayn Boyqaro 1469–1506-yillarda Hirotda hukmronlik qilgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Buxoro amirligida hokimiyat qaysi sulola qo‘lida bo‘lgan?',
  'options': ['Ming', 'Shayboniylar', 'Somoniylar', 'Mang‘itlar'],
  'correct': 3,
  'explanation': 'Buxoro amirligini 1785-yildan mang‘itlar sulolasi boshqargan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Qo‘qon xonligiga qaysi sulola asos solgan?',
  'options': ['Ming sulolasi', 'Mang‘itlar', 'Qo‘ng‘irotlar', 'Shayboniylar'],
  'correct': 0,
  'explanation': 'Qo‘qon xonligi 1709-yilda Shohruxbiy (Ming sulolasi) tomonidan tashkil etilgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Xiva xonligini 1804-yildan qaysi sulola boshqargan?',
  'options': ['Ming', 'Qo‘ng‘irotlar', 'Mang‘itlar', 'Temuriylar'],
  'correct': 1,
  'explanation': 'Xivada XIX asrda hokimiyat Qo‘ng‘irotlar sulolasi qo‘lida bo‘lgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Toshkent Rossiya imperiyasi tomonidan qaysi yilda bosib olingan?',
  'options': ['1850-yil', '1876-yil', '1865-yil', '1898-yil'],
  'correct': 2,
  'explanation': 'Toshkent 1865-yilda general Chernyayev boshchiligidagi qo‘shin tomonidan bosib olingan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Turkiston general-gubernatorligi qaysi yilda tashkil etilgan?',
  'options': ['1865-yil', '1876-yil', '1917-yil', '1867-yil'],
  'correct': 3,
  'explanation': 'Turkiston general-gubernatorligi 1867-yilda tuzilgan, uning birinchi boshlig‘i K. fon Kaufman bo‘lgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': '1898-yilda Farg‘ona vodiysida bo‘lgan qo‘zg‘olon rahbari kim edi?',
  'options': ['Dukchi Eshon', 'Sherali Xon', 'Behbudiy', 'Fitrat'],
  'correct': 0,
  'explanation': '1898-yilgi Andijon qo‘zg‘olonini Dukchi Eshon boshlagan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': '1916-yilgi mustamlakachilikka qarshi qo‘zg‘olon qaysi shaharda boshlangan?',
  'options': ['Buxoro', 'Jizzax', 'Xiva', 'Termiz'],
  'correct': 1,
  'explanation': '1916-yil iyulida Jizzaxda katta xalq qo‘zg‘oloni boshlangan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': '“Padarkush” dramasini kim yozgan?',
  'options': ['Abdulla Qodiriy', 'Hamza', 'Mahmudxo‘ja Behbudiy', 'Cho‘lpon'],
  'correct': 2,
  'explanation': 'Behbudiyning “Padarkush” (1911) dramasi o‘zbek dramaturgiyasining ilk namunasi sanaladi.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': '“Turkiy Guliston yohud axloq” asarining muallifi, jadid ma’rifatparvari kim?',
  'options': ['Munavvarqori', 'Fitrat', 'Sadriddin Ayniy', 'Abdulla Avloniy'],
  'correct': 3,
  'explanation': 'Abdulla Avloniy — jadidchilik harakatining yirik namoyandasi.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Turkiston Muxtoriyati 1917-yilda qaysi shaharda e’lon qilingan?',
  'options': ['Qo‘qon', 'Toshkent', 'Samarqand', 'Buxoro'],
  'correct': 0,
  'explanation': 'Turkiston Muxtoriyati 1917-yil noyabrida Qo‘qonda e’lon qilingan (Qo‘qon muxtoriyati).'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'O‘zbekiston SSR qaysi yilda tashkil topgan?',
  'options': ['1917-yil', '1924-yil', '1936-yil', '1941-yil'],
  'correct': 1,
  'explanation': 'O‘zbekiston SSR 1924-yilda milliy-hududiy chegaralanish natijasida tuzilgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'O‘zbekiston poytaxti qaysi yili Samarqanddan Toshkentga ko‘chirilgan?',
  'options': ['1924-yil', '1936-yil', '1930-yil', '1947-yil'],
  'correct': 2,
  'explanation': '1930-yilda respublika poytaxti Samarqanddan Toshkentga ko‘chirilgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Sovet Ittifoqi Ikkinchi jahon urushiga qaysi sanada tortilgan?',
  'options': ['1939-yil 1-sentabr', '1945-yil 9-may', '1940-yil 15-avgust', '1941-yil 22-iyun'],
  'correct': 3,
  'explanation': 'Germaniya SSSRga 1941-yil 22-iyunda hujum qilgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Toshkentda halokatli zilzila qaysi yili bo‘lgan?',
  'options': ['1966-yil', '1948-yil', '1975-yil', '1989-yil'],
  'correct': 0,
  'explanation': 'Toshkent zilzilasi 1966-yil 26-aprelda sodir bo‘lgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'O‘zbek tiliga davlat tili maqomi qaysi yilda berilgan?',
  'options': ['1991-yil', '1989-yil', '1978-yil', '1992-yil'],
  'correct': 1,
  'explanation': '“Davlat tili haqida”gi qonun 1989-yil 21-oktabrda qabul qilingan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'O‘zbekiston Mustaqillik kuni qachon nishonlanadi?',
  'options': ['31-avgust', '8-dekabr', '1-sentabr', '21-mart'],
  'correct': 2,
  'explanation': '1991-yil 31-avgustda mustaqillik e’lon qilingan, bayram 1-sentabrda nishonlanadi.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'O‘zbekiston Respublikasi Konstitutsiyasi qachon qabul qilingan?',
  'options': ['1991-yil 1-sentabr', '1993-yil 2-iyul', '1994-yil 1-iyul', '1992-yil 8-dekabr'],
  'correct': 3,
  'explanation': 'Konstitutsiya 1992-yil 8-dekabrda qabul qilingan, shu kun Konstitutsiya kuni.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'O‘zbekiston davlat bayrog‘i qaysi yili tasdiqlangan?',
  'options': ['1991-yil 18-noyabr', '1992-yil 2-iyul', '1991-yil 1-sentabr', '1992-yil 8-dekabr'],
  'correct': 0,
  'explanation': 'Davlat bayrog‘i 1991-yil 18-noyabrda tasdiqlangan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'O‘zbekiston davlat gerbi qaysi sanada qabul qilingan?',
  'options': ['1991-yil 18-noyabr', '1992-yil 2-iyul', '1992-yil 10-dekabr', '1994-yil 1-iyul'],
  'correct': 1,
  'explanation': 'Davlat gerbi 1992-yil 2-iyulda qabul qilingan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'O‘zbekiston davlat madhiyasi qaysi yili tasdiqlangan?',
  'options': ['1991-yil', '1994-yil', '1992-yil', '1996-yil'],
  'correct': 2,
  'explanation': 'Davlat madhiyasi 1992-yil 10-dekabrda tasdiqlangan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Milliy valyuta — so‘m qaysi yili to‘liq muomalaga kiritilgan?',
  'options': ['1991-yil', '1992-yil', '1998-yil', '1994-yil'],
  'correct': 3,
  'explanation': 'So‘m 1994-yil 1-iyuldan to‘liq muomalaga kiritilgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'O‘zbekiston BMTga qaysi yilda a’zo bo‘lgan?',
  'options': ['1992-yil', '1991-yil', '1995-yil', '1998-yil'],
  'correct': 0,
  'explanation': 'O‘zbekiston 1992-yil 2-martda BMT a’zosi bo‘lgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'O‘zbekiston Respublikasining birinchi Prezidenti kim?',
  'options': ['Shavkat Mirziyoyev', 'Islom Karimov', 'Abdulla Oripov', 'Mirzo Ulug‘bek'],
  'correct': 1,
  'explanation': 'Islom Karimov 1991–2016-yillarda mamlakat Prezidenti bo‘lgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Shavkat Mirziyoyev qaysi yilda O‘zbekiston Prezidenti etib saylangan?',
  'options': ['2010-yil', '2013-yil', '2016-yil', '2019-yil'],
  'correct': 2,
  'explanation': 'Mirziyoyev 2016-yil dekabrida Prezident etib saylangan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Navro‘z bayrami qaysi sanada nishonlanadi?',
  'options': ['1-sentabr', '8-dekabr', '1-yanvar', '21-mart'],
  'correct': 3,
  'explanation': 'Navro‘z — bahor va yangi yil bayrami, 21-martda nishonlanadi.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Registon maydonidagi uchta madrasa qaysilar?',
  'options': ['Ulug‘bek, Sherdor, Tillakori', 'Mir Arab, Kalon, Ko‘kaldosh', 'Xo‘ja Ahror, Shohi Zinda, Gur Amir', 'Poyi Kalon, Ark, Labi Hovuz'],
  'correct': 0,
  'explanation': 'Samarqand Registonida Ulug‘bek, Sherdor va Tillakori madrasalari joylashgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Bibixonim masjidi qaysi shaharda joylashgan?',
  'options': ['Buxoro', 'Samarqand', 'Toshkent', 'Xiva'],
  'correct': 1,
  'explanation': 'Bibixonim jome masjidini Amir Temur Hindiston yurishidan keyin Samarqandda qurdirgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Amir Temurning Oqsaroy saroyi qaysi shaharda qurilgan?',
  'options': ['Samarqand', 'Buxoro', 'Shahrisabz', 'Termiz'],
  'correct': 2,
  'explanation': 'Oqsaroy Temur tug‘ilgan joy — Shahrisabzda qurilgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Amir Temurning davlat boshqaruvi va harbiy san’atga oid asari qanday ataladi?',
  'options': ['“Zafarnoma”', '“Boburnoma”', '“Xamsa”', '“Temur tuzuklari”'],
  'correct': 3,
  'explanation': '“Temur tuzuklari” Temurning davlat boshqaruvi haqidagi qoidalarini o‘z ichiga oladi.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': '“Zafarnoma” asarida Amir Temur tarixini kim yozgan?',
  'options': ['Sharafiddin Ali Yazdiy', 'Alisher Navoiy', 'Ibn Arabshoh', 'Mirzo Ulug‘bek'],
  'correct': 0,
  'explanation': 'Sharafiddin Ali Yazdiy “Zafarnoma”da Amir Temur faoliyatini bayon etgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': '“Devonu lug‘otit turk” asarining muallifi kim?',
  'options': ['Yusuf Xos Hojib', 'Mahmud Qoshg‘ariy', 'Ahmad Yassaviy', 'Alisher Navoiy'],
  'correct': 1,
  'explanation': 'Mahmud Qoshg‘ariy XI asrda turkiy tillar lug‘ati — “Devonu lug‘otit turk”ni yaratgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': 'Amir Temur maqbarasi — Gur-i Amir qaysi shaharda joylashgan?',
  'options': ['Buxoro', 'Shahrisabz', 'Samarqand', 'Toshkent'],
  'correct': 2,
  'explanation': 'Gur-i Amir Samarqandda joylashgan, unda Amir Temur va temuriy shahzodalar dafn etilgan.'},
 {'subject': 'Tarix',
  'topic': 'O‘zbekiston tarixi',
  'level': 'orta',
  'question': '“Hikmat” she’rlar to‘plamining muallifi, turkiy tasavvuf shoiri kim?',
  'options': ['Mahmud Qoshg‘ariy', 'Yusuf Xos Hojib', 'Alisher Navoiy', 'Ahmad Yassaviy'],
  'correct': 3,
  'explanation': 'Ahmad Yassaviy “Hikmat” asari bilan turkiy tilda tasavvuf adabiyotiga asos solgan.'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Mehrobdan chayon” romanining muallifi kim?',
  'options': ['Cho‘lpon', 'Abdulla Qodiriy', 'G‘afur G‘ulom', 'Oybek'],
  'correct': 1,
  'explanation': '“Mehrobdan chayon” — o‘zbek romanchiligi asoschisi Abdulla Qodiriyning ikkinchi yirik asari.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Mehrobdan chayon” qaysi janrdagi asar?',
  'options': ['Doston', 'Hikoya', 'Roman', 'Drama'],
  'correct': 2,
  'explanation': 'Asar tarixiy roman bo‘lib, XIX asrdagi xon zamonlarini tasvirlaydi.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Mehrobdan chayon” romani birinchi marta qayerda va qachon bosilgan?',
  'options': ['1922-yil, Toshkentda', '1935-yil, Buxoroda', '1926-yil, Qo‘qonda', '1929-yil, Samarqandda'],
  'correct': 3,
  'explanation': 'Roman 1929-yilda Samarqandda nashr etilgan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Mehrobdan chayon” romanini Abdulla Qodiriy qachon yozib tugatgan?',
  'options': ['1928-yil fevralida', '1922-yil yanvarida', '1934-yil iyunida', '1926-yil dekabrida'],
  'correct': 0,
  'explanation': 'Muallif romanni 1928-yil 15-fevralda tugatgan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'Romanning bosh qahramoni kim?',
  'options': ['Otabek', 'Anvar', 'Sultonali', 'Qobil'],
  'correct': 1,
  'explanation': 'Anvar — romanning bosh qahramoni, Ra’noning sevgilisi.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'Ra’no kimning qizi?',
  'options': ['Mulla Abdurahmonning qizi', 'Xudoyorxonning qizi', 'Solih maxdumning qizi', 'Salim bo‘yoqchining qizi'],
  'correct': 2,
  'explanation': 'Ra’no — Solih maxdumning qizi va Anvarning sevgilisi.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'Solih maxdum romanda qanday kasb egasi?',
  'options': ['Bo‘yoqchi', 'Mirzaboshi', 'Qozi', 'Maktabdor domla (muallim, imom)'],
  'correct': 3,
  'explanation': 'Solih maxdum — maktabdor domla, uning yumoristik obrazi adib yutug‘i hisoblanadi.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'Romanda tasvirlangan Qo‘qon xoni kim?',
  'options': ['Xudoyorxon', 'Umarxon', 'Olimxon', 'Muhammad Alixon'],
  'correct': 0,
  'explanation': 'Romanda Qo‘qon xoni Xudoyorxon zamonidagi zulm va o‘zboshimchalik ko‘rsatilgan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'Anvarning do‘sti, uni qutqarish uchun Anvar xon huzuriga borgan qahramon kim?',
  'options': ['Nasim', 'Sultonali', 'Qobil', 'Abdurahmon'],
  'correct': 1,
  'explanation': 'Anvar do‘sti Sultonalini qutqarish uchun Xudoyorxon huzuriga kelgan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'Anvar romanda kimning o‘g‘li va kimning tarbiyasida bo‘lgan?',
  'options': ['Solih maxdumning o‘g‘li', 'Xudoyorxonning o‘g‘li', 'Salim bo‘yoqchining o‘g‘li, Solih maxdum asrandisi', 'Muhammad Rajabbekning o‘g‘li'],
  'correct': 2,
  'explanation': 'Anvar Salim bo‘yoqchining o‘g‘li bo‘lib, Solih maxdum tarbiyasida o‘sgan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Mehrobdan chayon” nomi kimlarga ishora qiladi?',
  'options': ['Xon saroyidagi hunarmandlarga', 'Dehqon va chorvadorlarga', 'Bozor savdogarlariga', 'Muqaddas dargohdan chiqqan ikkiyuzlamachi, munofiq kishilarga'],
  'correct': 3,
  'explanation': 'Nom muqaddas joy — mehrobdan chiqqan chayon kabi nomunosib munofiq ulamolarga ishora.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Mehrobdan chayon” romani asosida qaysi kinofilm yaratilgan?',
  'options': ['“Zulmatni tark etib”', '“Shum bola”', '“O‘tkan kunlar”', '“Mahallada duv-duv gap”'],
  'correct': 0,
  'explanation': 'Roman asosida “Zulmatni tark etib” kinofilmi suratga olingan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'Abdulla Qodiriyning birinchi romani qaysi?',
  'options': ['“Mehrobdan chayon”', '“O‘tkan kunlar”', '“Kecha va kunduz”', '“Obid ketmon”'],
  'correct': 1,
  'explanation': '“O‘tkan kunlar” Qodiriyning birinchi, “Mehrobdan chayon” ikkinchi romanidir.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Shum bola” qissasining muallifi kim?',
  'options': ['Abdulla Qahhor', 'O‘tkir Hoshimov', 'G‘afur G‘ulom', 'Abdulla Qodiriy'],
  'correct': 2,
  'explanation': '“Shum bola” — G‘afur G‘ulomning mashhur avtobiografik qissasi.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Shum bola” qissasi dastlab qaysi yilda e’lon qilingan?',
  'options': ['1926-yil', '1945-yil', '1961-yil', '1936-yil'],
  'correct': 3,
  'explanation': 'Qissa 1936-yilda e’lon qilingan, keyinchalik muallif uni qayta ishlagan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'Qissa dastlab qanday nom bilan nashr etilgan?',
  'options': ['“Dovdirash”', '“Yodgor”', '“Netay”', '“Tirik murda”'],
  'correct': 0,
  'explanation': 'Qissa 1936-yilda “Dovdirash” nomi bilan chiqqan, keyin “Shum bola” deb atalgan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Shum bola” voqealari qayerda kechadi?',
  'options': ['Samarqandda', 'Toshkent mahallalarida', 'Buxoroda', 'Xivada'],
  'correct': 1,
  'explanation': 'Asarda asr boshidagi Toshkent hayoti tasvirlangan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Shum bola” asari qaysi turga mansub?',
  'options': ['Tarixiy roman', 'Lirik doston', 'Avtobiografik xarakterdagi qissa', 'Sahna asari'],
  'correct': 2,
  'explanation': 'Asarda muallifning bolaligi va asr boshidagi Toshkent hayoti aks etgan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'Shum bolaning do‘sti kim?',
  'options': ['Anvar', 'Sultonali', 'Qobil', 'Omon'],
  'correct': 3,
  'explanation': 'Shum bolaning yaqin do‘sti Omon bo‘lib, ular birga turli ish va sarguzashtlarni boshdan kechirgan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'Omon va Shum bola qo‘ylarni qaysi bozorga haydab borishadi?',
  'options': ['Ko‘kterak bozori', 'Chorsu bozori', 'Eski Juva bozori', 'Samarqand darvozasi'],
  'correct': 0,
  'explanation': 'Epizodda bolalar qo‘ylarni Ko‘kterak bozoriga olib borishadi.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Shum bola” qissasi kimning tilidan hikoya qilinadi?',
  'options': ['Ona tilidan', 'Shum bolaning o‘z tilidan', 'Yozuvchi-kuzatuvchi tilidan', 'Omon tilidan'],
  'correct': 1,
  'explanation': 'Qahramon o‘z hayotini o‘zi hikoya qiladi.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'G‘afur G‘ulom qaysi shaharda tug‘ilgan?',
  'options': ['Samarqand', 'Namangan', 'Toshkent', 'Farg‘ona'],
  'correct': 2,
  'explanation': 'G‘afur G‘ulom 1903-yilda Toshkentda tug‘ilgan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'G‘afur G‘ulom qaysi yilda tug‘ilgan?',
  'options': ['1894-yil', '1913-yil', '1941-yil', '1903-yil'],
  'correct': 3,
  'explanation': 'G‘afur G‘ulom 1903–1966-yillarda yashagan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'G‘afur G‘ulomning 1931-yilda chiqqan birinchi she’riy to‘plami qanday ataladi?',
  'options': ['“Dinamo”', '“Tirik qo‘shiqlar”', '“Netay”', '“Shum bola”'],
  'correct': 0,
  'explanation': '“Dinamo” (1931) shoirning birinchi to‘plami, “Tirik qo‘shiqlar” 1932-yilda chiqqan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'Quyidagilardan qaysi biri G‘afur G‘ulomning asari?',
  'options': ['“Kecha va kunduz”', '“Netay”', '“Ikki eshik orasi”', '“Sariq devni minib”'],
  'correct': 1,
  'explanation': '“Netay” — G‘afur G‘ulomning hikoyasi; qolgan asarlar boshqa mualliflarniki.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Shum bola” qaysi nufuzli ro‘yxatga kiritilgan?',
  'options': ['Nobel adabiyot mukofoti nomzodlari', 'Jahon mumtoz romanlari ro‘yxati', 'BBCning “Barcha davrlarning 100 ta eng buyuk bolalar kitoblari” ro‘yxati', 'UNESCO dunyo merosi ro‘yxati'],
  'correct': 2,
  'explanation': 'Qissa BBC tuzgan eng buyuk bolalar kitoblari ro‘yxatidan o‘rin olgan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Dunyoning ishlari” qissasining muallifi kim?',
  'options': ['Pirimqul Qodirov', 'Said Ahmad', 'Xudoyberdi To‘xtaboyev', 'O‘tkir Hoshimov'],
  'correct': 3,
  'explanation': '“Dunyoning ishlari” — O‘tkir Hoshimovning mashhur qissasi.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Dunyoning ishlari” qanday tuzilgan?',
  'options': ['Katta-kichik novellalardan iborat', 'Yagona uzluksiz syujetdan', 'She’riy bandlardan', 'Sahna ko‘rinishlaridan'],
  'correct': 0,
  'explanation': 'Qissa katta-kichik novellalardan tashkil topgan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Dunyoning ishlari” qissasining asosiy mavzusi nima?',
  'options': ['Urush va qahramonlik', 'Ona va ona mehri', 'Xon zamonlaridagi zulm', 'Sayohat va sarguzasht'],
  'correct': 1,
  'explanation': 'Asarda ona timsoli markaziy o‘rin tutadi.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Dunyoning ishlari” qissasi qaysi yilda yozilgan?',
  'options': ['1962-yil', '1999-yil', '1982-yil', '2005-yil'],
  'correct': 2,
  'explanation': 'Qissa 1982-yilda e’lon qilingan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'Said Ahmad “Dunyoning ishlari” asarini nima deb atashni istagan?',
  'options': ['Roman', 'Ertak', 'Doston emas, hikoya', 'Qissa emas, doston'],
  'correct': 3,
  'explanation': 'Said Ahmad uni qissa emas, doston deb atashni istaganini aytgan: u qo‘shiqday o‘qiladi.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'O‘tkir Hoshimov qayerda tug‘ilgan?',
  'options': ['Toshkentda', 'Samarqandda', 'Andijonda', 'Buxoroda'],
  'correct': 0,
  'explanation': 'O‘tkir Hoshimov 1941-yilda Toshkentda tug‘ilgan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'O‘tkir Hoshimov qaysi yilda vafot etgan?',
  'options': ['1999-yil', '2013-yil', '2005-yil', '2020-yil'],
  'correct': 1,
  'explanation': 'Adib 2013-yil 24-mayda vafot etgan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'O‘tkir Hoshimovning 1962-yilda chiqqan birinchi kitobi qaysi?',
  'options': ['“Cho‘l havosi”', '“Bahor qaytmaydi”', '“Po‘lat chavandoz”', '“Qalbingga quloq sol”'],
  'correct': 2,
  'explanation': '“Po‘lat chavandoz” (1962) ocherklar to‘plami, “Cho‘l havosi” (1963) esa birinchi yirik badiiy asari.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'Quyidagilardan qaysi biri O‘tkir Hoshimovning asari?',
  'options': ['“Mehrobdan chayon”', '“Shum bola”', '“O‘tkan kunlar”', '“Ikki eshik orasi”'],
  'correct': 3,
  'explanation': '“Ikki eshik orasi” — Hoshimovning romani.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'O‘tkir Hoshimov qanday faxriy unvonga sazovor bo‘lgan?',
  'options': ['O‘zbekiston xalq yozuvchisi', 'Qahramon yozuvchi', 'Jahon adabiyoti akademigi', 'Xalq artisti'],
  'correct': 0,
  'explanation': 'Hoshimov O‘zbekiston xalq yozuvchisi unvoniga ega.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Dunyoning ishlari”dagi hikoyalardan biri qaysi?',
  'options': ['“Qalbingga quloq sol”', '“Tilla sirg‘a”', '“Bahor qaytmaydi”', '“Ikki eshik orasi”'],
  'correct': 1,
  'explanation': '“Tilla sirg‘a” “Dunyoning ishlari” qissasidan bir bob; boshqalari alohida asarlar.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Dunyoning ishlari” asosida nima yaratilgan?',
  'options': ['Balet', 'Opera', 'Kinofilm', 'Rasmlar albomi'],
  'correct': 2,
  'explanation': 'Qissa asosida suratga olingan film yillar davomida televizorda ko‘p marta namoyish etilgan.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': 'O‘tkir Hoshimovning 1963-yilda chiqqan, birinchi yirik badiiy asari hisoblangan qissasi qaysi?',
  'options': ['“Dunyoning ishlari”', '“Bahor qaytmaydi”', '“Po‘lat chavandoz”', '“Cho‘l havosi”'],
  'correct': 3,
  'explanation': '“Cho‘l havosi” (1963) Hoshimovning birinchi yirik badiiy asari hisoblanadi.',
  'emoji': '📚'},
 {'subject': 'Adabiyot',
  'topic': 'Badiiy asarlar',
  'level': 'orta',
  'question': '“Dunyoning ishlari” asari qaysi adabiy mukofot bilan taqdirlangan (1983)?',
  'options': ['Oybek nomidagi mukofot', 'Alisher Navoiy mukofoti', 'Lenin mukofoti', 'Behbudiy mukofoti'],
  'correct': 0,
  'explanation': 'Qissa uchun 1983-yilda Oybek nomidagi adabiy mukofot berilgan.',
  'emoji': '📚'}]


# ===================== yangi fanlar: Ona tili va Informatika =====================
NEW_QUESTIONS = [{'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'oson',
  'question': 'Qaysi qatorda faqat unli tovushlar berilgan?',
  'options': ['b, d, g, k', 'a, m, o, n', 'a, o, u, i', 'i, r, e, l'],
  'correct': 2,
  'explanation': 'Unlilar: a, o, u, e, i, o‘.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'oson',
  'question': '«Kitob» so‘zida nechta bo‘g‘in bor?',
  'options': ['4', '3', '1', '2'],
  'correct': 3,
  'explanation': 'Ki-tob — ikki bo‘g‘in.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'oson',
  'question': '«Maktabimiz» so‘zida nechta bo‘g‘in bor?',
  'options': ['3', '4', '2', '5'],
  'correct': 1,
  'explanation': 'Mak-ta-bi-miz.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'oson',
  'question': '«Ona» so‘zida nechta tovush bor?',
  'options': ['3', '2', '4', '5'],
  'correct': 0,
  'explanation': 'O-n-a.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'oson',
  'question': 'So‘roq gap oxiriga qaysi tinish belgisi qo‘yiladi?',
  'options': ['So‘roq belgisi', 'Undov belgisi', 'Nuqta', 'Vergul'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'oson',
  'question': 'Gap qanday harf bilan boshlanadi?',
  'options': ['Kichik harf bilan', 'Tire bilan', 'Qavs bilan', 'Bosh harf bilan'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'oson',
  'question': 'Qaysi so‘z bosh harf bilan yoziladi?',
  'options': ['daryo', 'tog‘', 'Toshkent', 'shahar'],
  'correct': 2,
  'explanation': 'Atoqli otlar bosh harf bilan yoziladi.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'oson',
  'question': 'Qaysi qatorda faqat undosh tovushlar berilgan?',
  'options': ['d, e, k, m', 'b, d, k, m', 'b, o, k, m', 'u, d, k, m'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'oson',
  'question': 'Tovushlar qanday ikki guruhga bo‘linadi?',
  'options': ['Unli va undosh', 'Bosh va kichik', 'Uzun va qisqa', 'Katta va kichik'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'oson',
  'question': '«Tong» so‘zi oxirida qaysi harf birikmasi bor?',
  'options': ['g‘', 'ng', 'sh', 'ch'],
  'correct': 1,
  'explanation': '«ng» bitta tovushni bildiradi.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'orta',
  'question': 'Qaysi so‘zda tutuq belgisi (’) yoziladi?',
  'options': ['kitob', 'maktab', 'ma’lumot', 'daftar'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'orta',
  'question': '«Sh» va «ch» harf birikmalari nechta tovushni bildiradi?',
  'options': ['Ikkitadan', 'Uchtadan', 'Hech qaysini', 'Bittadan'],
  'correct': 3,
  'explanation': 'Har biri bitta tovush.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'orta',
  'question': 'Qaysi qatorda faqat jarangsiz undoshlar berilgan?',
  'options': ['b, d, g, z', 'p, d, k, s', 't, g, k, z', 'p, t, k, s'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'orta',
  'question': 'Qaysi qatorda faqat jarangli undoshlar berilgan?',
  'options': ['d, k, g, s', 'b, t, g, z', 'b, d, g, z', 'p, t, k, s'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'orta',
  'question': '«Kitobxona» so‘zi qaysi variantda to‘g‘ri bo‘g‘inlarga ajratilgan?',
  'options': ['ki-tob-xo-na', 'ki-to-bxo-na', 'kito-bxo-na', 'kit-ob-xo-na'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'orta',
  'question': 'Qaysi gapda tinish belgisi to‘g‘ri qo‘yilgan?',
  'options': ['Ali kitobni olib kel,', 'Ali, kitobni olib kel.', 'Ali. kitobni olib kel.', 'Ali kitobni, olib kel.'],
  'correct': 1,
  'explanation': 'Murojaat vergul bilan ajratiladi.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'orta',
  'question': 'Qaysi so‘zda bo‘g‘in soni to‘rtta?',
  'options': ['kitoblar', 'daftar', 'o‘qituvchi', 'maktab'],
  'correct': 2,
  'explanation': 'O‘-qi-tuv-chi.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'orta',
  'question': 'Imlosi to‘g‘ri bo‘lgan so‘zni toping.',
  'options': ['ojoyib', 'ajayib', 'ajoyip', 'ajoyib'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'orta',
  'question': 'Qaysi variantda xatosiz yozilgan so‘z berilgan?',
  'options': ['samalyod', 'samolyot', 'samolyod', 'samalyot'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'orta',
  'question': 'Qaysi so‘zning yozilishida xato yo‘q?',
  'options': ['mehmon', 'mehman', 'mexmon', 'mexman'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'qiyin',
  'question': 'Qaysi so‘z to‘g‘ri yozilgan?',
  'options': ['muallem', 'mo‘allim', 'muallim', 'mualim'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'qiyin',
  'question': 'Imlosi to‘g‘ri bo‘lgan so‘zni toping.',
  'options': ['mutaxassiz', 'mutaxassis', 'mutahassis', 'mutaxasis'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'qiyin',
  'question': 'Qaysi juft so‘z to‘g‘ri yozilgan?',
  'options': ['ota-ona', 'otaona', 'ota ona', 'ota—ona'],
  'correct': 0,
  'explanation': 'Juft so‘zlar chiziqcha bilan yoziladi.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'qiyin',
  'question': 'Qaysi so‘zda ikki unli yonma-yon kelgan?',
  'options': ['daftar', 'kitob', 'maktab', 'shoir'],
  'correct': 3,
  'explanation': 'Sho-ir: «o» va «i» yonma-yon.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'qiyin',
  'question': 'Qaysi so‘zda undoshlar unlilardan ko‘p?',
  'options': ['uzum', 'oila', 'ona', 'maktab'],
  'correct': 3,
  'explanation': 'Maktab: 4 undosh, 2 unli.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'qiyin',
  'question': '«Chilonzor» so‘zida nechta tovush bor?',
  'options': ['7', '8', '9', '10'],
  'correct': 1,
  'explanation': '«ch» bitta tovush: ch-i-l-o-n-z-o-r.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'qiyin',
  'question': '«Tong» so‘zida nechta harf va nechta tovush bor?',
  'options': ['4 ta harf, 3 ta tovush', '4 ta harf, 4 ta tovush', '3 ta harf, 3 ta tovush', '3 ta harf, 4 ta tovush'],
  'correct': 0,
  'explanation': '«ng» — ikki harf, bitta tovush.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'qiyin',
  'question': 'Qaysi variantda xatosiz yozilgan so‘z berilgan?',
  'options': ['o‘qivchi', 'o‘kuvchi', 'o‘quvchi', 'oquvchi'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'qiyin',
  'question': 'Qaysi so‘zning yozilishida xato yo‘q?',
  'options': ['tarbiya', 'tarbiyya', 'tarbia', 'tarbeya'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Fonetika va imlo',
  'level': 'qiyin',
  'question': 'To‘g‘ri yozilgan so‘zni belgilang.',
  'options': ['halqaro', 'xalqoro', 'xalkaro', 'xalqaro'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'oson',
  'question': '«Kim? Nima?» so‘rog‘iga javob bo‘ladigan so‘z turkumi qaysi?',
  'options': ['Fe’l', 'Ot', 'Sifat', 'Son'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'oson',
  'question': '«Qanday? Qanaqa?» so‘rog‘iga javob bo‘ladigan so‘z turkumi qaysi?',
  'options': ['Son', 'Ot', 'Sifat', 'Olmosh'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'oson',
  'question': '«Nima qildi?» so‘rog‘iga javob bo‘ladigan so‘z turkumi qaysi?',
  'options': ['Ot', 'Fe’l', 'Son', 'Sifat'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'oson',
  'question': '«Nechta? Necha?» so‘rog‘iga javob bo‘ladigan so‘z turkumi qaysi?',
  'options': ['Son', 'Sifat', 'Ot', 'Fe’l'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'oson',
  'question': 'Qaysi so‘z ot?',
  'options': ['uchinchi', 'chiroyli', 'daftar', 'yozdi'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'oson',
  'question': 'Qaysi so‘z sifat?',
  'options': ['yugurdi', 'uchta', 'kitob', 'baland'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Ona tili', 'emoji': '🇺🇿', 'topic': 'So‘z turkumlari', 'level': 'oson', 'question': 'Qaysi so‘z fe’l?', 'options': ['ikki', 'kitob', 'oq', 'o‘qidi'], 'correct': 3, 'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'oson',
  'question': '«Men, sen, u» qaysi so‘z turkumiga kiradi?',
  'options': ['Ot', 'Olmosh', 'Fe’l', 'Son'],
  'correct': 1,
  'explanation': 'Kishilik olmoshlari.'},
 {'subject': 'Ona tili', 'emoji': '🇺🇿', 'topic': 'So‘z turkumlari', 'level': 'oson', 'question': 'Qaysi so‘z son?', 'options': ['o‘n', 'yashil', 'uchdi', 'gul'], 'correct': 0, 'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'oson',
  'question': '«Kitoblar» so‘zidagi «-lar» qo‘shimchasi nimani bildiradi?',
  'options': ['Kelishikni', 'Egalikni', 'Ko‘plikni', 'Zamonni'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'orta',
  'question': '«Maktabdan» so‘zi qaysi kelishikda?',
  'options': ['Tushum kelishigi', 'Jo‘nalish kelishigi', 'Qaratqich kelishigi', 'Chiqish kelishigi'],
  'correct': 3,
  'explanation': '«-dan» — chiqish kelishigi.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'orta',
  'question': '«Kitobni» so‘zi qaysi kelishikda?',
  'options': ['Tushum kelishigi', 'Bosh kelishik', 'O‘rin-payt kelishigi', 'Qaratqich kelishigi'],
  'correct': 0,
  'explanation': '«-ni» — tushum kelishigi.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'orta',
  'question': '«Uyga» so‘zi qaysi kelishikda?',
  'options': ['Tushum kelishigi', 'Jo‘nalish kelishigi', 'Chiqish kelishigi', 'Qaratqich kelishigi'],
  'correct': 1,
  'explanation': '«-ga» — jo‘nalish kelishigi.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'orta',
  'question': '«Daftarning» so‘zi qaysi kelishikda?',
  'options': ['Jo‘nalish kelishigi', 'Tushum kelishigi', 'Qaratqich kelishigi', 'O‘rin-payt kelishigi'],
  'correct': 2,
  'explanation': '«-ning» — qaratqich kelishigi.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'orta',
  'question': '«Bog‘da» so‘zi qaysi kelishikda?',
  'options': ['Chiqish kelishigi', 'Tushum kelishigi', 'Jo‘nalish kelishigi', 'O‘rin-payt kelishigi'],
  'correct': 3,
  'explanation': '«-da» — o‘rin-payt kelishigi.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'orta',
  'question': 'O‘zbek tilida nechta kelishik bor?',
  'options': ['5', '6', '4', '7'],
  'correct': 1,
  'explanation': 'Bosh, qaratqich, tushum, jo‘nalish, o‘rin-payt, chiqish.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'orta',
  'question': '«Eng chiroyli» birikmasi sifatning qaysi darajasiga kiradi?',
  'options': ['Orttirma daraja', 'Qiyosiy daraja', 'Oddiy daraja', 'Sifat darajasi emas'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'orta',
  'question': 'Fe’lning zamonlari qaysilar?',
  'options': ['Birlik, ko‘plik, juft', 'Bosh, qaratqich, tushum', 'O‘tgan, hozirgi, kelasi', 'Oson, o‘rta, qiyin'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'orta',
  'question': '«Yozmoq» fe’lning qaysi shakli?',
  'options': ['Harakat nomi', 'Sifatdosh', 'O‘tgan zamon', 'Buyruq mayli'],
  'correct': 0,
  'explanation': '«-moq» — harakat nomi qo‘shimchasi.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'orta',
  'question': '«Biz» olmoshi qaysi shaxs va sonda?',
  'options': ['2-shaxs, birlik', '3-shaxs, ko‘plik', '1-shaxs, birlik', '1-shaxs, ko‘plik'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'qiyin',
  'question': '«Ko‘rdim» so‘zi qaysi zamon va shaxs-sondagi fe’l?',
  'options': ['Hozirgi zamon, 1-shaxs birlik', 'O‘tgan zamon, 1-shaxs birlik', 'O‘tgan zamon, 2-shaxs birlik', 'Kelasi zamon, 1-shaxs birlik'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'qiyin',
  'question': 'Qaysi qo‘shimcha fe’l yasaydi?',
  'options': ['-chi', '-li', '-la', '-lik'],
  'correct': 2,
  'explanation': 'Masalan: ish → ishla.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'qiyin',
  'question': 'Qaysi qo‘shimcha ot yasaydi?',
  'options': ['-lan', '-ar', '-la', '-chi'],
  'correct': 3,
  'explanation': 'Masalan: paxta → paxtachi.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'qiyin',
  'question': 'Qaysi qo‘shimcha sifat yasaydi?',
  'options': ['-chi', '-lik', '-li', '-la'],
  'correct': 2,
  'explanation': 'Masalan: aql → aqlli.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'qiyin',
  'question': '«Kitobim» so‘zidagi «-im» qo‘shimchasi qaysi?',
  'options': ['Kelishik qo‘shimchasi', 'Egalik qo‘shimchasi', 'Zamon qo‘shimchasi', 'Ko‘plik qo‘shimchasi'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'qiyin',
  'question': 'Qaysi so‘z sifatdosh?',
  'options': ['o‘qigan', 'o‘qib', 'o‘qish', 'o‘qi'],
  'correct': 0,
  'explanation': '«-gan» — sifatdosh qo‘shimchasi.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'qiyin',
  'question': '«O‘qib» so‘zi fe’lning qaysi shakli?',
  'options': ['Harakat nomi', 'Buyruq mayli', 'Sifatdosh', 'Ravishdosh'],
  'correct': 3,
  'explanation': '«-ib» — ravishdosh qo‘shimchasi.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'qiyin',
  'question': 'Sanoq son nimani bildiradi?',
  'options': ['Predmetning tartibini', 'Harakatni', 'Predmetning miqdorini', 'Belgini'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'qiyin',
  'question': '«Uchinchi» so‘zi qaysi son turiga kiradi?',
  'options': ['Sanoq son', 'Tartib son', 'Chama son', 'Kasr son'],
  'correct': 1,
  'explanation': '«-inchi» — tartib son yasaydi.'},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'So‘z turkumlari',
  'level': 'qiyin',
  'question': '«Ammo» so‘zi qaysi so‘z turkumiga kiradi?',
  'options': ['Bog‘lovchi', 'Undov', 'Ko‘makchi', 'Yuklama'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'oson',
  'question': '«Katta» so‘zining antonimi qaysi?',
  'options': ['kichik', 'uzun', 'baland', 'keng'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'oson',
  'question': '«Yaxshi» so‘zining antonimi qaysi?',
  'options': ['go‘zal', 'yomon', 'katta', 'yangi'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'oson',
  'question': '«Issiq» so‘zining antonimi qaysi?',
  'options': ['iliq', 'qaynoq', 'sovuq', 'mayin'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'oson',
  'question': '«Baland» so‘zining antonimi qaysi?',
  'options': ['katta', 'yo‘g‘on', 'uzun', 'past'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'oson',
  'question': '«Chiroyli» so‘zining sinonimi qaysi?',
  'options': ['go‘zal', 'yomon', 'katta', 'xunuk'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'oson',
  'question': '«Dono» so‘zining sinonimi qaysi?',
  'options': ['dangasa', 'aqlli', 'qo‘rqoq', 'ahmoq'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'oson',
  'question': '«Olim» so‘zi qanday odamni bildiradi?',
  'options': ['Quruvchini', 'Haydovchini', 'Ilm egasini', 'Dehqonni'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'oson',
  'question': 'Ma’nodosh so‘zlar nima deyiladi?',
  'options': ['Omonimlar', 'Paronimlar', 'Antonimlar', 'Sinonimlar'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'oson',
  'question': 'Zid ma’noli so‘zlar nima deyiladi?',
  'options': ['Sinonimlar', 'Antonimlar', 'Paronimlar', 'Omonimlar'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'oson',
  'question': '«Tez» so‘zining antonimi qaysi?',
  'options': ['darhol', 'chaqqon', 'shoshilinch', 'sekin'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'orta',
  'question': 'Shakli bir, ma’nosi har xil so‘zlar nima deyiladi?',
  'options': ['Antonimlar', 'Paronimlar', 'Omonimlar', 'Sinonimlar'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'orta',
  'question': 'Qaysi gapda «o‘t» so‘zi «olov» ma’nosida?',
  'options': ['Uyda o‘t yonib turibdi.', 'Safdan o‘t, ukam.', 'Dalada o‘t o‘sib yotibdi.', 'Sigir o‘t yemoqda.'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'orta',
  'question': '«Tez» so‘zining sinonimi qaysi?',
  'options': ['og‘ir', 'sekin', 'past', 'chaqqon'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'orta',
  'question': 'Xalq donoligini ixcham, o‘gitli shaklda ifodalovchi so‘z birikmasi nima deyiladi?',
  'options': ['Ertak', 'Doston', 'Maqol', 'Topishmoq'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'orta',
  'question': 'Qaysi qatorda faqat sinonimlar berilgan?',
  'options': ['go‘zal, chiroyli, ko‘rkam', 'issiq, sovuq, iliq', 'katta, kichik, uzun', 'yaxshi, yomon, zo‘r'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'orta',
  'question': 'Qaysi juftlik antonim?',
  'options': ['katta – ulkan', 'yorug‘ – qorong‘u', 'chiroyli – go‘zal', 'yorug‘ – ravshan'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'orta',
  'question': 'Frazeologik birikma nima?',
  'options': ['Yangi yasalgan so‘z', 'Bir so‘zdan iborat ibora', 'Ko‘chma ma’noli turg‘un birikma', 'Gapning bir bo‘lagi'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'orta',
  'question': '«Qo‘li ochiq» iborasi nimani bildiradi?',
  'options': ['Saxiy', 'Qo‘rqoq', 'Kasal', 'Dangasa'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'orta',
  'question': '«Og‘zi bo‘sh» iborasi qanday odamni bildiradi?',
  'options': ['Kam gapiradigan', 'Sirni saqlay olmaydigan', 'Kasal', 'Och qolgan'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'orta',
  'question': 'So‘zning o‘z, asl ma’nosi nima deyiladi?',
  'options': ['Shaxsiy ma’no', 'Qo‘shimcha ma’no', 'Ko‘chma ma’no', 'To‘g‘ri ma’no'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'qiyin',
  'question': 'Paronimlar qanday so‘zlar?',
  'options': ['Shakli bir, ma’nosi har xil so‘zlar', 'Talaffuzi o‘xshash, ma’nosi har xil so‘zlar', 'Ma’nosi o‘xshash so‘zlar', 'Ma’nosi qarama-qarshi so‘zlar'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'qiyin',
  'question': 'Eskirib, iste’moldan chiqqan so‘zlar nima deyiladi?',
  'options': ['Terminlar', 'Dialektizmlar', 'Arxaizmlar', 'Neologizmlar'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'qiyin',
  'question': 'Tilda yangi paydo bo‘lgan so‘zlar nima deyiladi?',
  'options': ['Neologizmlar', 'Arxaizmlar', 'Paronimlar', 'Omonimlar'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'qiyin',
  'question': 'Faqat ma’lum hududda ishlatiladigan so‘zlar nima deyiladi?',
  'options': ['Arxaizmlar', 'Terminlar', 'Neologizmlar', 'Dialektal (shevaga oid) so‘zlar'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'qiyin',
  'question': 'Fan yoki kasb sohasidagi aniq tushunchani bildiruvchi so‘z nima deyiladi?',
  'options': ['Termin', 'Sinonim', 'Dialektizm', 'Frazeologizm'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'qiyin',
  'question': 'Qaysi gapda «ko‘z» so‘zi ko‘chma ma’noda ishlatilgan?',
  'options': ['Ko‘zoynak ko‘zga taqiladi.', 'Bu masalaga ko‘z yumib bo‘lmaydi.', 'Bolaning ko‘zi og‘ridi.', 'U ko‘zini ochdi.'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'qiyin',
  'question': 'Qaysi so‘z omonim bo‘la oladi (ot — hayvon va ot — ism)?',
  'options': ['kitob', 'qalam', 'ot', 'daftar'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'qiyin',
  'question': 'Qaysi qatorda faqat antonim juftliklari berilgan?',
  'options': ['katta – ulkan, yaxshi – yaxshiroq', 'keng – katta, ochiq – ravshan', 'tor – kichik, yopiq – berk', 'keng – tor, ochiq – yopiq'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'qiyin',
  'question': '«Tilga olmoq» iborasining ma’nosi qaysi?',
  'options': ['Eslab o‘tmoq, zikr qilmoq', 'Yig‘lamoq', 'Tilini kesmoq', 'Gapirishdan to‘xtamoq'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Ona tili',
  'emoji': '🇺🇿',
  'topic': 'Leksika va ma’no',
  'level': 'qiyin',
  'question': '«Boshi osmonga yetdi» iborasining ma’nosi qaysi?',
  'options': ['Juda charchadi', 'Juda xursand bo‘ldi', 'Juda g‘azablandi', 'Baland bo‘yli bo‘ldi'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'oson',
  'question': 'Kompyuterning «miyasi» hisoblangan qurilma qaysi?',
  'options': ['Monitor', 'Sichqoncha', 'Klaviatura', 'Protsessor'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'oson',
  'question': 'Axborotni ekranga chiqaruvchi qurilma qaysi?',
  'options': ['Skaner', 'Klaviatura', 'Monitor', 'Sichqoncha'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'oson',
  'question': 'Matn kiritish uchun qaysi qurilma ishlatiladi?',
  'options': ['Klaviatura', 'Karnay', 'Monitor', 'Printer'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'oson',
  'question': 'Axborotni qog‘ozga chiqaruvchi qurilma qaysi?',
  'options': ['Mikrofon', 'Printer', 'Monitor', 'Skaner'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'oson',
  'question': 'Kursorni boshqaruvchi qurilma qaysi?',
  'options': ['Monitor', 'Printer', 'Karnay', 'Sichqoncha'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'oson',
  'question': 'Tovushni chiqaruvchi qurilma qaysi?',
  'options': ['Skaner', 'Mikrofon', 'Karnay', 'Klaviatura'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'oson',
  'question': 'Rasm yoki hujjatni kompyuterga kiritadigan qurilma qaysi?',
  'options': ['Printer', 'Karnay', 'Skaner', 'Monitor'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'oson',
  'question': 'Axborotning eng kichik birligi qaysi?',
  'options': ['Bit', 'Kilobayt', 'Bayt', 'Megabayt'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika', 'emoji': '💻', 'topic': 'Kompyuter asoslari', 'level': 'oson', 'question': '1 bayt nechta bitga teng?', 'options': ['4', '8', '16', '10'], 'correct': 1, 'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'oson',
  'question': 'Informatika fani nimani o‘rganadi?',
  'options': ['Faqat chizmachilikni', 'Faqat jonivorlar hayotini', 'Faqat til qoidalarini', 'Axborotni qayta ishlash va uzatishni'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'orta',
  'question': '1 kilobayt necha baytga teng?',
  'options': ['512', '100', '1000', '1024'],
  'correct': 3,
  'explanation': 'Maktab darsliklarida 1 KB = 1024 bayt.'},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'orta',
  'question': '1 megabayt nechta kilobaytga teng?',
  'options': ['1024', '1000 bayt', '8', '100'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'orta',
  'question': 'Kompyuter o‘chirilganda ma’lumotni saqlab qoladigan qurilma qaysi?',
  'options': ['Monitor', 'Qattiq disk', 'Videokarta', 'Operativ xotira (RAM)'],
  'correct': 1,
  'explanation': 'RAM o‘chganda tozalanadi.'},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'orta',
  'question': 'RAM nimani bildiradi?',
  'options': ['Videokarta', 'Elektr manbai', 'Operativ xotira', 'Qattiq disk'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'orta',
  'question': 'Operatsion tizim nima?',
  'options': ['Faqat antivirus', 'Kompyuterning korpusi', 'Kompyuter ishini boshqaruvchi asosiy dastur', 'Faqat o‘yin dasturi'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'orta',
  'question': 'Qaysi biri operatsion tizim?',
  'options': ['Chrome', 'Windows', 'Word', 'Excel'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'orta',
  'question': 'Qaysi dastur matn muharriri?',
  'options': ['Excel', 'Windows', 'Paint', 'Microsoft Word'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'orta',
  'question': 'Jadval bilan ishlash uchun qaysi dastur mo‘ljallangan?',
  'options': ['Microsoft Excel', 'Paint', 'Word', 'Notepad'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'orta',
  'question': 'Taqdimot (slayd) yaratish uchun qaysi dastur ishlatiladi?',
  'options': ['Paint', 'Excel', 'PowerPoint', 'Notepad'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'orta',
  'question': '«.txt» kengaytmali fayl qanday fayl?',
  'options': ['Matn fayli', 'Video fayl', 'Audio fayl', 'Rasm fayli'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'qiyin',
  'question': 'Ikkilik sanoq sistemasidagi 101 soni o‘nlik sistemada nechaga teng?',
  'options': ['6', '5', '3', '7'],
  'correct': 1,
  'explanation': '1·4 + 0·2 + 1·1 = 5.'},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'qiyin',
  'question': 'Ikkilikdagi 1010 soni o‘nlikda nechaga teng?',
  'options': ['5', '12', '8', '10'],
  'correct': 3,
  'explanation': '8 + 2 = 10.'},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'qiyin',
  'question': 'O‘nlikdagi 7 soni ikkilik sistemada qanday yoziladi?',
  'options': ['111', '110', '101', '1000'],
  'correct': 0,
  'explanation': '4 + 2 + 1 = 7.'},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'qiyin',
  'question': 'O‘nlikdagi 8 soni ikkilik sistemada qanday yoziladi?',
  'options': ['1001', '1000', '111', '100'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'qiyin',
  'question': '2 gigabayt necha megabaytga teng?',
  'options': ['4096', '2000', '1024', '2048'],
  'correct': 3,
  'explanation': '2 · 1024 = 2048.'},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'qiyin',
  'question': 'Quyidagilardan qaysi biri eng katta hajm birligi?',
  'options': ['Gigabayt', 'Megabayt', 'Terabayt', 'Kilobayt'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'qiyin',
  'question': 'CPU qisqartmasi nimani bildiradi?',
  'options': ['Markaziy protsessor', 'Quvvat bloki', 'Videokarta', 'Operativ xotira'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'qiyin',
  'question': 'Qaysi kengaytma odatda bajariladigan dasturga tegishli?',
  'options': ['.mp3', '.exe', '.jpg', '.txt'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'qiyin',
  'question': 'ASCII jadvali nimani kodlaydi?',
  'options': ['Faqat raqamlarni', 'Tovushlarni', 'Belgilarni', 'Ranglarni'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Kompyuter asoslari',
  'level': 'qiyin',
  'question': '3 bit yordamida nechta turli qiymatni kodlash mumkin?',
  'options': ['9', '6', '3', '8'],
  'correct': 3,
  'explanation': '2³ = 8.'},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'oson',
  'question': 'Internet nima?',
  'options': ['Dasturlash tili', 'Butun dunyo kompyuter tarmoqlarining birlashmasi', 'Bitta kompyuter', 'Printer turi'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'oson',
  'question': 'Internetdagi saytlarni ko‘rish uchun qaysi dastur ishlatiladi?',
  'options': ['Brauzer', 'Printer', 'Skaner', 'Monitor'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'oson',
  'question': 'Qaysi biri brauzer?',
  'options': ['Word', 'Paint', 'Google Chrome', 'Windows'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'oson',
  'question': 'Qaysi biri qidiruv tizimi?',
  'options': ['Word', 'Paint', 'Excel', 'Google'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'oson',
  'question': 'Elektron pochta manzilida qaysi belgi albatta bo‘ladi?',
  'options': ['@', '#', '$', '%'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'oson',
  'question': 'Parol nima uchun kerak?',
  'options': ['Tezlikni oshirish uchun', 'Rasm chizish uchun', 'Chiroyli ko‘rinish uchun', 'Hisobni himoya qilish uchun'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'oson',
  'question': 'Qaysi parol eng kuchli?',
  'options': ['Tug‘ilgan yilingiz', 'Harf, raqam va belgilar aralash, uzun parol', '12345', 'Faqat ismingiz'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'oson',
  'question': 'Parolni kimga aytish mumkin?',
  'options': ['Hammaga', 'Notanishlarga', 'Hech kimga', 'Do‘stlarga'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'oson',
  'question': 'Kompyuter virusi nima?',
  'options': ['Monitor qismi', 'Brauzer turi', 'Foydali o‘yin', 'Zarar yetkazuvchi zararli dastur'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'oson',
  'question': 'Virusdan himoya qiluvchi dastur qaysi?',
  'options': ['Paint', 'Skaner', 'Antivirus', 'Brauzer'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'orta',
  'question': 'WWW qisqartmasi nimani bildiradi?',
  'options': ['World Wide Wire', 'World Wide Web', 'Wide World Web', 'Web World Window'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'orta',
  'question': 'URL nima?',
  'options': ['Veb-sahifaning internetdagi manzili', 'Parol turi', 'Antivirus nomi', 'Fayl turi'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'orta',
  'question': 'Wi-Fi nima?',
  'options': ['Printer turi', 'Qattiq disk turi', 'Simsiz tarmoq texnologiyasi', 'Dasturlash tili'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'orta',
  'question': 'Fishing (phishing) nima?',
  'options': ['Antivirus turi', 'Aldov yo‘li bilan maxfiy ma’lumotni qo‘lga kiritish', 'Tezlikni oshirish usuli', 'Baliq ovlash dasturi'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'orta',
  'question': 'Notanish odam yuborgan havolaga kirish kerakmi?',
  'options': ['Yo‘q, xavfli bo‘lishi mumkin', 'Ha, har doim', 'Ha, parol bilan', 'Faqat kechasi'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'orta',
  'question': 'Ikki bosqichli autentifikatsiya nima?',
  'options': ['Parolni ikki marta yozish', 'Ikkita brauzer ishlatish', 'Ikkita antivirus o‘rnatish', 'Kirishda paroldan tashqari qo‘shimcha tasdiqlash'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'orta',
  'question': 'Spam nima?',
  'options': ['Fayl turi', 'Antivirus dasturi', 'So‘ralmagan ommaviy xabarlar', 'Tarmoq kabeli'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'orta',
  'question': '«HTTPS» dagi «S» harfi nimani bildiradi?',
  'options': ['Server', 'Secure (xavfsiz)', 'Site', 'Speed'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'orta',
  'question': 'Qaysi biri ijtimoiy tarmoq?',
  'options': ['Instagram', 'Paint', 'Word', 'Excel'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'orta',
  'question': 'Shaxsiy ma’lumotlarni internetda qanday e’lon qilish kerak?',
  'options': ['Manzilni hammaga aytish', 'Hammasini e’lon qilish', 'Parolni ham yozish', 'Ehtiyotkorlik bilan, keraksiz bo‘lsa e’lon qilmaslik'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'qiyin',
  'question': 'IP-manzil nima?',
  'options': ['Dasturlash tili', 'Brauzer nomi', 'Tarmoqdagi qurilmaning noyob raqamli manzili', 'Parol turi'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'qiyin',
  'question': 'DNS ning vazifasi nima?',
  'options': ['Domen nomini IP-manzilga aylantirish', 'Viruslarni o‘chirish', 'Parolni shifrlash', 'Fayllarni siqish'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'qiyin',
  'question': 'Veb-sahifalarni uzatishda qaysi protokol ishlatiladi?',
  'options': ['SMTP', 'HTTP', 'FTP', 'POP3'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'qiyin',
  'question': 'Elektron pochta yuborishda qaysi protokol ishlatiladi?',
  'options': ['FTP', 'HTTP', 'HTML', 'SMTP'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'qiyin',
  'question': 'HTML nima?',
  'options': ['Veb-sahifalarni belgilash tili', 'Antivirus', 'Qidiruv tizimi', 'Operatsion tizim'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'qiyin',
  'question': 'Shifrlash (kriptografiya) maqsadi nima?',
  'options': ['Rasmni chiroyli qilish', 'Tezlikni oshirish', 'Faylni kichraytirish', 'Ma’lumotni ruxsatsiz o‘qishdan himoyalash'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'qiyin',
  'question': 'Brandmauer (firewall) vazifasi nima?',
  'options': ['Rasm chizish', 'Tovush yozish', 'Tarmoq trafigini nazorat qilib himoyalash', 'Matn yozish'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'qiyin',
  'question': 'Troyan dasturi qanday ishlaydi?',
  'options': ['Operatsion tizimni yangilaydi', 'Foydali ko‘rinib, yashirincha zarar yetkazadi', 'Faqat antivirus vazifasini bajaradi', 'Brauzerni tezlashtiradi'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'qiyin',
  'question': 'Qaysi zararli dastur tarmoq orqali o‘zini o‘zi ko‘paytiradi?',
  'options': ['Qidiruv tizimi', 'Antivirus', 'Kompyuter qurti (worm)', 'Brauzer'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Internet va xavfsizlik',
  'level': 'qiyin',
  'question': 'Bulutli saqlash (cloud) nima?',
  'options': ['Ma’lumotni internetdagi serverlarda saqlash', 'Qog‘ozga chop etish', 'Monitorda ko‘rsatish', 'Faqat diskda saqlash'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'oson',
  'question': 'Algoritm nima?',
  'options': ['Brauzer', 'Kompyuterning qismi', 'Parol turi', 'Masalani yechish uchun ketma-ket aniq buyruqlar'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'oson',
  'question': 'Algoritmni grafik tasvirlash usuli qaysi?',
  'options': ['Antivirus', 'Blok-sxema', 'Qidiruv tizimi', 'Parol'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'oson',
  'question': 'Dasturlash tili nima?',
  'options': ['Brauzer', 'Printer turi', 'Kompyuterga buyruq berish uchun til', 'Parol'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'oson',
  'question': 'Qaysi biri dasturlash tili?',
  'options': ['Word', 'Python', 'Paint', 'Excel'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'oson',
  'question': 'Dastur nima?',
  'options': ['Monitor turi', 'Qurilma', 'Sichqoncha', 'Kompyuter bajaradigan buyruqlar ketma-ketligi'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'oson',
  'question': 'Python’da ekranga chiqarish buyrug‘i qaysi?',
  'options': ['print()', 'input()', 'len()', 'int()'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'oson',
  'question': 'Python’da ma’lumot kiritish buyrug‘i qaysi?',
  'options': ['print()', 'input()', 'len()', 'range()'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'oson',
  'question': 'print(2 + 3) ekranga nimani chiqaradi?',
  'options': ['6', '2+3', '23', '5'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'oson',
  'question': 'Blok-sxemada boshlanish va tugash belgisi qaysi shakl?',
  'options': ['Uchburchak', 'To‘rtburchak', 'Oval', 'Romb'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'oson',
  'question': 'Blok-sxemada shart (tanlov) belgisi qaysi shakl?',
  'options': ['Romb', 'To‘rtburchak', 'Doira', 'Oval'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'orta',
  'question': 'Algoritm turlari: chiziqli, tarmoqlanuvchi va qaysi?',
  'options': ['Elektron', 'Tovushli', 'Rangli', 'Takrorlanuvchi (siklik)'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'orta',
  'question': 'Python’da «if» nima uchun ishlatiladi?',
  'options': ['Sonlarni qo‘shish uchun', 'Ekranni tozalash uchun', 'Shartni tekshirib, tarmoqlanish uchun', 'Faylni o‘chirish uchun'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'orta',
  'question': '«for» sikli nima uchun ishlatiladi?',
  'options': ['Amalni takrorlash uchun', 'Ekranni o‘chirish uchun', 'Fayl nomini o‘zgartirish uchun', 'Faqat shart tekshirish uchun'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'orta',
  'question': 'Python’da o‘zgaruvchi nima?',
  'options': ['Operator belgisi', 'Qiymat saqlovchi nomlangan xotira joyi', 'Faqat son turi', 'Dastur xatosi'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'orta',
  'question': 'x = 5; y = x + 2; print(y) natijasi nima?',
  'options': ['7', '52', '2', '5'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'orta',
  'question': 'Python’da izoh (kommentariy) qaysi belgi bilan boshlanadi?',
  'options': ['--', '#', '//', '/*'],
  'correct': 1,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'orta',
  'question': 'Python’da butun son turi qaysi?',
  'options': ['float', 'str', 'bool', 'int'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'orta',
  'question': 'Python’da matn turi qaysi?',
  'options': ['bool', 'float', 'str', 'int'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'orta',
  'question': "print(len('salom')) natijasi nima?",
  'options': ['1', '4', '5', '6'],
  'correct': 2,
  'explanation': '«salom» — 5 ta harf.'},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'orta',
  'question': 'for i in range(3): print(i) qaysi sonlarni chiqaradi?',
  'options': ['1, 2, 3', '0, 1, 2, 3', '1, 2', '0, 1, 2'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'qiyin',
  'question': 'Quyidagilardan qaysi biri algoritmning xossasi?',
  'options': ['Chekliligi (natijaviyligi)', 'Rangliligi', 'Ovozliligi', 'Elektr quvvati'],
  'correct': 0,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'qiyin',
  'question': 'print(10 // 3) natijasi nima?',
  'options': ['1', '3', '3.33', '4'],
  'correct': 1,
  'explanation': '«//» — butun qismli bo‘lish.'},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'qiyin',
  'question': 'print(10 % 3) natijasi nima?',
  'options': ['2', '1', '3', '0'],
  'correct': 1,
  'explanation': '«%» — bo‘lishdan qoldiq.'},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'qiyin',
  'question': 'print(2 ** 4) natijasi nima?',
  'options': ['16', '6', '24', '8'],
  'correct': 0,
  'explanation': '«**» — darajaga oshirish.'},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'qiyin',
  'question': "print('5' + '3') natijasi nima?",
  'options': ['35', '15', '53', '8'],
  'correct': 2,
  'explanation': 'Matnlar qo‘shilganda birlashadi.'},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'qiyin',
  'question': "print(int('7') + 3) natijasi nima?",
  'options': ['73', '7', 'Xato chiqadi', '10'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'qiyin',
  'question': 'while sikli qachon to‘xtaydi?',
  'options': ['Hech qachon to‘xtamaydi', 'Shart rost bo‘lganda', 'Shart yolg‘on (False) bo‘lganda', 'Bir marta bajarilgach'],
  'correct': 2,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'qiyin',
  'question': 'for i in range(1, 4): print(i) — nechta marta chop etadi?',
  'options': ['3', '1', '4', '2'],
  'correct': 0,
  'explanation': '1, 2, 3.'},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'qiyin',
  'question': 'x = 10; agar x > 5 bo‘lsa «A», aks holda «B» chiqarilsa, natija nima?',
  'options': ['AB', 'Hech narsa', 'B', 'A'],
  'correct': 3,
  'explanation': ''},
 {'subject': 'Informatika',
  'emoji': '💻',
  'topic': 'Algoritm va dasturlash',
  'level': 'qiyin',
  'question': '1 dan 5 gacha bo‘lgan sonlar yig‘indisi nechaga teng?',
  'options': ['20', '15', '10', '14'],
  'correct': 1,
  'explanation': '1+2+3+4+5 = 15.'}]

def build(config: Config, bot: Bot | None = None) -> tuple[Dispatcher, Bot, Database, Celebrator]:
    db = Database(config.db_path)
    seed(db)
    try:
        _added, _errs = import_questions(db, EXTRA_QUESTIONS, source="file:tarix_adabiyot")
        print(f"Qo'shimcha savollar: +{_added} ta, xatolar: {len(_errs)}", flush=True)
        _added2, _errs2 = import_questions(db, NEW_QUESTIONS, source="builtin:ona_tili_informatika")
        print(f"Ona tili va Informatika: +{_added2} ta, xatolar: {len(_errs2)}", flush=True)
        for _e in (_errs + _errs2)[:5]:
            print("  xato:", _e, flush=True)
    except Exception:  # noqa: BLE001
        logging.exception("Qo'shimcha savollar yuklanmadi")
    bot = bot or Bot(config.bot_token, default=DefaultBotProperties(parse_mode=ParseMode.HTML))
    try:
        gifs = ensure_fireworks() if USE_GIF else []
    except Exception:  # noqa: BLE001 — GIF yaratilmasa ham bot ishlayveradi (matnli effekt)
        logging.exception("Salyut GIF yaratilmadi")
        gifs = []
    celebrator = Celebrator(bot, db, config, gifs)
    dp = Dispatcher(quiz=QuizService(db), celebrator=celebrator, config=config)

    @dp.update.outer_middleware()
    async def _track(handler, event, data):
        m = event.message or (event.callback_query.message if event.callback_query else None)
        if m is not None:
            _STATE["chat"] = m.chat.id
        print("[update]", event.update_id, flush=True)
        return await handler(event, data)
    if router.parent_router is not None:  # build() qayta chaqirilganda (masalan, testlarda)
        router._parent_router = None
    dp.include_router(router)
    return dp, bot, db, celebrator


async def _start_health_server() -> web.AppRunner | None:
    """Render Web Service port so'raydi: PORT berilgan bo'lsagina kichik HTTP server ochamiz."""
    port = os.getenv("PORT")
    if not port:
        return None
    app = web.Application()

    async def ok(_request: web.Request) -> web.Response:
        return web.Response(text="OK")

    app.router.add_get("/", ok)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "0.0.0.0", int(port)).start()
    return runner


async def main() -> None:
    logging.basicConfig(level=logging.INFO, stream=sys.stdout, force=True,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    print("Bot ishga tushmoqda...", flush=True)
    config = Config.from_env()
    if not config.bot_token and TOKEN and not TOKEN.startswith("PUT_"):
        config.bot_token = TOKEN.strip()
    if not config.bot_token and os.path.exists("token.txt"):
        config.bot_token = open("token.txt").read().strip()
    if not config.bot_token:
        sys.exit("BOT_TOKEN topilmadi.")
    dp, bot, db, celebrator = build(config)
    print("Baza va savollar tayyor", flush=True)
    health = await _start_health_server()
    try:
        me = await bot.get_me()
        print(f"Telegramga ulandi: @{me.username}", flush=True)
        await bot.delete_webhook(drop_pending_updates=False)
        try:
            await celebrator.setup()
            await bot.set_my_commands([
                BotCommand(command="start", description="Bosh menyu"),
                BotCommand(command="test", description="Yangi test"),
                BotCommand(command="mistakes", description="Xatolarim ustida ishlash"),
                BotCommand(command="profile", description="Profil va umumiy ball"),
                BotCommand(command="history", description="Test tarixi"),
                BotCommand(command="help", description="Yordam"),
            ])
        except Exception:  # noqa: BLE001
            logging.exception("Buyruqlar menyusi o'rnatilmadi (bot baribir ishlaydi)")
        hb = asyncio.create_task(_heartbeat())
        try:
            import signal as _signal

            def _on_term(signame):
                print(f"SIGNAL {signame} keldi - server botni to'xtatmoqda", flush=True)

                async def _bye():
                    if _STATE["chat"]:
                        try:
                            await bot.send_message(_STATE["chat"], f"⚠️ Server botni to'xtatmoqda ({signame}). Xotira: {_rss_mb():.0f} MB")
                        except Exception:  # noqa: BLE001
                            pass
                    await dp.stop_polling()
                asyncio.get_running_loop().create_task(_bye())

            for _sn in ("SIGTERM", "SIGINT"):
                asyncio.get_running_loop().add_signal_handler(getattr(_signal, _sn), _on_term, _sn)
        except Exception:  # noqa: BLE001
            pass
        print("Polling boshlandi - botga /start yuboring", flush=True)
        await dp.start_polling(bot)
    finally:
        if health is not None:
            await health.cleanup()
        db.close()
        await bot.session.close()


if __name__ == "__main__":
    import time
    try:
        sys.stdout.reconfigure(line_buffering=True)
    except Exception:  # noqa: BLE001
        pass
    while True:
        try:
            asyncio.run(main())
            break
        except (KeyboardInterrupt, SystemExit):
            raise
        except BaseException as e:  # noqa: BLE001
            import traceback
            print("XATO:", repr(e), flush=True)
            traceback.print_exc(file=sys.stdout)
            sys.stdout.flush()
            print("5 soniyadan keyin qayta uriniladi...", flush=True)
            time.sleep(5)
