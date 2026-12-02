"""Synthetic RootsMagic 12-style .rmtree (SQLite) fixture for tests. Fictional people only."""

from __future__ import annotations

import sqlite3
from pathlib import Path

SCHEMA = """
CREATE TABLE ConfigTable (RecID INTEGER PRIMARY KEY, RecType INTEGER, Title TEXT, DataRec BLOB, UTCModDate FLOAT);
CREATE TABLE PersonTable (PersonID INTEGER PRIMARY KEY, UniqueID TEXT, Sex INTEGER, ParentID INTEGER, SpouseID INTEGER,
  Living INTEGER, IsPrivate INTEGER, Note BLOB, UTCModDate FLOAT);
CREATE TABLE NameTable (NameID INTEGER PRIMARY KEY, OwnerID INTEGER, Surname TEXT COLLATE RMNOCASE,
  Given TEXT COLLATE RMNOCASE, Prefix TEXT, Suffix TEXT, Nickname TEXT, NameType INTEGER, Date TEXT, SortDate BIGINT,
  IsPrimary INTEGER, IsPrivate INTEGER, BirthYear INTEGER, DeathYear INTEGER, UTCModDate FLOAT);
CREATE INDEX idxSurname ON NameTable (Surname COLLATE RMNOCASE);
CREATE TABLE FactTypeTable (FactTypeID INTEGER PRIMARY KEY, OwnerType INTEGER, Name TEXT COLLATE RMNOCASE,
  Abbrev TEXT, GedcomTag TEXT, UTCModDate FLOAT);
CREATE TABLE PlaceTable (PlaceID INTEGER PRIMARY KEY, PlaceType INTEGER, Name TEXT COLLATE RMNOCASE, Abbrev TEXT,
  Normalized TEXT, Latitude INTEGER, Longitude INTEGER, LatLongExact INTEGER, MasterID INTEGER, Note BLOB,
  Reverse TEXT, fsID INTEGER, anID INTEGER, UTCModDate FLOAT);
CREATE TABLE EventTable (EventID INTEGER PRIMARY KEY, EventType INTEGER, OwnerType INTEGER, OwnerID INTEGER,
  FamilyID INTEGER, PlaceID INTEGER, SiteID INTEGER, Date TEXT, SortDate BIGINT, IsPrimary INTEGER, IsPrivate INTEGER,
  Details TEXT, UTCModDate FLOAT);
CREATE TABLE FamilyTable (FamilyID INTEGER PRIMARY KEY, FatherID INTEGER, MotherID INTEGER, ChildID INTEGER,
  UTCModDate FLOAT);
CREATE TABLE ChildTable (RecID INTEGER PRIMARY KEY, ChildID INTEGER, FamilyID INTEGER, RelFather INTEGER,
  RelMother INTEGER, ChildOrder INTEGER, UTCModDate FLOAT);
CREATE TABLE FamilySearchTable (LinkID INTEGER PRIMARY KEY, LinkType INTEGER, rmID INTEGER, fsID TEXT,
  Modified INTEGER, UTCModDate FLOAT);
"""

# PersonID: (sex 0=M/1=F, living, given, surname)
PEOPLE = {
    1: (0, 1, "Rowan", "Testroot"),       # the "Me" a FamilySearch download starts from (living)
    2: (0, 1, "Paul", "Livingdad"),       # living father
    3: (1, 0, "Martha", "Hansen"),        # deceased mother
    4: (0, 0, "George", "Example"),       # father's father
    5: (1, 0, "Hilda", "Brooks"),         # father's mother
    6: (0, 0, "Lars", "Hansen"),          # mother's father
    7: (1, 0, "Anna", "Miller"),          # mother's mother (cremated)
    8: (1, 0, "Sibyl", "Testroot"),       # sibling, b. 1992, Living box unticked -> heuristic says living
    9: (0, 0, "Adam", "Stepfather"),      # adoptive father of Martha (must not replace Lars)
}
PLACES = {
    1: ("Provo, Utah, Utah, United States", 0, 0),
    2: ("Orem, Utah, United States", 0, 0),
    3: ("Ogden, Weber, Utah, United States", 0, 0),
    4: ("Logan, Cache, Utah, United States", 0, 0),
    5: ("Salt Lake City, Salt Lake, Utah, United States", 0, 0),
    6: ("Bergen, Hordaland, Norway", 603913000, 53221000),  # RootsMagic stores degrees x 10^7
    7: ("Oslo,  Norway ", 0, 0),
    8: ("Cardiff, Glamorgan, Wales", 0, 0),
    9: ("Logan City Cemetery, Logan, Cache, Utah, United States", 0, 0),
}
# (EventID, FactType, PersonID, PlaceID, RootsMagic date)
EVENTS = [
    (1, 1, 1, 1, "D.+19900312..+00000000.."),
    (2, 1, 2, 2, "D.+19600000..+00000000.."),
    (3, 1, 3, 3, "D.+19300704..+00000000.."),
    (4, 2, 3, 4, "D.+20010000..+00000000.."),
    (5, 4, 3, 9, "D.+20010115..+00000000.."),
    (6, 1, 4, 5, "D.+18800312..+00000000.."),
    (7, 2, 4, 5, "D.+19500000..+00000000.."),
    (8, 1, 5, 6, "D.+18850000.A+00000000.."),
    (9, 2, 5, 5, "DB+19700000..+00000000.."),
    (10, 1, 6, 7, "DR+18981000..+19020000.."),
    (11, 2, 6, 5, "D.+19750000..+00000000.."),
    (12, 4, 6, 9, "TSpring 1976"),
    (13, 1, 7, 8, "D.+19020000..+00000000.."),
    (14, 5, 7, 0, "."),                      # cremation, no date/place: still death evidence
    (15, 1, 8, 1, "D.+19920000..+00000000.."),
    (16, 3, 4, 5, "D.+18800401..+00000000.."),  # christening: ignored
]


def make_rmtree(path: str | Path) -> Path:
    path = Path(path)
    if path.exists():
        path.unlink()
    conn = sqlite3.connect(str(path))
    conn.create_collation("RMNOCASE", lambda a, b: (a.lower() > b.lower()) - (a.lower() < b.lower()))
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO ConfigTable VALUES (1, 1, '', ?, 0)",
                 (b"<Root><Version>12000</Version><RootPerson>0</RootPerson><StartPerson>0</StartPerson></Root>",))
    for pid, (sex, living, given, surname) in PEOPLE.items():
        conn.execute("INSERT INTO PersonTable VALUES (?,?,?,?,?,?,0,NULL,0)", (pid, f"U{pid}", sex, 0, 0, living))
        conn.execute("INSERT INTO NameTable (OwnerID, Surname, Given, Prefix, Suffix, Nickname, NameType, Date, "
                     "SortDate, IsPrimary, IsPrivate, BirthYear, DeathYear) VALUES (?,?,?,'','','',0,'.',0,1,0,0,0)",
                     (pid, surname, given))
    # an alternate (non-primary) name with a lower NameID must not win
    conn.execute("INSERT INTO NameTable (NameID, OwnerID, Surname, Given, IsPrimary) VALUES (0, 4, 'Wrongname', 'Alias', 0)")
    conn.executemany("INSERT INTO FactTypeTable VALUES (?,0,?,?,?,0)", [
        (1, "Birth", "Birth", "BIRT"), (2, "Death", "Death", "DEAT"), (3, "Christen", "Chr", "CHR"),
        (4, "Burial", "Burial", "BURI"), (5, "Cremation", "Crem", "CREM")])
    for plid, (name, lat, lon) in PLACES.items():
        conn.execute("INSERT INTO PlaceTable (PlaceID, PlaceType, Name, Latitude, Longitude) VALUES (?,0,?,?,?)",
                     (plid, name, lat, lon))
    for eid, et, pid, plid, date in EVENTS:
        conn.execute("INSERT INTO EventTable (EventID, EventType, OwnerType, OwnerID, FamilyID, PlaceID, SiteID, Date, "
                     "IsPrimary) VALUES (?,?,0,?,0,?,0,?,1)", (eid, et, pid, plid, date))
    conn.executemany("INSERT INTO FamilyTable VALUES (?,?,?,0,0)", [
        (1, 2, 3), (2, 4, 5), (3, 6, 7), (4, 9, 0)])
    conn.executemany("INSERT INTO ChildTable VALUES (?,?,?,?,?,?,0)", [
        (1, 3, 4, 1, 0, 1),   # adoptive family listed first (RelFather=1 adopted)
        (2, 1, 1, 0, 0, 1), (3, 8, 1, 0, 0, 2), (4, 2, 2, 0, 0, 1), (5, 3, 3, 0, 0, 1)])
    conn.executemany("INSERT INTO FamilySearchTable VALUES (?,0,?,?,0,0)", [
        (1, 1, "KWZX-AAA"), (2, 4, "kwzw-bbb"), (3, 3, "LZ7Q-CCC"), (4, 7, "KWZW-DDD")])
    conn.commit()
    conn.close()
    return path


def make_deep_rmtree(path: str | Path, generations: int = 7) -> Path:
    """Synthetic binary pedigree (fictional people): person k has father 2k and mother 2k+1, k=1 is the root.

    Mimics a real file: the root, both parents and two grandparents are flagged living, so a 4-generation view
    holds only 10 plottable ancestors while 6 generations holds 58 (2 + 8 + 16 + 32) and the 7th generation
    (64 people) pushes past the 120-person cap.
    """
    path = Path(path)
    if path.exists():
        path.unlink()
    total = 2 ** generations - 1
    conn = sqlite3.connect(str(path))
    conn.create_collation("RMNOCASE", lambda a, b: (a.lower() > b.lower()) - (a.lower() < b.lower()))
    conn.executescript(SCHEMA)
    conn.execute("INSERT INTO ConfigTable VALUES (1, 1, '', ?, 0)",
                 (b"<Root><Version>12000</Version><RootPerson>0</RootPerson><StartPerson>0</StartPerson></Root>",))
    conn.executemany("INSERT INTO FactTypeTable VALUES (?,0,?,?,?,0)", [
        (1, "Birth", "Birth", "BIRT"), (2, "Death", "Death", "DEAT")])
    for plid, (name, lat, lon) in PLACES.items():
        conn.execute("INSERT INTO PlaceTable (PlaceID, PlaceType, Name, Latitude, Longitude) VALUES (?,0,?,?,?)",
                     (plid, name, lat, lon))
    eid = 0
    for k in range(1, total + 1):
        gen = k.bit_length() - 1
        living = 1 if k in (1, 2, 3, 4, 5) else 0
        conn.execute("INSERT INTO PersonTable VALUES (?,?,?,?,?,?,0,NULL,0)", (k, f"D{k}", k % 2, 0, 0, living))
        conn.execute("INSERT INTO NameTable (OwnerID, Surname, Given, Prefix, Suffix, Nickname, NameType, Date, "
                     "SortDate, IsPrimary, IsPrivate, BirthYear, DeathYear) VALUES (?,?,?,'','','',0,'.',0,1,0,0,0)",
                     (k, f"Deepfam{gen}", f"Person{k}"))
        birth = 1990 - 27 * gen
        eid += 1
        conn.execute("INSERT INTO EventTable (EventID, EventType, OwnerType, OwnerID, FamilyID, PlaceID, SiteID, Date, "
                     "IsPrimary) VALUES (?,1,0,?,0,?,0,?,1)",
                     (eid, k, 1 + k % 5, f"D.+{birth}0000..+00000000.."))
        if not living:
            eid += 1
            conn.execute("INSERT INTO EventTable (EventID, EventType, OwnerType, OwnerID, FamilyID, PlaceID, SiteID, "
                         "Date, IsPrimary) VALUES (?,2,0,?,0,?,0,?,1)",
                         (eid, k, 1 + (k + 1) % 5, f"D.+{birth + 60}0000..+00000000.."))
        if 2 * k + 1 <= total:
            conn.execute("INSERT INTO FamilyTable VALUES (?,?,?,0,0)", (k, 2 * k, 2 * k + 1))
            conn.execute("INSERT INTO ChildTable VALUES (?,?,?,0,0,1,0)", (k, k, k))
    conn.commit()
    conn.close()
    return path
